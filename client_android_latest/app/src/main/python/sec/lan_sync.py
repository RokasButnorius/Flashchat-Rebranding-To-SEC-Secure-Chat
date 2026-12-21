"""Encrypted LAN sync between devices signed in to the same account.

Two devices on the same network find each other with a small UDP broadcast
that carries only an account tag (derived from the account identity key, not
reversible to a username) and exchange their encrypted history envelopes over
TCP. Everything inside the exchange is sealed with XChaCha20-Poly1305 using a
key derived from the same identity key, so only devices of this account can
read or forge it; nonces and timestamps stop replays. The Dropbox backup stays
the long-distance path and this is only an accelerator.
"""

import asyncio
import json
import secrets
import socket
import struct
import time

from crypto import sodium_wrapper as sw

DISCOVERY_PORT = 47653
SYNC_PORT = 47653
MAX_FRAME = 2 * 1024 * 1024
HISTORY_MAGIC = "SECLAN1"
REPLY_MAGIC = "SECLANR"


def derive_lan_credentials(identity_private_b64: str):
    lan_key = sw.hkdf(
        sw.unb64(identity_private_b64), b"sec-lan-sync", b"lan-sync-v1", 32
    )
    tag = sw.hkdf(lan_key, b"sec-lan-tag", b"tag-v1", 8).hex()
    return lan_key, tag


class _UdpProtocol(asyncio.DatagramProtocol):
    def __init__(self, owner):
        self.owner = owner

    def connection_made(self, transport):
        self.owner._udp_transport = transport

    def datagram_received(self, data, addr):
        self.owner._udp_received(data, addr)

    def error_received(self, exc):
        pass


async def _read_frame(reader) -> bytes:
    header = await reader.readexactly(4)
    size = struct.unpack("!I", header)[0]
    if size <= 0 or size > MAX_FRAME:
        raise ValueError("bad frame size")
    return await reader.readexactly(size)


async def _write_frame(writer, data: bytes) -> None:
    writer.write(struct.pack("!I", len(data)) + data)
    await writer.drain()


