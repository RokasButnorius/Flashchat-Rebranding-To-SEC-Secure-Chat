"""
client-desktop/calling.py

Voice/video calling using aiortc (real WebRTC in Python -- DTLS-SRTP
encrypted media, same security properties as browser WebRTC). Signaling
rides over the existing relay via rtc_offer/rtc_answer/rtc_ice_candidate,
exactly like the web client used.

Device enumeration is best-effort: audio devices via `sounddevice`,
camera via OpenCV probing. Both degrade gracefully if the library or
hardware isn't available (e.g. no mic/camera present) -- the call UI
will just show "No devices found" rather than crashing.
"""

import asyncio
import collections
import fractions
import json
import re
import sys
import threading
import time
from pathlib import Path

import numpy as np
from aiortc import RTCPeerConnection, RTCSessionDescription, RTCIceCandidate, RTCConfiguration, RTCIceServer
from aiortc.sdp import candidate_from_sdp
from aiortc.contrib.media import MediaPlayer, MediaRelay
from aiortc.mediastreams import (AudioFrame, VideoFrame, MediaStreamError,
                                 MediaStreamTrack)
from crypto import sodium_wrapper as sw


def _extract_dtls_fingerprint(sdp: str) -> str | None:
    """Pulls the DTLS certificate fingerprint out of an SDP blob, e.g.
    'a=fingerprint:sha-256 AB:CD:...'. This is the value that actually
    identifies which encryption key a call will use -- signing THIS
    (not the whole SDP) is what stops a malicious relay from swapping in
    its own cert and MITM'ing the call, the same way X3DH's signed
    prekey stops a malicious relay from MITM'ing a chat session.

    NOTE: SDP lines end with CRLF, and aiortc advertises sha-256, sha-384
    and sha-512 at once. The old pattern anchored on `$` with no allowance
    for the trailing `\\r`, so it never matched anything -- every call then
    went out with `fingerprint_sig: None` and the receiving side refused it
    as unverifiable. Pin sha-256 explicitly (that is the one the DTLS
    handshake is validated against)."""
    m = re.search(r"^a=fingerprint:sha-256\s+(\S+?)\s*$", sdp, re.MULTILINE)
    return f"sha-256 {m.group(1)}" if m else None


class CallSecurityError(Exception):
    """Raised when a call's DTLS fingerprint signature is missing or
    doesn't verify against the peer's known identity key -- treat this
    as a possible MITM attempt, never fall back to accepting the call
    unauthenticated."""
    pass

try:
    import sounddevice as sd
    HAVE_SOUNDDEVICE = True
except Exception:
    HAVE_SOUNDDEVICE = False

try:
    import cv2
    HAVE_OPENCV = True
except Exception:
    HAVE_OPENCV = False

try:
    import screencapture
    HAVE_SCREENCAPTURE = screencapture.capture_supported()
except Exception as e:            # pragma: no cover - optional dependency
    screencapture = None
    HAVE_SCREENCAPTURE = False
    print(f"[calling] screen sharing unavailable: {e}")

try:
    import soundcard as _soundcard
    HAVE_SOUNDCARD = True
except Exception:
    _soundcard = None
    HAVE_SOUNDCARD = False


# ----------------------------------------------------------------------
# Call log
#
# A picture that never shows up cannot be diagnosed from a console the other
# person is not watching, so every call writes what it sends and receives to
# a small text file next to the app's data. One file per machine is enough.
# ----------------------------------------------------------------------

_LOG_LOCK = threading.Lock()
_LOG_PATH = None


def _log_path() -> Path:
    global _LOG_PATH
    if _LOG_PATH is None:
        folder = Path.home() / ".privacy-messenger"
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
        _LOG_PATH = folder / "call.log"
    return _LOG_PATH


def log(message: str) -> None:
    """Console output plus a timestamped line in call.log."""
    print(f"[calling] {message}")
    try:
        with _LOG_LOCK:
            with open(_log_path(), "a", encoding="utf-8") as fh:
                fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}\n")
    except Exception:
        pass


# ----------------------------------------------------------------------
# Let the VP8 encoder use more than its stock 500 kbps / 1.5 Mbps ceiling
# and its hard 30 fps cap.
#
# aiortc's encoder is a Python wrapper around libvpx with a fixed rate
# control target (DEFAULT_BITRATE 500 kbps, MAX_BITRATE 1.5 Mbps). A 720p
# webcam picture at 500 kbps is blocky and 1080p screen sharing is a mess,
# and MAX_FRAME_RATE=30 silently drops every other frame of a 60 fps
# capture. The sender already honours REMB feedback from the receiver, so
# raising these only sets the *ceiling*: on a slow link the receiver's
# bandwidth estimate still pulls the actual rate down.
# ----------------------------------------------------------------------

try:
    from aiortc.codecs import vpx as _vpx

    # Enough for sharp 1080p screen text, and low enough that a share does
    # not flood a home upload. The receiver's bandwidth estimate can still
    # pull the actual rate down below this.
    _vpx.DEFAULT_BITRATE = 2_000_000
    _vpx.MAX_BITRATE = 6_000_000
except Exception as e:            # pragma: no cover
    print(f"[calling] could not adjust video encoder limits: {e}")


# ----------------------------------------------------------------------
# ICE gathering timeout
#
# aiortc/aioice create a host candidate for every address the machine has,
# then ask the configured STUN server for a server-reflexive candidate
# from each one -- in parallel -- and wait up to 5 SECONDS for all of them.
#
# On Windows that address list includes VPN / virtual adapters (Radmin,
# Hyper-V, WSL, VirtualBox host-only) and 169.254 leftovers that can open
# a socket but never answer. The host candidates themselves cost nothing,
# but one silent adapter meant every single setLocalDescription() sat there
# for the full 5 s before any media could flow -- and by then the
# microphone had been capturing into a queue the whole time.
#
# Capping that wait keeps every interface advertised -- LAN and VPN peers
# still connect over whichever adapter reaches them -- while making call
# setup bounded. Interfaces that do answer return their srflx candidate
# well inside the cap.
# ----------------------------------------------------------------------

_STUN_GATHER_TIMEOUT = 0.5

_ice_component_candidates_orig = None


def _install_ice_gather_timeout(timeout: float = _STUN_GATHER_TIMEOUT) -> None:
    """Bound how long aioice waits for STUN while gathering candidates."""
    global _ice_component_candidates_orig
    if _ice_component_candidates_orig is not None:
        return
    try:
        import aioice.ice as _ice
    except Exception as e:  # aiortc is a hard dependency, so this is defensive
        print(f"[calling] could not import aioice ({e}); leaving ICE gathering as-is")
        return

    cap = float(timeout)

    async def _capped_component_candidates(self, component, addresses, timeout=cap):
        return await _ice_component_candidates_orig(
            self, component, addresses, timeout
        )

    _ice_component_candidates_orig = _ice.Connection.get_component_candidates
    _ice.Connection.get_component_candidates = _capped_component_candidates


_install_ice_gather_timeout()


# ----------------------------------------------------------------------
# Device helpers
#
# Windows exposes the same physical device once per PortAudio host API.
# MME is the legacy path: it reports ~90-180 ms of latency and does its own
# hidden resampling. WASAPI reports ~3 ms. Everything below prefers WASAPI
# (then WDM-KS, DirectSound, MME last) and works with a real device *index*
# instead of a name, so what the user picked is what actually gets opened.
# ----------------------------------------------------------------------

def _hostapi_priority(hostapi_index: int) -> int:
    try:
        name = sd.query_hostapis(hostapi_index)["name"].lower()
    except Exception:
        return 99
    if "wasapi" in name:
        return 0
    if "wdm-ks" in name or "wdm_ks" in name:
        return 1
    if "directsound" in name:
        return 2
    return 3  # MME / anything else: highest latency


def _device_display_name(index: int | None) -> str | None:
    """Name to show/persist for a device, upgraded to its WASAPI twin when
    one exists (MME truncates names to 31 chars, so match on that prefix)."""
    if index is None or index < 0:
        return None
    try:
        devices = sd.query_devices()
        if index >= len(devices):
            return None
        name = devices[index]["name"]
    except Exception:
        return None
    key = name[:31].lower()
    for i, d in enumerate(devices):
        if d["name"][:31].lower() == key and _hostapi_priority(d["hostapi"]) == 0:
            return d["name"]
    return name


def _candidate_devices(device, want_input: bool) -> list[int]:
    """Turn (index | name | None) into an ordered list of sounddevice indices,
    best host API first. Never raises -- returns [] if nothing is available."""
    if not HAVE_SOUNDDEVICE:
        return []
    try:
        devices = sd.query_devices()
    except Exception:
        return []

    def usable(d):
        return (d["max_input_channels"] > 0) if want_input else (d["max_output_channels"] > 0)

    def sort_key(i):
        return (_hostapi_priority(devices[i]["hostapi"]), i)

    seeds: list[int] = []
    if isinstance(device, int) and not isinstance(device, bool):
        if 0 <= device < len(devices):
            seeds.append(device)
    elif isinstance(device, str) and device:
        for i, d in enumerate(devices):
            if usable(d) and (d["name"] == device or d["name"][:31] == device[:31]):
                seeds.append(i)
    if not seeds:
        default = sd.default.device[0 if want_input else 1]
        if isinstance(default, int) and 0 <= default < len(devices):
            seeds.append(default)

    # Same physical device on the other host APIs is a valid fallback (e.g. a
    # Bluetooth headset that only accepts 44.1 kHz on WASAPI but works on MME).
    keys = {devices[i]["name"][:31].lower() for i in seeds}
    chosen = [i for i in seeds if usable(devices[i])]
    for i, d in enumerate(devices):
        if usable(d) and d["name"][:31].lower() in keys and i not in chosen:
            chosen.append(i)
    return sorted(chosen, key=sort_key)


