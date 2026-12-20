"""
Send live announcements to every connected SEC client.

Run on the machine that hosts the relay (it needs db/dev_password.txt), or
anywhere with the password: double-click manage_server.bat.
"""

import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).parent
sys.path.insert(0, str(ROOT))

RELAY = "wss://relay.flashchat.store"
DEV_PASSWORD_FILE = ROOT / "db" / "dev_password.txt"

KINDS = {
    "1": ("info", "blue"),
    "2": ("success", "green"),
    "3": ("warning", "amber"),
    "4": ("critical", "red"),
}

MENU = """
==============================
 SEC announcements
==============================
 1  Send an announcement
 2  Show recently sent
 0  Exit
"""

LOG = ROOT / "announcements.log"


def dev_password():
    if DEV_PASSWORD_FILE.exists():
        stored = DEV_PASSWORD_FILE.read_text(encoding="utf-8").strip()
        if stored:
            return stored
    return input("Relay dev password: ").strip()


async def _send(password):
    text = input("Message: ").strip()
    if not text:
        print("Cancelled.")
        return
    print("Type:  1 info (blue)   2 success (green)   3 warning (amber)   4 critical (red)")
    kind, colour = KINDS.get(input("Choose [1]: ").strip() or "1", KINDS["1"])
    raw = input("Show for how many seconds [10]: ").strip()
    try:
        seconds = max(3, min(int(raw or 10), 300))
    except ValueError:
        seconds = 10

    ssl_context = None
    try:
        import certifi
        import ssl
        ssl_context = ssl.create_default_context(cafile=certifi.where())
    except Exception:
        pass

    import websockets

    kwargs = {"ping_interval": 20, "ping_timeout": 20}
    if RELAY.startswith("wss://") and ssl_context is not None:
        kwargs["ssl"] = ssl_context

    async with websockets.connect(RELAY, **kwargs) as ws:
        await ws.send(json.dumps({
            "type": "dev_hello", "user_id": "admin", "password": password,
        }))
        deadline = asyncio.get_event_loop().time() + 15
        while asyncio.get_event_loop().time() < deadline:
            reply = json.loads(await asyncio.wait_for(ws.recv(), timeout=15))
            if reply.get("type") == "dev_session_ok":
                break
            if reply.get("type") == "error":
                print(f"Relay refused the dev login: {reply.get('reason')}")
                return
        else:
            print("Could not open a dev session.")
            return

        await ws.send(json.dumps({
            "type": "dev_broadcast",
            "message": text,
            "duration_sec": seconds,
            "kind": kind,
        }))
        try:
            reply = json.loads(await asyncio.wait_for(ws.recv(), timeout=15))
        except asyncio.TimeoutError:
            reply = {}
        if reply.get("type") == "dev_broadcast_ok":
            stamp = __import__("time").strftime("%Y-%m-%d %H:%M:%S")
            with LOG.open("a", encoding="utf-8") as handle:
                handle.write(f"{stamp}  [{kind}]  {seconds}s  {text}\n")
            print(f"Sent ({kind}, {colour}, {seconds}s).")
        else:
            print(f"Relay replied: {reply}")


def show_sent():
    if not LOG.exists():
        print("Nothing sent yet.")
        return
    lines = LOG.read_text(encoding="utf-8").strip().splitlines()[-15:]
    for line in lines:
        print("  " + line)


def main():
    while True:
        print(MENU)
        choice = input("> ").strip()
        try:
            if choice == "1":
                asyncio.run(_send(dev_password()))
            elif choice == "2":
                show_sent()
            elif choice == "0":
                return
            else:
                print("Unknown option.")
        except KeyboardInterrupt:
            print()
            return
        except Exception as exc:
            print(f"Failed: {exc}")


if __name__ == "__main__":
    main()