class LanSync:
    def __init__(
        self,
        user_id: str,
        device: str,
        identity_private_b64: str,
        get_blob,
        merge_blob,
        log=None,
        discovery_port: int = DISCOVERY_PORT,
        prefer_port: int = SYNC_PORT,
    ):
        self.user_id = user_id
        self.device = (device or "device")[:32]
        self.lan_key, self.tag = derive_lan_credentials(identity_private_b64)
        self.get_blob = get_blob
        self.merge_blob = merge_blob
        self.log = log or (lambda message: None)
        self.discovery_port = discovery_port
        self.prefer_port = prefer_port
        self.tcp_port = None
        self._server = None
        self._udp_transport = None
        self._pending: dict = {}
        self._seen_nonces: dict = {}
        self._peers: dict = {}
        self._started = False

    async def start(self) -> None:
        if self._started:
            return
        loop = asyncio.get_running_loop()
        for port in (self.prefer_port, 0):
            try:
                self._server = await asyncio.start_server(self._handle_tcp, "0.0.0.0", port)  # nosec B104 - LAN listener
                self.tcp_port = self._server.sockets[0].getsockname()[1]
                break
            except OSError:
                continue
        if self._server is None:
            self.log("could not open the sync listener")
            return
        try:
            await loop.create_datagram_endpoint(
                lambda: _UdpProtocol(self),
                local_addr=("0.0.0.0", self.discovery_port),  # nosec B104 - LAN discovery
                allow_broadcast=True,
            )
        except Exception as exc:
            self.log(f"discovery socket unavailable: {exc}")
        self._started = True

    def stop(self) -> None:
        self._started = False
        try:
            if self._udp_transport is not None:
                self._udp_transport.close()
        except Exception:
            pass
        self._udp_transport = None
        try:
            if self._server is not None:
                self._server.close()
        except Exception:
            pass
        self._server = None

    # ------------------------------------------------------------------
    # discovery
    # ------------------------------------------------------------------

    def _broadcast_targets(self) -> list[str]:
        targets = []
        try:
            for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
                ip = info[4][0]
                if ip.startswith("127."):
                    continue
                parts = ip.split(".")
                if len(parts) == 4:
                    targets.append(".".join(parts[:3] + ["255"]))
        except Exception:
            pass
        targets.append("255.255.255.255")
        return list(dict.fromkeys(targets))

    def _send_udp(self, data: bytes, addr=None) -> None:
        transport = self._udp_transport
        if transport is None or transport.is_closing():
            return
        if addr is not None:
            try:
                transport.sendto(data, addr)
            except Exception:
                pass
            return
        for target in self._broadcast_targets():
            try:
                transport.sendto(data, (target, self.discovery_port))
            except Exception:
                pass

    def _remember_peer(self, ip: str, port: int) -> None:
        if port <= 0 or not ip:
            return
        self._peers[(ip, port)] = time.time()

    def _udp_received(self, data: bytes, addr) -> None:
        try:
            text = data.decode("ascii", "ignore").strip()
        except Exception:
            return
        parts = text.split()
        if len(parts) != 4:
            return
        magic, tag, port_text, nonce = parts
        if tag != self.tag:
            return
        try:
            port = int(port_text)
        except ValueError:
            return
        self._remember_peer(addr[0], port)
        if magic == HISTORY_MAGIC:
            # Reply directly to the sender so it can dial our TCP port.
            if self.tcp_port:
                reply = f"{REPLY_MAGIC} {self.tag} {self.tcp_port} {nonce}".encode("ascii")
                self._send_udp(reply, addr)
        elif magic == REPLY_MAGIC:
            pending = self._pending.get(nonce)
            if pending is not None:
                pending["peers"].append((addr[0], port))
                pending["event"].set()

    async def _discover(self, timeout: float = 0.6) -> list:
        if self._udp_transport is None or not self.tcp_port:
            return []
        nonce = secrets.token_hex(8)
        pending = {"peers": [], "event": asyncio.Event()}
        self._pending[nonce] = pending
        self._send_udp(f"{HISTORY_MAGIC} {self.tag} {self.tcp_port} {nonce}".encode("ascii"))
        try:
            await asyncio.wait_for(pending["event"].wait(), timeout=timeout)
        except asyncio.TimeoutError:
            pass
        finally:
            self._pending.pop(nonce, None)
        return list(pending["peers"])

    # ------------------------------------------------------------------
    # encrypted exchange
    # ------------------------------------------------------------------

    def _seal(self, payload: dict) -> bytes:
        raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        blob = sw.aead_encrypt(self.lan_key, raw, aad=self.tag.encode("ascii"))
        return json.dumps({"v": 1, "t": self.tag, "d": sw.b64(blob)}).encode("utf-8")

    def _open(self, frame: bytes) -> dict:
        obj = json.loads(frame.decode("utf-8"))
        if obj.get("v") != 1 or obj.get("t") != self.tag:
            raise ValueError("wrong account tag")
        raw = sw.aead_decrypt(
            self.lan_key, sw.unb64(obj.get("d") or ""), aad=self.tag.encode("ascii")
        )
        data = json.loads(raw.decode("utf-8"))
        if data.get("from") != self.user_id:
            raise ValueError("wrong account")
        if abs(time.time() - float(data.get("ts") or 0)) > 120.0:
            raise ValueError("stale packet")
        return data

    def _fresh_nonce(self, nonce: str) -> bool:
        if not nonce:
            return False
        now = time.time()
        for key, stamp in list(self._seen_nonces.items()):
            if now - stamp > 300.0:
                self._seen_nonces.pop(key, None)
        if nonce in self._seen_nonces:
            return False
        self._seen_nonces[nonce] = now
        return True

    def _merge(self, blob: str) -> int:
        if not blob:
            return 0
        try:
            added = self.merge_blob(blob)
            return int(added) if added and added > 0 else 0
        except Exception as exc:
            self.log(f"merge failed: {exc}")
            return 0

    async def _handle_tcp(self, reader, writer) -> None:
        try:
            frame = await asyncio.wait_for(_read_frame(reader), timeout=5.0)
            data = self._open(frame)
            if data.get("op") != "history":
                return
            if not self._fresh_nonce(str(data.get("nonce") or "")):
                return
            incoming = str(data.get("blob") or "")
            if incoming and incoming != (self.get_blob() or ""):
                self._merge(incoming)
            reply = self._seal({
                "op": "history_ack",
                "from": self.user_id,
                "device": self.device,
                "ts": time.time(),
                "nonce": secrets.token_hex(8),
                "blob": self.get_blob() or "",
            })
            await _write_frame(writer, reply)
        except Exception as exc:
            self.log(f"request failed: {exc}")
        finally:
            try:
                writer.close()
            except Exception:
                pass

    async def _exchange(self, ip: str, port: int) -> int:
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(ip, port), timeout=2.0
            )
        except Exception:
            self._peers.pop((ip, port), None)
            return 0
        try:
            frame = self._seal({
                "op": "history",
                "from": self.user_id,
                "device": self.device,
                "ts": time.time(),
                "nonce": secrets.token_hex(8),
                "blob": self.get_blob() or "",
            })
            await _write_frame(writer, frame)
            reply = await asyncio.wait_for(_read_frame(reader), timeout=4.0)
            data = self._open(reply)
            if data.get("op") != "history_ack":
                return 0
            incoming = str(data.get("blob") or "")
            if incoming and incoming != (self.get_blob() or ""):
                return self._merge(incoming)
            return 0
        except Exception as exc:
            self.log(f"exchange with {ip}:{port} failed: {exc}")
            return 0
        finally:
            try:
                writer.close()
            except Exception:
                pass

    async def sync_now(self, timeout: float = 0.6) -> int:
        if not self._started:
            return 0
        peers = await self._discover(timeout=timeout)
        now = time.time()
        cached = [
            pair for pair, stamp in self._peers.items()
            if now - stamp < 30.0 and pair not in peers
        ]
        added = 0
        for ip, port in list(dict.fromkeys(peers + cached)):
            if port == self.tcp_port and ip.startswith("127."):
                continue
            added += await self._exchange(ip, port)
        return added