def _unique_audio_devices(want_input: bool) -> list[dict]:
    if not HAVE_SOUNDDEVICE:
        return []
    try:
        devices = sd.query_devices()
    except Exception:
        return []
    best: dict[str, tuple[int, int, dict]] = {}
    for i, d in enumerate(devices):
        if want_input and d["max_input_channels"] <= 0:
            continue
        if not want_input and d["max_output_channels"] <= 0:
            continue
        key = d["name"][:31].lower()
        prio = _hostapi_priority(d["hostapi"])
        if key not in best or prio < best[key][0]:
            best[key] = (prio, i, d)
    out = [
        {
            "index": i,
            "value": i,   # what the UI passes back into calling.*
            "name": d["name"],
            "hostapi": sd.query_hostapis(d["hostapi"])["name"],
        }
        for _, i, d in best.values()
    ]
    out.sort(key=lambda item: item["name"].lower())
    return out


def list_audio_input_devices() -> list[dict]:
    return _unique_audio_devices(want_input=True)


def list_audio_output_devices() -> list[dict]:
    return _unique_audio_devices(want_input=False)


_CAMERA_CACHE = None


def list_camera_devices(max_probe: int = 4) -> list[dict]:
    """Cameras found on this PC.

    Finding them means opening each device, and on Windows that takes the
    camera away from whoever already holds it. Probing again while a call is
    running was enough to stop our own outgoing picture for good, so the
    list is built once and reused. refresh_camera_devices() rebuilds it on
    request.
    """
    global _CAMERA_CACHE
    if _CAMERA_CACHE is None:
        found = []
        if HAVE_OPENCV:
            for i in range(max_probe):
                # DirectShow first: a camera that Media Foundation cannot open
                # is still a camera, and leaving it out of the list made video
                # calls fall back to "no camera" on those machines.
                for backend in (cv2.CAP_DSHOW, cv2.CAP_MSMF):
                    cap = cv2.VideoCapture(i, backend)
                    try:
                        if cap is not None and cap.isOpened():
                            found.append({"index": i, "value": i, "name": f"Camera {i}"})
                            break
                    finally:
                        try:
                            cap.release()
                        except Exception:
                            pass
        _CAMERA_CACHE = found
    return [dict(entry) for entry in _CAMERA_CACHE]


def refresh_camera_devices(max_probe: int = 4) -> list[dict]:
    """Rebuild the camera list. Only safe while no call is using a camera."""
    global _CAMERA_CACHE
    _CAMERA_CACHE = None
    return list_camera_devices(max_probe)


def default_input_device_name() -> str | None:
    """
    Best-effort lookup of the system's default microphone name, for use
    when the caller doesn't explicitly pick one. Without this fallback,
    start_call() would silently open NO audio device at all if mic_device
    was never passed in -- meaning the call connects fine, but that side
    never sends any audio track, and the other person hears nothing.
    """
    if not HAVE_SOUNDDEVICE:
        return None
    try:
        default_idx = sd.default.device[0]  # (input_index, output_index)
        if default_idx is None or default_idx < 0:
            return None
        devices = sd.query_devices()
        d = devices[default_idx]
        if d["max_input_channels"] > 0:
            return _device_display_name(default_idx) or d["name"]
    except Exception:
        pass
    return None


def default_output_device_name() -> str | None:
    """Speaker/headphone counterpart to default_input_device_name()."""
    if not HAVE_SOUNDDEVICE:
        return None
    try:
        default_idx = sd.default.device[1]  # (input_index, output_index)
        if default_idx is None or default_idx < 0:
            return None
        devices = sd.query_devices()
        d = devices[default_idx]
        if d["max_output_channels"] > 0:
            return _device_display_name(default_idx) or d["name"]
    except Exception:
        pass
    return None


class MicrophoneTrack(MediaStreamTrack):
    """
    Low-latency microphone capture for outgoing audio.

    Why this exists instead of MediaPlayer(format="dshow"):
      * dshow/ffmpeg takes ~1.5 s to open, buffers internally, and its
        unbounded frame queue keeps *everything* captured before the call
        connects. Once the transport comes up that backlog gets burst-sent,
        which is what made calls start out with seconds of delay.
      * This class keeps a tiny fixed-size buffer (DEFAULT ~40 ms) and lets
        the oldest blocks fall out when the consumer is behind, so a frame
        handed to the encoder is always fresh audio. PortAudio's callback
        thread appends; recv() only ever pops what is already there.
      * The device is opened by index on the best host API (WASAPI), with
        short blocks and latency="low". OpusEncoder does the mono->stereo /
        resample-to-48 kHz work itself, so we send the native rate.
    """

    kind = "audio"

    def __init__(self, device=None, block_ms: int = 10, max_buffer_ms: int = 40):
        super().__init__()
        if not HAVE_SOUNDDEVICE:
            raise RuntimeError("sounddevice is not available -- cannot capture audio")
        self._block_ms = block_ms
        self._buffer = collections.deque(maxlen=max(2, int(max_buffer_ms / block_ms)))
        self._lock = threading.Lock()
        self._rate = None
        self._stream = None
        self._pts = 0
        self._closed = False
        self.device_name = None
        # Mute + voice level. level drives the green glow in the call bar;
        # muting sends silence instead of stopping the track so the RTP
        # stream keeps its timing and the other side never sees a gap.
        self.muted = False
        self.level = 0.0
        self._open(device)

    def _open(self, device):
        errors = []
        for idx in _candidate_devices(device, want_input=True):
            info = sd.query_devices(idx)
            rates = [48000, 44100, 32000, 16000, int(info.get("default_samplerate") or 0)]
            for rate in dict.fromkeys(r for r in rates if r and r > 0):
                try:
                    stream = sd.InputStream(
                        device=idx,
                        samplerate=rate,
                        channels=1,
                        dtype="int16",
                        blocksize=max(1, int(rate * self._block_ms / 1000)),
                        latency="low",
                        callback=self._on_audio,
                    )
                    stream.start()
                except Exception as e:
                    errors.append(f"{idx}@{rate}: {type(e).__name__}: {e}")
                    continue
                self._stream = stream
                self._rate = rate
                self.device_name = info["name"]
                print(f"[calling] mic capture: {info['name']} "
                      f"({sd.query_hostapis(info['hostapi'])['name']}) @ {rate} Hz, "
                      f"{self._block_ms} ms blocks, {self._buffer.maxlen * self._block_ms} ms buffer")
                return
        raise RuntimeError("could not open any microphone: " + "; ".join(errors[:4]))

    def _on_audio(self, indata, frames, time_info, status):
        # PortAudio's thread. Keep it allocation-light and never block:
        # a full deque silently drops the oldest block for us.
        with self._lock:
            block = np.array(indata, dtype=np.int16, copy=True).reshape(-1)
            if self.muted:
                block[:] = 0
                self.level = 0.0
            elif block.size:
                rms = float(np.sqrt(np.mean(np.square(
                    block.astype(np.float32))))) / 32768.0
                # instant attack, gentle release: a glowing edge should not
                # strobe between syllables.
                self.level = max(rms, self.level * 0.82)
            self._buffer.append(block)

    def set_muted(self, muted: bool):
        self.muted = bool(muted)
        if self.muted:
            self.level = 0.0

    async def recv(self) -> AudioFrame:
        # NEVER raise from here once attached to a sender: aiortc treats a
        # track error as "this stream is finished", tears the sender down and
        # nulls its track, so a later replaceTrack() would silently send
        # nothing for the rest of the call. A closed/failed microphone sends
        # silence instead, which keeps the RTP stream (and device switching)
        # alive no matter what the driver does.
        while True:
            if self._closed:
                await asyncio.sleep(max(0.005, self._block_ms / 1000.0))
                return self._silence_frame()
            with self._lock:
                if self._buffer:
                    data = self._buffer.popleft()
                    break
            await asyncio.sleep(0.004)

        # s16 is a *packed* format: av wants shape (1, samples*channels).
        frame = AudioFrame.from_ndarray(data.reshape(1, -1), format="s16", layout="mono")
        frame.sample_rate = self._rate
        frame.pts = self._pts
        frame.time_base = fractions.Fraction(1, self._rate)
        self._pts += len(data)
        return frame

    def _silence_frame(self) -> AudioFrame:
        rate = self._rate or 48000
        samples = max(1, int(rate * self._block_ms / 1000))
        frame = AudioFrame.from_ndarray(np.zeros(samples, dtype=np.int16).reshape(1, -1),
                                        format="s16", layout="mono")
        frame.sample_rate = rate
        frame.pts = self._pts
        frame.time_base = fractions.Fraction(1, rate)
        self._pts += samples
        return frame

    def stop(self):
        self._closed = True
        super().stop()
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None


def _camera_index(device) -> int | None:
    """Accept an OpenCV index, or the "Camera N" label from the picker."""
    if isinstance(device, bool):
        return None
    if isinstance(device, int):
        return device
    if isinstance(device, str):
        match = re.match(r"^Camera\s+(\d+)$", device.strip(), re.IGNORECASE)
        if match:
            return int(match.group(1))
    return None


def _preview_of(rgb, max_w: int = 240):
    """Downscaled copy of an RGB array, for the in-call self-preview."""
    height, width = rgb.shape[:2]
    if width <= max_w:
        return rgb.copy()
    new_h = max(2, int(height * (max_w / float(width))))
    if HAVE_OPENCV:
        return cv2.resize(rgb, (max_w, new_h), interpolation=cv2.INTER_AREA)
    rows = (np.arange(new_h) * height // new_h).astype(np.int32)
    cols = (np.arange(max_w) * width // max_w).astype(np.int32)
    return rgb[rows][:, cols].copy()


VIDEO_TIME_BASE = fractions.Fraction(1, 90000)


class _VideoClock:
    """One strictly-increasing 90 kHz timeline shared by every video track.

    aiortc turns frame.pts / frame.time_base into the RTP timestamp, so all
    outgoing video has to continue the SAME timeline. Each track used to start
    its own counter at 0; when the camera / screen / idle track was swapped
    mid-call the timestamp jumped backwards by however long the call had been
    running, and the receiver's jitter buffer then treated every following
    frame as stale and dropped it. That is the "camera freezes as soon as
    screen sharing starts" / "their camera never appears" bug on live calls.
    """

    def __init__(self):
        self._epoch = time.monotonic()
        self._last = -1

    def pts(self) -> int:
        value = int((time.monotonic() - self._epoch) * 90000)
        if value <= self._last:
            value = self._last + 1
        self._last = value
        return value


_VIDEO_CLOCK = _VideoClock()


class CameraTrack(MediaStreamTrack):
    """Camera capture through OpenCV.

    The camera picker enumerates devices by OpenCV index, and DirectShow
    friendly names ("Camera 0") are not valid ffmpeg input names, so opening
    the same index with cv2 keeps detection and capture consistent.

    Quality notes: most webcams only give 30 fps at 720p when the stream is
    MJPG, not raw YUY2, and they keep a small driver-side frame queue that
    turns into visible lag unless it is trimmed to one frame. Both are set
    below; anything the camera cannot honour is simply ignored by the driver.
    """

    kind = "video"

    def __init__(self, index: int, fps: int = 30, width: int = 1280, height: int = 720):
        super().__init__()
        self._index = index
        self._want_w = width
        self._want_h = height
        self._want_fps = fps
        self._cap = None
        self._fps = max(5, min(30, fps))
        self._closed = False
        self._failed = False
        self._bad_frames = 0
        self._next_at = time.monotonic()
        self._idle = np.zeros((16, 16, 3), dtype=np.uint8)
        # Tiny RGB copy for the local self-preview square in the call bar.
        self.preview = None
        # What the call log reports: how many pictures actually went out, and
        # at what size, so "their camera never appears" can be pinned to the
        # sending or the receiving side.
        self.sent = 0
        self.size = (0, 0)
        # Downscale anything bigger than 720p so encoding stays real-time on
        # modest CPUs; 720p is plenty for a webcam picture.
        self._max_w = width
        self._max_h = height
        self._last_retry = time.monotonic()
        self._backend = None
        self._no_msmf = False
        self._open()

    def _open(self) -> bool:
        """Open the device and remember its real resolution.

        A camera that is busy for a moment (another app still releasing it,
        or the device list probe finishing) must not leave this side without
        video for the whole call: the track stays attached and keeps retrying
        from recv().
        """
        cap = self._open_device()
        if cap is None:
            self._failed = True
            return False
        self._configure(cap)
        actual_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or self._want_w)
        actual_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or self._want_h)
        if actual_h > 720:
            scale = 720.0 / actual_h
            self._max_w = int(actual_w * scale) // 2 * 2
            self._max_h = 720
        else:
            self._max_w = actual_w
            self._max_h = actual_h
        old, self._cap = self._cap, cap
        if old is not None:
            try:
                old.release()
            except Exception:
                pass
        self._failed = False
        self._bad_frames = 0
        self._last_retry = time.monotonic()
        print(f"[calling] camera {self._index} opened at {actual_w}x{actual_h}")
        return True

    def _open_device(self):
        if not HAVE_OPENCV:
            return None
        # Some Windows drivers keep the device busy for a moment after the
        # camera list probe released it, so a single open attempt is not
        # enough -- retry briefly before giving up. Media Foundation is tried
        # first because it starts faster, but plenty of cameras either refuse
        # it or open on it and never deliver a frame. The second attempt has
        # to be DirectShow: cv2.CAP_ANY resolves to Media Foundation on
        # Windows, which made the old "fallback" the same backend twice.
        backends = [cv2.CAP_DSHOW] if self._no_msmf else [cv2.CAP_MSMF, cv2.CAP_DSHOW]
        for attempt in range(3):
            for backend in backends:
                cap = cv2.VideoCapture(self._index, backend)
                if cap.isOpened():
                    self._backend = backend
                    return cap
                try:
                    cap.release()
                except Exception:
                    pass
            if attempt < 2:
                time.sleep(0.3)
        return None

    def _configure(self, cap):
        """Ask for MJPG 720p and a one-frame driver queue (lowest lag)."""
        try:
            cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
        except Exception:
            pass
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, self._want_w)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self._want_h)
        cap.set(cv2.CAP_PROP_FPS, self._want_fps)
        try:
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        except Exception:
            pass

    def _try_reopen(self):
        """Another app may have been holding the camera at call start."""
        try:
            opened = self._open()
        except Exception:
            opened = False
        if opened:
            print("[calling] camera came back -- resuming video")
        return opened

    async def recv(self) -> VideoFrame:
        # Same rule as the audio tracks: never raise once this track is
        # attached, or aiortc kills the whole video sender for the rest of the
        # call. A camera that is closed, unplugged or held by another app
        # simply sends "no picture" (a tiny black frame the receiver shows as
        # the avatar) and recovers by itself if frames start arriving again.
        if self._closed:
            await asyncio.sleep(0.5)
            return self._idle_frame()
        if self._failed or self._cap is None:
            now = time.monotonic()
            if now - self._last_retry >= 2.5:
                self._last_retry = now
                self._try_reopen()
            await asyncio.sleep(0.5)
            return self._idle_frame()
        delay = self._next_at - time.monotonic()
        if delay > 0:
            await asyncio.sleep(delay)
        self._next_at = max(self._next_at + 1.0 / self._fps, time.monotonic())

        loop = asyncio.get_running_loop()
        cap = self._cap
        try:
            ok, frame = await loop.run_in_executor(None, cap.read)
        except Exception:
            ok, frame = False, None
        if not ok or frame is None:
            self._bad_frames += 1
            # Two hiccups in a row are normal; a run of them means the device
            # is gone (or busy), so stop hammering it every frame. A camera
            # that opened but never produced a frame gets retried on the other
            # backend instead of being stuck like that for the whole call.
            if self._bad_frames >= 8:
                if self._backend == cv2.CAP_MSMF:
                    self._no_msmf = True
                self._failed = True
                print("[calling] camera stopped delivering frames -- showing avatar")
            await asyncio.sleep(0.05)
            return self._idle_frame()
        self._bad_frames = 0
        if frame.shape[1] > self._max_w or frame.shape[0] > self._max_h:
            frame = cv2.resize(frame, (self._max_w, self._max_h),
                               interpolation=cv2.INTER_AREA)
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        self.size = (rgb.shape[1], rgb.shape[0])
        self.sent += 1
        try:
            self.preview = _preview_of(rgb)
        except Exception:
            self.preview = None
        video_frame = VideoFrame.from_ndarray(rgb, format="rgb24")
        video_frame.pts = _VIDEO_CLOCK.pts()
        video_frame.time_base = VIDEO_TIME_BASE
        return video_frame

    def _idle_frame(self) -> VideoFrame:
        self.preview = None
        frame = VideoFrame.from_ndarray(self._idle, format="rgb24")
        frame.pts = _VIDEO_CLOCK.pts()
        frame.time_base = VIDEO_TIME_BASE
        return frame

    def stop(self):
        self._closed = True
        super().stop()
        cap, self._cap = self._cap, None
        if cap is not None:
            try:
                cap.release()
            except Exception:
                pass


class SystemAudioTrack(MediaStreamTrack):
    """Outgoing "share your computer's sound" audio track.

    The track is negotiated on every call but produces no frames at all
    until sharing-with-audio is switched on, so it costs nothing when
    unused and -- more importantly -- needs no mid-call SDP renegotiation.

    Capture is WASAPI loopback of whatever is playing on the default
    speaker, via the `soundcard` package.
    """

    kind = "audio"

    def __init__(self, samplerate: int = 48000, block_ms: int = 20):
        super().__init__()
        self._rate = samplerate
        self._block = max(1, int(samplerate * block_ms / 1000))
        self._pts = 0
        self._queue: collections.deque = collections.deque(maxlen=5)
        self._thread: threading.Thread | None = None
        self._closed = False
        self._next_at = time.monotonic()
        self.active = False
        self.level = 0.0
        self._silence = np.zeros(self._block, dtype=np.int16)

    def start_sharing(self) -> bool:
        if self.active:
            return True
        if not HAVE_SOUNDCARD:
            print("[calling] system audio unavailable -- 'soundcard' is not installed")
            return False
        self.active = True
        self._thread = threading.Thread(target=self._capture_loop, daemon=True)
        self._thread.start()
        return True

    def stop_sharing(self):
        self.active = False

    def _capture_loop(self):
        try:
            speaker = _soundcard.default_speaker()
            loopback = _soundcard.get_microphone(id=str(speaker.name),
                                                 include_loopback=True)
            with loopback.recorder(samplerate=self._rate, channels=2,
                                   blocksize=self._block) as rec:
                print(f"[calling] sharing computer audio from {speaker.name}")
                while self.active and not self._closed:
                    data = rec.record(numframes=self._block)
                    if data is None or not len(data):
                        continue
                    mono = data.mean(axis=1)
                    if len(mono) != self._block:
                        mono = np.resize(mono, self._block)
                    self._queue.append(mono.astype(np.float32))
        except Exception as e:
            print(f"[calling] computer audio capture stopped: {type(e).__name__}: {e}")
        finally:
            self.active = False

    async def recv(self) -> AudioFrame:
        # Idle: no frames at all, so the remote side never even opens a
        # playback stream for this track. After stop() we fall through to a
        # silent frame instead of raising, because an exception here would
        # disable this sender permanently (aiortc rule, see CameraTrack).
        while not self.active:
            if self._closed:
                await asyncio.sleep(self._block / self._rate)
                return self._silence_at(self._pts)
            await asyncio.sleep(0.2)

        delay = self._next_at - time.monotonic()
        if delay > 0:
            await asyncio.sleep(delay)
        self._next_at = max(self._next_at + self._block / self._rate,
                            time.monotonic())

        # A stalled capture thread must not build a backlog (it would turn
        # into permanent delay), so keep only the freshest blocks.
        while len(self._queue) > 2:
            self._queue.popleft()
        if self._queue:
            mono = self._queue.popleft()
            pcm = np.clip(mono * 32767.0 * 1.5, -32768, 32767).astype(np.int16)
            try:
                rms = float(np.sqrt(np.mean(np.square(mono)))) * 1.5
                self.level = max(min(1.0, rms), self.level * 0.8)
            except Exception:
                pass
        else:
            pcm = self._silence

        frame = AudioFrame.from_ndarray(pcm.reshape(1, -1), format="s16",
                                        layout="mono")
        frame.sample_rate = self._rate
        frame.pts = self._pts
        frame.time_base = fractions.Fraction(1, self._rate)
        self._pts += len(pcm)
        return frame

    def _silence_at(self, pts: int) -> AudioFrame:
        frame = AudioFrame.from_ndarray(self._silence.reshape(1, -1),
                                        format="s16", layout="mono")
        frame.sample_rate = self._rate
        frame.pts = self._pts
        frame.time_base = fractions.Fraction(1, self._rate)
        self._pts += len(self._silence)
        return frame

    def stop(self):
        self._closed = True
        self.active = False
        super().stop()


class IdleVideoTrack(MediaStreamTrack):
    """Placeholder video track.

    Every call negotiates a video m-line up front so that the camera or the
    screen can be switched on later without a renegotiation. While nothing
    is being sent this track emits a tiny black frame every couple of
    seconds: it costs almost no bandwidth, and the receiving side treats
    any frame narrower than 32 px as "no video" and goes back to the avatar.
    """

    kind = "video"

    def __init__(self, fps: int = 2):
        super().__init__()
        self._fps = fps
        self._pts = 0
        self._closed = False
        self._next_at = time.monotonic()
        self._frame = np.zeros((16, 16, 3), dtype=np.uint8)

    async def recv(self) -> VideoFrame:
        # Deliberately never raises (even after stop()): a racing detach can
        # still call recv() once, and an exception there would permanently
        # disable the call's video sender.
        delay = self._next_at - time.monotonic()
        if delay > 0:
            await asyncio.sleep(delay)
        self._next_at = max(self._next_at + 1.0 / self._fps, time.monotonic())
        frame = VideoFrame.from_ndarray(self._frame, format="rgb24")
        frame.pts = _VIDEO_CLOCK.pts()
        frame.time_base = VIDEO_TIME_BASE
        return frame

    def stop(self):
        self._closed = True
        super().stop()


class ScreenTrack(MediaStreamTrack):
    """Outgoing screen or window share, with live quality / fps changes."""

    kind = "video"

    HEIGHTS = {"480p": 480, "720p": 720, "900p": 900, "1080p": 1080}

    def __init__(self, source_id: str, quality: str = "720p", fps: int = 30):
        super().__init__()
        if screencapture is None:
            raise RuntimeError("screen capture is not available")
        self.source_id = source_id
        self.grabber = screencapture.ScreenGrabber(source_id)
        self.quality = quality if quality in self.HEIGHTS else "720p"
        self.fps = max(5, min(60, int(fps)))
        self._pts = 0
        self._closed = False
        self._next_at = time.monotonic()
        self._last = None
        self._idle = np.zeros((16, 16, 3), dtype=np.uint8)
        self.preview = None
        self.sent = 0
        self.size = (0, 0)

    def set_quality(self, quality: str):
        if quality in self.HEIGHTS:
            self.quality = quality

    def set_fps(self, fps: int):
        self.fps = max(5, min(60, int(fps)))

    def _scaled(self, frame):
        target_h = self.HEIGHTS[self.quality]
        height, width = frame.shape[:2]
        if height <= target_h:
            new_w = width // 2 * 2
            new_h = height // 2 * 2
        else:
            scale = target_h / float(height)
            new_w = max(2, int(width * scale) // 2 * 2)
            new_h = target_h
        if (new_w, new_h) == (width, height):
            return frame
        if HAVE_OPENCV:
            return cv2.resize(frame, (new_w, new_h), interpolation=cv2.INTER_AREA)
        # numpy nearest-neighbour fallback
        rows = (np.arange(new_h) * height // new_h).astype(np.int32)
        cols = (np.arange(new_w) * width // new_w).astype(np.int32)
        return frame[rows][:, cols]

    async def recv(self) -> VideoFrame:
        # Never raises -- see CameraTrack.recv. A closed window / UAC prompt
        # that blocks capture must not end the video stream for the call.
        if self._closed:
            await asyncio.sleep(0.5)
            return self._idle_frame()
        delay = self._next_at - time.monotonic()
        if delay > 0:
            await asyncio.sleep(delay)
        self._next_at = max(self._next_at + 1.0 / self.fps, time.monotonic())

        loop = asyncio.get_running_loop()
        try:
            frame = await loop.run_in_executor(None, self.grabber.grab)
        except Exception:
            frame = None
        if frame is None:
            frame = self._last
            if frame is None:
                return self._idle_frame()
        else:
            self._last = frame
        frame = self._scaled(frame)
        self.size = (frame.shape[1], frame.shape[0])
        self.sent += 1
        try:
            self.preview = _preview_of(frame)
        except Exception:
            self.preview = None
        video_frame = VideoFrame.from_ndarray(frame, format="rgb24")
        video_frame.pts = _VIDEO_CLOCK.pts()
        video_frame.time_base = VIDEO_TIME_BASE
        return video_frame

    def _idle_frame(self) -> VideoFrame:
        self.preview = None
        frame = VideoFrame.from_ndarray(self._idle, format="rgb24")
        frame.pts = _VIDEO_CLOCK.pts()
        frame.time_base = VIDEO_TIME_BASE
        return frame

    def stop(self):
        self._closed = True
        try:
            self.grabber.close()
        except Exception:
            pass
        super().stop()


class AudioSink:
    """
    Consumes an incoming aiortc audio track and plays it through the
    selected output device.

    IMPORTANT ARCHITECTURE NOTE: playback uses sounddevice's callback
    mode, not blocking stream.write(). PortAudio calls our callback on
    its OWN dedicated thread to pull audio data from a queue -- this
    keeps the asyncio event loop completely free. The earlier blocking
    write() version froze the entire app (network, UI, everything) for
    the duration of every single audio write, which is what caused the
    "recording delay" / hang-up symptoms.

    Also fixes: audio frames can be "planar" (channels, samples) or
    "packed/interleaved" (samples*channels in one row) depending on
    format. Treating packed audio as planar scrambles the waveform,
    which can manifest as distorted/deep-sounding voice.

    LATENCY NOTE: the queue is deliberately tiny (~60-120 ms) and drops the
    OLDEST chunk when full. Anything bigger never drains again on its own --
    enqueue rate equals playback rate, so whatever backlog exists when the
    stream starts is baked-in delay for the whole call. That, plus the old
    name-based device lookup always landing on the MME mirror of the device
    (~90-180 ms of hidden buffering), was the bulk of the perceived lag.
    """

    # 10 ms PortAudio blocks; ~6 of them of headroom before we start dropping.
    BLOCK_MS = 10
    MAX_QUEUED_BLOCKS = 6

    def __init__(self, track, output_device=None):
        self.track = track
        self.output_device = output_device        # sounddevice index, name, or None
        self.output_device_name = None            # filled in once opened
        self._task: asyncio.Task | None = None
        self._stream = None
        self._queue = None   # created lazily once we know maxsize behavior is fine
        self._channels = None
        self._leftover = None
        self.on_first_frame = None
        self._resampler = None  # only needed when the device can't take 48 kHz
        self._out_rate = None
        # Deafen silences playback; level feeds the remote participant's glow.
        self.muted = False
        self.level = 0.0
        # Local playback gain for this person (0.0 - 2.0), driven by the
        # volume slider on their call-bar card.
        self.volume = 1.0

    @staticmethod
    def _frame_to_array(frame):
        """Normalizes any aiortc/PyAV audio frame layout to (samples, channels)."""
        arr = frame.to_ndarray()
        try:
            channels = len(frame.layout.channels)
        except Exception:
            channels = arr.shape[0] if arr.ndim == 2 else 1

        if arr.ndim == 1:
            arr = arr.reshape(-1, channels)
        elif arr.shape[0] == channels and arr.shape[1] != channels:
            arr = arr.T  # was planar (channels, samples) -> (samples, channels)
        elif arr.shape[1] != channels:
            arr = arr.reshape(-1, channels)  # was packed/interleaved in one row
        return arr, channels

    def start(self):
        if not HAVE_SOUNDDEVICE:
            print("[calling] WARNING: sounddevice not available -- cannot play received audio")
            return
        import queue as _queue
        self._queue = _queue.Queue(maxsize=self.MAX_QUEUED_BLOCKS)
        self._task = asyncio.ensure_future(self._recv_loop())

    def _open_stream(self, template_frame):
        """Open the output device at the lowest latency it supports.

        Returns True on success. Tries the best host API for the chosen
        device (WASAPI) at 48 kHz first, then other rates with a software
        resampler, then the same physical device on other host APIs, and
        finally whatever the system default is.
        """
        import av as _av

        source_rate = template_frame.sample_rate
        block = max(1, int(source_rate * self.BLOCK_MS / 1000))
        errors = []
        tried_default = False

        candidates = _candidate_devices(self.output_device, want_input=False)
        if not candidates:
            candidates = [None]

        for idx in candidates + [None]:
            if idx is None:
                if tried_default:
                    continue
                tried_default = True
            info = sd.query_devices(idx) if idx is not None else None
            rates = [48000, 44100, 32000, 16000]
            if info is not None:
                rates.append(int(info.get("default_samplerate") or 0))
            for rate in dict.fromkeys(r for r in rates if r and r > 0):
                try:
                    out_block = max(1, int(rate * self.BLOCK_MS / 1000))
                    stream = sd.OutputStream(
                        device=idx,
                        samplerate=rate,
                        channels=self._channels,
                        dtype="int16",
                        blocksize=out_block,
                        latency="low",
                        callback=self._audio_callback,
                    )
                    stream.start()
                except Exception as e:
                    errors.append(f"{idx}@{rate}: {type(e).__name__}: {e}")
                    continue
                self._stream = stream
                self._out_rate = rate
                self._resampler = None
                if rate != source_rate:
                    # PortAudio can't convert for us on WASAPI, so do it here
                    # rather than silently falling back to MME's 100+ ms path.
                    self._resampler = _av.AudioResampler(
                        format="s16", layout="stereo", rate=rate, frame_size=out_block
                    )
                name = info["name"] if info is not None else "system default"
                print(f"[calling] audio playback: {name} @ {rate} Hz, "
                      f"{self.BLOCK_MS} ms blocks, queue {self.MAX_QUEUED_BLOCKS * self.BLOCK_MS} ms"
                      + ("" if self._resampler is None else " (resampled)"))
                self.output_device_name = name
                return True
        print(f"[calling] could not open any output device: {'; '.join(errors[:4])}")
        return False

    def _audio_callback(self, outdata, frames, time_info, status):
        # Runs on PortAudio's own thread. Must stay fast and non-blocking:
        # no asyncio calls, no locks that the asyncio loop could be holding.
        #
        # IMPORTANT: PortAudio can request a block size larger than any
        # single queued chunk (our chunks are one WebRTC audio frame each,
        # ~10-20ms; PortAudio's requested `frames` depends on the device/
        # driver and is NOT guaranteed to match). The old version only
        # ever pulled ONE chunk per call and silence-padded the rest --
        # if PortAudio asked for more than one chunk's worth (common),
        # that produced a periodic stutter on every single callback.
        # This version drains as many queued chunks as needed and keeps
        # any leftover for the next call.
        import queue as _queue

        if self.muted:
            outdata[:] = 0
            self.level = 0.0
            self._leftover = None
            return

        filled = 0

        if self._leftover is not None:
            n = min(len(self._leftover), frames)
            self._write(outdata, 0, self._leftover[:n])
            filled = n
            self._leftover = self._leftover[n:] if n < len(self._leftover) else None

        while filled < frames:
            try:
                chunk = self._queue.get_nowait()
            except _queue.Empty:
                outdata[filled:] = 0
                return
            need = frames - filled
            if len(chunk) <= need:
                self._write(outdata, filled, chunk)
                filled += len(chunk)
            else:
                self._write(outdata, filled, chunk[:need])
                self._leftover = chunk[need:]
                filled = frames

    def _write(self, outdata, offset, data):
        """Copy a chunk into the output buffer, applying the volume slider."""
        if self.volume == 1.0:
            outdata[offset:offset + len(data)] = data
            return
        scaled = data.astype(np.float32) * float(self.volume)
        outdata[offset:offset + len(data)] = np.clip(
            scaled, -32768, 32767).astype(np.int16)

    def set_volume(self, volume: float):
        self.volume = max(0.0, min(2.0, float(volume)))

    async def _recv_loop(self):
        import queue as _queue
        import time as _time
        priming: list = []
        PRIME_FRAMES = 1   # one 20 ms frame is enough; more is just added delay
        frames_recvd = 0
        dropped = 0
        _last_log = _time.monotonic()
        try:
            while True:
                frame = await self.track.recv()
                frames_recvd += 1
                if self.on_first_frame is not None:
                    callback, self.on_first_frame = self.on_first_frame, None
                    try:
                        callback()
                    except Exception:
                        pass
                if self._channels is None:
                    try:
                        self._channels = len(frame.layout.channels)
                    except Exception:
                        self._channels = 2

                if not self.muted:
                    # Measure what the other person's mic is picking up so the
                    # call bar can light their edge green while they talk.
                    try:
                        arr, _ = self._frame_to_array(frame)
                        rms = float(np.sqrt(np.mean(np.square(
                            arr.astype(np.float32))))) / 32768.0
                        self.level = max(rms, self.level * 0.80)
                    except Exception:
                        pass

                # DIAGNOSTIC: logs once a second how deep the playback queue
                # is. It should sit near 0-2. If it pins at maxsize, audio is
                # arriving faster than it plays and delay is being re-baked in.
                now = _time.monotonic()
                if now - _last_log > 5.0 and self._queue is not None:
                    print(f"[calling] diag: recv'd {frames_recvd} frames, dropped {dropped}, "
                          f"queue depth {self._queue.qsize()}/{self._queue.maxsize}")
                    _last_log = now

                if self._stream is None:
                    priming.append(frame)
                    if len(priming) < PRIME_FRAMES:
                        continue
                    if not self._open_stream(frame):
                        return  # nothing to play through; stop consuming
                    for f in priming:
                        dropped += self._put(self._to_output_chunks(f))
                    priming.clear()
                    continue

                # Non-blocking enqueue. On overflow, drop the OLDEST chunk
                # rather than blocking or dropping the new one -- this
                # keeps latency from growing unbounded if playback ever
                # falls behind, instead of the delay compounding forever.
                dropped += self._put(self._to_output_chunks(frame))
        except asyncio.CancelledError:
            pass
        except MediaStreamError:
            pass          # remote track ended -- the normal end of a call
        except Exception as e:
            print(f"[calling] audio playback error (call continues, but you "
                  f"won't hear the other side): {type(e).__name__}: {e}")
        finally:
            self._close_stream()

    def _to_output_chunks(self, frame) -> list:
        """Convert one decoded 48 kHz frame into the device's rate/layout."""
        if self._resampler is None:
            arr, _ = self._frame_to_array(frame)
            return [arr]
        chunks = []
        for out_frame in self._resampler.resample(frame):
            arr, _ = self._frame_to_array(out_frame)
            chunks.append(arr)
        return chunks

    def _put(self, chunk_or_chunks) -> int:
        """Enqueue without ever blocking; returns how many chunks were dropped."""
        chunks = chunk_or_chunks if isinstance(chunk_or_chunks, list) else [chunk_or_chunks]
        import queue as _queue
        lost = 0
        for chunk in chunks:
            while True:
                try:
                    self._queue.put_nowait(chunk)
                    break
                except _queue.Full:
                    try:
                        self._queue.get_nowait()
                        lost += 1
                    except _queue.Empty:
                        pass
        return lost

    def _close_stream(self):
        if self._stream:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None

    def switch_output(self, output_device):
        """Move playback to another device mid-call.

        Closing the stream is enough: the receive loop reopens it on the next
        inbound frame, which is already how a slow-starting device is handled.
        """
        self.output_device = output_device
        self.output_device_name = None
        self._close_stream()

    def stop(self):
        if self._task and not self._task.done():
            self._task.cancel()
        self._close_stream()


class VideoSink:
    """
    Consumes an incoming aiortc video track and hands each frame to a
    callback as a PIL Image for the GUI to render. Unlike audio, video
    doesn't need a separate real-time thread -- frame delivery at
    15-30fps is fine driven directly by the asyncio loop.

    Frames narrower than IDLE_FRAME_WIDTH are the sender's placeholder
    ("nothing is being sent right now"): they are passed on as None so the
    UI can drop back to the avatar instead of showing a black rectangle.
    """

    IDLE_FRAME_WIDTH = 32

    def __init__(self, track, on_frame):
        self.track = track
        self.on_frame = on_frame   # callback(PIL.Image) or callback(None)
        self._task: asyncio.Task | None = None
        self.count = 0
        self.last_at = 0.0

    def start(self):
        self._task = asyncio.ensure_future(self._run())

    async def _run(self):
        try:
            while True:
                frame = await self.track.recv()
                self.count += 1
                self.last_at = time.monotonic()
                if self.on_frame is None:
                    continue
                if frame.width < self.IDLE_FRAME_WIDTH:
                    self.on_frame(None)
                    continue
                try:
                    image = frame.to_image()  # PyAV VideoFrame -> PIL Image
                except Exception as e:
                    # One undecodable frame must not end the video for the
                    # rest of the call.
                    print(f"[calling] skipped a bad video frame: {type(e).__name__}: {e}")
                    continue
                self.on_frame(image)
        except asyncio.CancelledError:
            pass
        except MediaStreamError:
            if self.on_frame and not self._task.cancelled():
                try:
                    self.on_frame(None)
                except Exception:
                    pass
        except Exception as e:
            print(f"[calling] video render error: {type(e).__name__}: {e}")
            if self.on_frame:
                try:
                    self.on_frame(None)
                except Exception:
                    pass

    def stop(self):
        if self._task and not self._task.done():
            self._task.cancel()


class CallManager:
    """
    One call at a time. Wraps an aiortc RTCPeerConnection and bridges
    its signaling messages through the relay's rtc_* message types.

    NOTE: MediaPlayer capture device syntax is OS-specific (dshow on
    Windows) -- this targets Windows since that's the deployment target.
    """

    def __init__(self, session, on_remote_track=None, on_call_ended=None, on_state_change=None, on_video_frame=None, on_link_quality=None):
        self.session = session
        self.pc: RTCPeerConnection | None = None
        self.peer_id: str | None = None
        self.player: MediaPlayer | None = None
        self.on_remote_track = on_remote_track
        self.on_call_ended = on_call_ended
        self.on_state_change = on_state_change   # callback(state: str)
        self.on_video_frame = on_video_frame     # callback(PIL.Image)
        self.on_link_quality = on_link_quality   # callback(label: str)
        self._stats_task: asyncio.Task | None = None
        self._link_tier = 0
        self._pending_tier = 0
        self._pending_tier_count = 0
        self._share_quality_base = "720p"
        self._share_fps_base = 24
        self._last_in_lost = 0
        self._last_in_recv = 0
        self._last_out_frames = -1
        self._last_out_at = 0.0
        self._last_vid_frames = -1
        self._last_vid_at = 0.0
        self._relay = MediaRelay()
        self.last_media_error: str | None = None
        self._pending_ice: list = []
        self._watchdog_task: asyncio.Task | None = None
        self._ending = False   # guards against reentrant end_call() calls
        self._connected_once = False
        self.speaker_device = None
        self._mic_track = None
        self._camera_track = None
        self._screen_track: ScreenTrack | None = None
        self._idle_video: IdleVideoTrack | None = None
        self._system_audio: SystemAudioTrack | None = None
        # One video sender carries whatever picture we are sending: the
        # camera, a screen share, or the tiny idle frames in between.
        self._camera_sender = None
        self._video_task: asyncio.Task | None = None
        self.video_mode = "idle"          # "idle" | "camera" | "screen"
        self.audio_sharing = False
        self.playback_volume = 1.0
        self._audio_sinks: list[AudioSink] = []
        self._video_sinks: list[VideoSink] = []
        self.muted = False
        self.deafened = False

    def _mark_connected(self):
        """Treat flowing media as connected.

        aiortc can leave pc.connectionState at 'connecting' while audio
        frames are already arriving, which made healthy calls look hung."""
        if self._connected_once:
            return
        self._connected_once = True
        print("[calling] media is flowing - treating the call as connected")
        try:
            import assets as _assets
            _assets.stop_looping()
        except Exception:
            pass
        if self._watchdog_task and not self._watchdog_task.done():
            self._watchdog_task.cancel()
        if self.on_state_change:
            self.on_state_change("connected")

    def _new_pc(self, peer_id: str) -> RTCPeerConnection:
        config = RTCConfiguration(iceServers=[RTCIceServer(urls="stun:stun.l.google.com:19302")])
        pc = RTCPeerConnection(configuration=config)
        self.peer_id = peer_id

        # Guarantees at least one m-line exists even if media capture
        # fails below -- without this, a failed mic/camera open leaves
        # zero tracks, which means nothing to negotiate, which means
        # ICE gathering never has anything to do and the call hangs on
        # "Calling..." forever with no error shown.
        pc.createDataChannel("keepalive")

        @pc.on("track")
        def on_track(track):
            if track.kind == "audio":
                sink = AudioSink(track, output_device=self.speaker_device)
                sink.on_first_frame = self._mark_connected
                sink.muted = self.deafened
                sink.set_volume(self.playback_volume)
                sink.start()
                self._audio_sinks.append(sink)
            elif track.kind == "video":
                vsink = VideoSink(track, on_frame=self.on_video_frame)
                vsink.start()
                self._video_sinks.append(vsink)
            if self.on_remote_track:
                self.on_remote_track(track)

        @pc.on("iceconnectionstatechange")
        async def on_ice():
            print(f"[calling] ice state -> {pc.iceConnectionState}")
            if pc.iceConnectionState in ("connected", "completed"):
                self._mark_connected()

        @pc.on("connectionstatechange")
        async def on_state_change():
            print(f"[calling] connection state -> {pc.connectionState}")
            if pc.connectionState == "connected":
                self._mark_connected()
            if self.on_state_change:
                self.on_state_change(pc.connectionState)
            # NOTE: pc.close() (called from end_call) triggers THIS event
            # firing again with state 'closed' -- without the _ending
            # guard in end_call(), that would re-enter end_call() while
            # the first call is still executing, corrupting state and
            # causing AttributeErrors on subsequent pc property access.
            if pc.connectionState in ("failed", "closed", "disconnected"):
                await self.end_call(notify_peer=False)

        self._watchdog_task = asyncio.ensure_future(self._connection_timeout_watchdog(pc))
        self._video_task = asyncio.ensure_future(self._video_maintenance())
        if self._stats_task and not self._stats_task.done():
            self._stats_task.cancel()
        self._link_tier = 0
        self._pending_tier = 0
        self._pending_tier_count = 0
        self._last_in_lost = 0
        self._last_in_recv = 0
        self._last_out_frames = -1
        self._last_out_at = 0.0
        self._last_vid_frames = -1
        self._last_vid_at = 0.0
        self._stats_task = asyncio.ensure_future(self._link_stats_loop(pc))
        return pc

    async def _connection_timeout_watchdog(self, pc: RTCPeerConnection, timeout: float = 20.0):
        """If the connection hasn't reached 'connected' within `timeout`
        seconds, treat it as failed instead of hanging forever with no
        feedback -- most commonly caused by a firewall silently dropping
        UDP traffic, or both peers being behind NAT types STUN alone
        can't traverse (would need a TURN relay server to fix)."""
        try:
            await asyncio.sleep(timeout)
        except asyncio.CancelledError:
            return  # call ended normally before the timeout -- nothing to do
        if not self._connected_once and pc.connectionState not in ("connected", "closed"):
            print(f"[calling] TIMEOUT after {timeout}s -- still stuck at '{pc.connectionState}'. "
                  f"Likely a firewall blocking UDP, or NAT type STUN can't traverse (would need TURN).")
            if self.on_state_change:
                self.on_state_change("timeout")
            await self.end_call(notify_peer=False)

    def _audio_track(self, mic_device):
        """Open outgoing audio: sounddevice/WASAPI when possible, dshow as
        a last-resort fallback."""
        if HAVE_SOUNDDEVICE:
            try:
                return MicrophoneTrack(mic_device)
            except Exception as e:
                self.last_media_error = f"{type(e).__name__}: {e}"
                print(f"[calling] WARNING: sounddevice capture failed ({e}); "
                      f"falling back to dshow/ffmpeg capture")
        name = _device_display_name(mic_device) if isinstance(mic_device, int) else mic_device
        if not name:
            name = default_input_device_name()
        if not name:
            return None
        player = MediaPlayer(f"audio={name}", format="dshow")
        if player.audio is None:
            return None
        return self._relay.subscribe(player.audio)

    def _video_track(self, camera_device):
        """Open outgoing video for any value the camera picker produced."""
        index = _camera_index(camera_device)
        if index is not None and HAVE_OPENCV:
            return CameraTrack(index)

        # Fallback: a friendly DirectShow name (older saved selections).
        if camera_device is None:
            return None
        player = MediaPlayer(f"video={camera_device}", format="dshow")
        if player.video is None:
            return None
        # Keep a reference so the player isn't garbage collected mid-call.
        self.player = player
        return self._relay.subscribe(player.video)

    def _add_local_media(self, pc, mic_device, camera_device, with_video: bool = True,
                         with_system_audio: bool = True):
        added = 0
        try:
            track = self._audio_track(mic_device)
        except Exception as e:
            track = None
            self.last_media_error = f"{type(e).__name__}: {e}"
            print(f"[calling] WARNING: failed to open microphone ({e})")
        if track is not None:
            self._mic_track = track
            if self.muted:
                self.set_muted(True)
            pc.addTrack(track)
            added += 1
        else:
            print("[calling] WARNING: no microphone -- this side will send no audio")

        # Computer sound, negotiated up-front but silent until screen
        # sharing with audio is enabled. Only when the offer actually has a
        # second audio m-line for it.
        if with_system_audio:
            try:
                self._system_audio = SystemAudioTrack()
                pc.addTrack(self._system_audio)
                added += 1
            except Exception as e:
                self._system_audio = None
                print(f"[calling] WARNING: could not add computer audio track ({e})")

        # Video is always negotiated so the camera or the screen can be
        # switched on later without renegotiating the whole call.
        if not with_video:
            if added == 0:
                print("[calling] Call will proceed as a connection-only/no-media session unless this is fixed.")
            return added
        added += self._add_video(pc, camera_device)

        if added == 0:
            print("[calling] Call will proceed as a connection-only/no-media session unless this is fixed.")
        return added

    def _add_video(self, pc, camera_device) -> int:
        """Open the outgoing camera on a video m-line negotiated up front,
        so a screen share can take over later without renegotiating."""
        cam = None
        if camera_device is not None:
            try:
                cam = self._video_track(camera_device)
            except Exception as e:
                self.last_media_error = f"{type(e).__name__}: {e}"
                log(f"camera could not be opened: {self.last_media_error}")
        if cam is None:
            cam = self._idle_camera()
            self.video_mode = "idle"
        else:
            self._camera_track = cam
            self.video_mode = "camera"
        try:
            self._camera_sender = pc.addTrack(cam)
        except Exception as e:
            self._camera_sender = None
            log(f"camera stream was rejected by the call: {e}")
            return 0

        log(f"video ready: camera {'on' if self.video_mode == 'camera' else 'idle'}")
        return 1

    def _idle_camera(self) -> IdleVideoTrack:
        if self._idle_video is None or getattr(self._idle_video, "_closed", False):
            self._idle_video = IdleVideoTrack()
        return self._idle_video

    async def _video_maintenance(self):
        """Nudge the video streams and keep a record of what they do.

        An encoder only sends a full picture at the start of a stream, so one
        lost keyframe leaves the other side looking at a still image until
        the next one turns up. Asking for a keyframe every few seconds costs
        a fraction of the call and makes a stuck picture recover on its own.
        """
        ticks = 0
        while self.pc is not None:
            try:
                await asyncio.sleep(5.0)
            except asyncio.CancelledError:
                return
            if self.pc is None:
                return
            self._force_keyframe(self._camera_sender, delay=0.0)
            ticks += 1
            if ticks % 3 == 0:
                self._log_video_state()

    def _log_video_state(self):
        cam = self._camera_track
        if cam is None:
            cam_text = "camera off"
        else:
            width, height = getattr(cam, "size", (0, 0))
            cam_text = f"camera {width}x{height} sent {getattr(cam, 'sent', 0)}"
        scr = self._screen_track
        if scr is None:
            scr_text = "screen off"
        else:
            width, height = getattr(scr, "size", (0, 0))
            scr_text = f"screen {width}x{height} sent {getattr(scr, 'sent', 0)}"
        now = time.monotonic()
        seen = []
        for slot, sink in enumerate(self._video_sinks):
            last = getattr(sink, "last_at", 0.0)
            age = f", last frame {now - last:.1f}s ago" if last else ", nothing yet"
            seen.append(f"incoming[{slot}] {getattr(sink, 'count', 0)} frames{age}")
        log(" | ".join([cam_text, scr_text] + seen))

    async def start_call(self, peer_id: str, mic_device=None, camera_device: str = None,
                          speaker_device=None, with_video: bool = True):
        self._ending = False
        self._connected_once = False
        self.speaker_device = speaker_device
        self.pc = self._new_pc(peer_id)
        self._pending_ice.clear()

        # Audio and video are opened as separate tracks. The old code built a
        # single "video=...:audio=..." dshow source, which meant one bad device
        # silently killed the other, and audio went through ffmpeg's capture
        # buffer (slow to open, and no way to drop stale frames).
        self._add_local_media(
            self.pc, mic_device if mic_device is not None else None,
            camera_device if with_video else None,
            with_video=with_video,
            with_system_audio=False,
        )

        if self.pc is None:
            return  # call was ended concurrently (e.g. dialog closed) before we got this far

        offer = await self.pc.createOffer()
        if self.pc is None:
            return
        await self.pc.setLocalDescription(offer)
        if self.pc is None:
            return  # ended while we were gathering ICE candidates

        fingerprint = _extract_dtls_fingerprint(self.pc.localDescription.sdp)
        signature = sw.b64(sw.sign(
            sw.unb64(self.session.private_keys["identity_ed25519_private"]), fingerprint.encode()
        )) if fingerprint else None

        await self.session.send_rtc_signal("offer", peer_id, json.dumps({
            "sdp": self.pc.localDescription.sdp, "type": self.pc.localDescription.type,
            "fingerprint_sig": signature,
            # The UI uses this to know whether the caller pressed the voice
            # or the video button (both negotiate a video m-line now).
            "video": bool(with_video),
        }))

    async def handle_offer(self, from_user: str, payload: str, mic_device: str = None,
                           camera_device: str = None, speaker_device: str = None):
        """Answer a call with this side's own microphone, computer audio and
        camera, mirroring start_call's device resolution so both peers send
        media."""
        self._ending = False
        self._connected_once = False
        self.speaker_device = speaker_device
        data = json.loads(payload)
        offer = RTCSessionDescription(sdp=data["sdp"], type=data["type"])

        fingerprint = _extract_dtls_fingerprint(offer.sdp)
        signature_b64 = data.get("fingerprint_sig")
        if not fingerprint or not signature_b64:
            log(f"refused call from {from_user}: the offer carried no signed fingerprint")
            raise CallSecurityError(f"call from {from_user} has no signed DTLS fingerprint -- refusing (possible tampering)")
        try:
            bundle = await self.session._fetch_bundle(from_user)
            caller_identity_pub = sw.unb64(bundle["identity_ed25519_pubkey"])
        except Exception as e:
            log(f"refused call from {from_user}: could not get their identity key ({e})")
            raise CallSecurityError(f"could not fetch {from_user}'s identity key to verify call: {e}")
        if not sw.verify(caller_identity_pub, fingerprint.encode(), sw.unb64(signature_b64)):
            log(f"refused call from {from_user}: fingerprint signature does not match their key")
            raise CallSecurityError(f"SECURITY: call fingerprint signature invalid for {from_user} -- possible MITM, refusing")

        self.pc = self._new_pc(from_user)
        await self.pc.setRemoteDescription(offer)
        await self._flush_pending_ice()

        # Only offer a camera back if the caller's offer actually negotiated
        # video -- answering an audio-only offer with a video track can
        # confuse SDP negotiation on some peers.
        offer_has_video = "m=video" in offer.sdp
        # The system-audio track needs its own audio m-line. Answering an
        # audio-only offer (e.g. the mobile client) with a second audio track
        # leaves aiortc with a transceiver that has no remote m-line, and
        # setLocalDescription then fails with "list.index(x): x not in list".
        offer_audio_lines = offer.sdp.count("m=audio")
        if self.pc is None:
            return  # call was ended concurrently (e.g. dialog closed) before we got this far
        self._add_local_media(
            self.pc, mic_device,
            camera_device if offer_has_video else None,
            with_video=offer_has_video,
            with_system_audio=offer_audio_lines > 1,
        )

        answer = await self.pc.createAnswer()
        if self.pc is None:
            return
        await self.pc.setLocalDescription(answer)
        if self.pc is None:
            return
        answer_fingerprint = _extract_dtls_fingerprint(self.pc.localDescription.sdp)
        answer_signature = sw.b64(sw.sign(
            sw.unb64(self.session.private_keys["identity_ed25519_private"]), answer_fingerprint.encode()
        )) if answer_fingerprint else None
        await self.session.send_rtc_signal("answer", from_user, json.dumps({
            "sdp": self.pc.localDescription.sdp, "type": self.pc.localDescription.type,
            "fingerprint_sig": answer_signature,
        }))
        log("answer sent")

    async def handle_answer(self, payload: str, from_user: str = None):
        if not self.pc:
            return
        data = json.loads(payload)
        answer = RTCSessionDescription(sdp=data["sdp"], type=data["type"])

        peer_id = from_user or self.peer_id
        fingerprint = _extract_dtls_fingerprint(answer.sdp)
        signature_b64 = data.get("fingerprint_sig")
        if not fingerprint or not signature_b64:
            log(f"rejected answer from {peer_id}: it carried no signed fingerprint")
            raise CallSecurityError(f"answer from {peer_id} has no signed DTLS fingerprint -- refusing (possible tampering)")
        try:
            bundle = await self.session._fetch_bundle(peer_id)
            peer_identity_pub = sw.unb64(bundle["identity_ed25519_pubkey"])
        except Exception as e:
            log(f"rejected answer from {peer_id}: could not get their identity key ({e})")
            raise CallSecurityError(f"could not fetch {peer_id}'s identity key to verify call answer: {e}")
        if not sw.verify(peer_identity_pub, fingerprint.encode(), sw.unb64(signature_b64)):
            log(f"rejected answer from {peer_id}: fingerprint signature does not match their key")
            raise CallSecurityError(f"SECURITY: answer fingerprint signature invalid for {peer_id} -- possible MITM, refusing")

        await self.pc.setRemoteDescription(answer)
        await self._flush_pending_ice()
        log("remote answer applied")

    async def _flush_pending_ice(self):
        if self.pc is None:
            return
        pending, self._pending_ice = self._pending_ice, []
        if pending:
            log(f"adding {len(pending)} queued ICE candidate(s)")
        for candidate in pending:
            try:
                await self.pc.addIceCandidate(candidate)
            except Exception as e:
                log(f"could not add a queued ICE candidate: {e}")

    async def handle_ice(self, payload: str):
        # aiortc puts its own candidates into the SDP, but the mobile client
        # trickles them separately. Candidates start arriving while the
        # overlay is still ringing (before handle_offer exists a pc), so keep
        # them queued until the remote description is in place.
        try:
            data = json.loads(payload)
        except Exception:
            return
        line = (data.get("candidate") or "").strip()
        if line.startswith("candidate:"):
            line = line[len("candidate:"):]
        if not line:
            return
        try:
            candidate = candidate_from_sdp(line)
        except Exception as e:
            log(f"could not parse ICE candidate from peer: {e}")
            return
        candidate.sdpMid = data.get("sdpMid")
        candidate.sdpMLineIndex = data.get("sdpMLineIndex")
        log(f"remote ICE candidate: {line}")
        if self.pc is None or self.pc.remoteDescription is None:
            self._pending_ice.append(candidate)
            return
        try:
            await self.pc.addIceCandidate(candidate)
        except Exception as e:
            log(f"could not add ICE candidate from peer: {e}")

    # ------------------------------------------------------------------
    # Connection quality: watch RTT / packet loss, tell the UI, and ease
    # the outgoing screen share down so the picture stays smooth.
    # ------------------------------------------------------------------

    async def _link_stats_loop(self, pc: RTCPeerConnection):
        await asyncio.sleep(1.5)
        while self.pc is pc and pc.connectionState != "closed":
            try:
                stats = await pc.getStats()
                self._process_link_stats(stats)
            except asyncio.CancelledError:
                return
            except Exception as e:
                log(f"call stats failed: {e}")
            await asyncio.sleep(2.0)

    def _process_link_stats(self, stats):
        rtt = -1.0
        loss = -1.0
        inbound_lost = 0
        inbound_recv = 0
        for s in stats.values():
            kind = getattr(s, "kind", "")
            if s.type == "remote-inbound-rtp":
                rt = getattr(s, "roundTripTime", None)
                if rt is not None and rt > 0:
                    rtt = rt if rtt < 0 else max(rtt, rt)
                fl = getattr(s, "fractionLost", None)
                if fl is not None and fl >= 0:
                    loss = fl if loss < 0 else max(loss, fl)
            elif s.type == "inbound-rtp" and kind == "video":
                inbound_lost += int(getattr(s, "packetsLost", 0) or 0)
                inbound_recv += int(getattr(s, "packetsReceived", 0) or 0)
        d_lost = inbound_lost - self._last_in_lost
        d_recv = inbound_recv - self._last_in_recv
        self._last_in_lost = inbound_lost
        self._last_in_recv = inbound_recv
        if d_recv + max(0, d_lost) >= 20:
            in_loss = max(0, d_lost) / float(d_recv + max(0, d_lost))
            if in_loss > loss:
                loss = in_loss

        raw = 0
        if (rtt >= 0 and rtt > 0.45) or (loss >= 0 and loss > 0.10):
            raw = 2
        elif (rtt >= 0 and rtt > 0.22) or (loss >= 0 and loss > 0.04):
            raw = 1

        changed = False
        if raw == self._link_tier:
            self._pending_tier = raw
            self._pending_tier_count = 0
        else:
            if raw == self._pending_tier:
                self._pending_tier_count += 1
            else:
                self._pending_tier = raw
                self._pending_tier_count = 1
            needed = 2 if raw > self._link_tier else 3
            if self._pending_tier_count >= needed:
                self._link_tier = raw
                self._pending_tier_count = 0
                changed = True

        if changed:
            self._apply_link_tier()
            label = "" if raw == 0 else ("Poor connection" if raw >= 2 else "Weak connection")
            if self.on_link_quality:
                try:
                    self.on_link_quality(label)
                except Exception:
                    pass

        now = time.monotonic()
        out_count = 0
        if self._screen_track is not None:
            out_count = int(getattr(self._screen_track, "sent", 0) or 0)
        elif self._camera_track is not None:
            out_count = int(getattr(self._camera_track, "sent", 0) or 0)
        out_fps = -1.0
        if self._last_out_frames >= 0 and now > self._last_out_at:
            out_fps = (out_count - self._last_out_frames) / (now - self._last_out_at)
        self._last_out_frames = out_count
        self._last_out_at = now
        in_count = int(self._video_sinks[0].count) if self._video_sinks else 0
        in_fps = -1.0
        if self._last_vid_frames >= 0 and now > self._last_vid_at:
            in_fps = (in_count - self._last_vid_frames) / (now - self._last_vid_at)
        self._last_vid_frames = in_count
        self._last_vid_at = now

        log(f"link stats: rtt={int(rtt * 1000) if rtt >= 0 else '?'}ms "
            f"loss={int(loss * 100) if loss >= 0 else '?'}% tier={self._link_tier} "
            f"out={out_fps:.1f}fps in={in_fps:.1f}fps")

    def _apply_link_tier(self):
        track = self._screen_track
        if track is None:
            return
        order = ["480p", "720p", "900p", "1080p"]
        base_q = self._share_quality_base if self._share_quality_base in order else "720p"
        idx = order.index(base_q)
        if self._link_tier >= 2:
            idx = min(idx, 0)
            fps = min(self._share_fps_base, 15)
        elif self._link_tier == 1:
            idx = min(idx, 1)
            fps = min(self._share_fps_base, 20)
        else:
            fps = self._share_fps_base
        track.set_quality(order[idx])
        track.set_fps(fps)
        self._force_keyframe(self._camera_sender, 0.15)

    # ------------------------------------------------------------------
    # Live controls used by the in-window call bar
    # ------------------------------------------------------------------

    def mic_level(self) -> float:
        """0..1 loudness of the local microphone (0 while muted)."""
        if self.muted:
            return 0.0
        return float(getattr(self._mic_track, "level", 0.0) or 0.0)

    def remote_audio_level(self) -> float:
        """0..1 loudness of the remote voice (0 while deafened)."""
        if self.deafened:
            return 0.0
        return max((float(getattr(s, "level", 0.0) or 0.0)
                    for s in self._audio_sinks), default=0.0)

    def set_muted(self, muted: bool):
        self.muted = bool(muted)
        if self._mic_track is not None:
            if hasattr(self._mic_track, "set_muted"):
                self._mic_track.set_muted(self.muted)
            else:
                self._mic_track.muted = self.muted

    def set_deafened(self, deafened: bool):
        self.deafened = bool(deafened)
        for sink in self._audio_sinks:
            sink.muted = self.deafened
            if self.deafened:
                sink.level = 0.0

    def local_preview(self):
        """(kind, small RGB array) of what *we* are sending right now.

        Kind is "camera" or "screen" so the call bar can label the square.
        Returns (None, None) when nothing is being sent.
        """
        if self.video_mode == "camera" and self._camera_track is not None:
            preview = getattr(self._camera_track, "preview", None)
            if preview is not None:
                return "camera", preview
        elif self.video_mode == "screen" and self._screen_track is not None:
            preview = getattr(self._screen_track, "preview", None)
            if preview is not None:
                return "screen", preview
        return None, None

    async def switch_mic(self, device) -> bool:
        """Swap the microphone while a call is running."""
        if self.pc is None:
            return False
        old = self._mic_track
        try:
            track = self._audio_track(device)
        except Exception as e:
            print(f"[calling] switch_mic failed: {e}")
            return False
        if track is None:
            return False
        sender = next((s for s in self.pc.getSenders() if s.track is old), None)
        if sender is None:
            sender = next(
                (s for s in self.pc.getSenders()
                 if s.track is not None and s.track.kind == "audio"
                 and not isinstance(s.track, SystemAudioTrack)),
                None,
            )
        try:
            if sender is None:
                self.pc.addTrack(track)
            else:
                sender.replaceTrack(track)
        except Exception as e:
            print(f"[calling] switch_mic replaceTrack failed: {e}")
            try:
                track.stop()
            except Exception:
                pass
            return False
        self._mic_track = track
        if old is not None and old is not track:
            try:
                old.stop()
            except Exception:
                pass
        self.set_muted(self.muted)
        return True

    async def switch_output(self, device) -> bool:
        """Move playback to another speaker/headset mid-call."""
        self.speaker_device = device
        for sink in self._audio_sinks:
            sink.switch_output(device)
        return True

    async def switch_camera(self, device, enabled: bool = True) -> bool:
        """Swap the camera, or switch video off, mid-call."""
        if self.pc is None or self._camera_sender is None:
            return False
        if self.video_mode == "screen":
            # The share owns the picture; the call UI stops it first.
            return False
        if not enabled or device is None:
            self._use_idle_video()
            return True
        # Re-selecting the camera that is already running must not open a
        # second handle on the same device: drivers either refuse it or hand
        # back a frozen picture.
        current = self._camera_track
        if (self.video_mode == "camera" and current is not None
                and getattr(current, "_index", None) == _camera_index(device)
                and not getattr(current, "_closed", False)):
            return True
        try:
            track = self._video_track(device)
        except Exception as e:
            log(f"camera switch failed: {type(e).__name__}: {e}")
            return False
        if track is None:
            return False
        try:
            self._camera_sender.replaceTrack(track)
        except Exception as e:
            log(f"camera switch was rejected: {type(e).__name__}: {e}")
            try:
                track.stop()
            except Exception:
                pass
            return False
        old, self._camera_track = self._camera_track, track
        if old is not None and old is not track:
            try:
                old.stop()
            except Exception:
                pass
        self.video_mode = "camera"
        self._force_keyframe(self._camera_sender)
        return True

    # ------------------------------------------------------------------
    # Screen sharing
    # ------------------------------------------------------------------

    def _use_idle_video(self):
        """Stop sending pictures without tearing the video stream down."""
        old_cam, self._camera_track = self._camera_track, None
        if old_cam is not None:
            try:
                old_cam.stop()
            except Exception:
                pass
        if self._camera_sender is None:
            return
        try:
            self._camera_sender.replaceTrack(self._idle_camera())
        except Exception as e:
            log(f"camera stream could not go idle: {e}")
        self.video_mode = "idle"
        self._force_keyframe(self._camera_sender)

    def _force_keyframe(self, sender, delay: float = 0.15):
        """Ask for a full picture after the content changed.

        The encoder only sends one at the start of a stream, so the first
        seconds of a freshly started share can look like scrambled blocks
        until the receiver asks for one itself.
        """
        if sender is None:
            return

        def _kick():
            try:
                sender._send_keyframe()
            except Exception:
                pass

        try:
            asyncio.get_event_loop().call_later(delay, _kick)
        except Exception:
            pass

    async def start_screen_share(self, source_id: str, quality: str = "720p",
                                 fps: int = 24, with_audio: bool = False) -> bool:
        """Send a screen or a window on the stream kept for sharing."""
        if self.pc is None or self._camera_sender is None:
            return False
        self._share_quality_base = quality if quality in ScreenTrack.HEIGHTS else "720p"
        self._share_fps_base = max(5, min(60, int(fps)))
        try:
            track = ScreenTrack(source_id, quality=self._share_quality_base,
                                fps=self._share_fps_base)
        except Exception as e:
            log(f"screen share could not start: {type(e).__name__}: {e}")
            return False

        # The camera stops: it competes for the same CPU while encoding, and
        # the call UI has one picture to show anyway.
        old_cam, self._camera_track = self._camera_track, None
        if old_cam is not None:
            try:
                old_cam.stop()
            except Exception:
                pass
        target = self._camera_sender
        old, self._screen_track = self._screen_track, track
        try:
            target.replaceTrack(track)
        except Exception as e:
            log(f"screen share could not attach: {e}")
            try:
                track.stop()
            except Exception:
                pass
            self._screen_track = old
            return False
        if old is not None:
            try:
                old.stop()
            except Exception:
                pass
        self.video_mode = "screen"
        self._apply_link_tier()
        self._force_keyframe(target, 0.25)
        self.set_share_audio(with_audio)
        log(f"sharing at {quality} / {fps} fps")
        return True

    async def stop_screen_share(self, resume_camera: bool = False,
                                camera_device=None) -> bool:
        old, self._screen_track = self._screen_track, None
        if old is not None:
            try:
                old.stop()
            except Exception:
                pass
        self.set_share_audio(False)
        self.video_mode = "idle"   # the screen is gone -- let the camera take over again
        if resume_camera and camera_device is not None:
            return await self.switch_camera(camera_device, enabled=True)
        self._use_idle_video()
        return True

    def set_screen_quality(self, quality: str):
        if quality in ScreenTrack.HEIGHTS:
            self._share_quality_base = quality
        if self._screen_track is not None:
            self._apply_link_tier()
            self._force_keyframe(self._camera_sender, 0.2)

    def set_screen_fps(self, fps: int):
        self._share_fps_base = max(5, min(60, int(fps)))
        if self._screen_track is not None:
            self._apply_link_tier()

    def set_share_audio(self, enabled: bool) -> bool:
        if self._system_audio is None:
            self.audio_sharing = False
            return False
        self.audio_sharing = bool(enabled)
        if self.audio_sharing:
            return self._system_audio.start_sharing()
        self._system_audio.stop_sharing()
        return True

    def set_playback_volume(self, volume: float):
        """0.0 - 2.0 playback gain for everything the other side sends."""
        self.playback_volume = max(0.0, min(2.0, float(volume)))
        for sink in self._audio_sinks:
            sink.set_volume(self.playback_volume)

    def screen_audio_level(self) -> float:
        if self._system_audio is None or not self.audio_sharing:
            return 0.0
        return float(getattr(self._system_audio, "level", 0.0) or 0.0)

    async def end_call(self, notify_peer: bool = True):
        if self._ending:
            return  # already tearing down -- pc.close() re-triggers this event, ignore the echo
        self._ending = True
        try:
            if notify_peer and self.peer_id:
                try:
                    await self.session.send_rtc_signal("end", self.peer_id, "{}")
                except Exception as exc:
                    print(f"[calling] could not send the end signal: {exc}")
            if self._watchdog_task and not self._watchdog_task.done():
                self._watchdog_task.cancel()
            if self._video_task and not self._video_task.done():
                self._video_task.cancel()
            if self._stats_task and not self._stats_task.done():
                self._stats_task.cancel()
            self._link_tier = 0
            if self.on_link_quality:
                try:
                    self.on_link_quality("")
                except Exception:
                    pass
            for sink in self._audio_sinks:
                sink.stop()
            self._audio_sinks.clear()
            for vsink in self._video_sinks:
                vsink.stop()
            self._video_sinks.clear()
            mic, self._mic_track = self._mic_track, None
            if mic is not None:
                try:
                    mic.stop()
                except Exception:
                    pass
            cam, self._camera_track = self._camera_track, None
            if cam is not None:
                try:
                    cam.stop()
                except Exception:
                    pass
            scr, self._screen_track = self._screen_track, None
            if scr is not None:
                try:
                    scr.stop()
                except Exception:
                    pass
            idle, self._idle_video = self._idle_video, None
            if idle is not None:
                try:
                    idle.stop()
                except Exception:
                    pass
            sysaudio, self._system_audio = self._system_audio, None
            if sysaudio is not None:
                try:
                    sysaudio.stop()
                except Exception:
                    pass
            self._camera_sender = None
            self.video_mode = "idle"
            self.audio_sharing = False
            if self.pc:
                pc, self.pc = self.pc, None
                await pc.close()
            self.player = None
            self._pending_ice.clear()
            if self.on_call_ended:
                self.on_call_ended()
            self.peer_id = None
        finally:
            self._ending = False