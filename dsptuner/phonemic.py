"""Use a phone (iPhone or Android) as the measurement mic over Wi-Fi.

The app runs a small HTTPS server on the local network. The phone opens the
page in its browser (Safari or Chrome) by scanning a QR code, and streams raw
mic samples back to the app. Each chunk carries its sample index from the
phone's audio clock, so the recording is rebuilt exactly even when network
packets arrive late or out of order.

Timing: network lag is unknown and changes, so phone measurements always use
the reference-speaker method (two sweeps in one recording, see
measure.measurement_from_pair). A small clock-rate difference between the phone
and the computer shifts every channel by the same amount, because the gap
between the two sweeps is always the same, so it cancels in time alignment.

HTTPS is needed because browsers only allow the mic on secure pages. The app
makes its own self-signed certificate, so the phone shows a one-time warning
that has to be accepted.
"""
from __future__ import annotations

import datetime
import ipaddress
import json
import os
import secrets
import socket
import ssl
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from math import gcd
from typing import Dict, List, Optional, Tuple

import numpy as np
from scipy import signal

from .measure import (MicCalibration, Measurement, arrival_index, exp_sweep, impulse_response,
                      ir_to_measurement, measurement_from_pair)

DEFAULT_PORT = 8765
MAX_CHUNK_BYTES = 2_000_000
KEEP_SECONDS = 90
MAX_NETWORK_LAG_S = 2.0


# ------------------------------------------------------------ helpers

def config_dir() -> str:
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
    elif sys.platform == "darwin":
        base = os.path.expanduser("~/Library/Application Support")
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    d = os.path.join(base, "DSP Tuner")
    os.makedirs(d, exist_ok=True)
    return d


def local_ips() -> List[str]:
    """LAN addresses of this computer, the default-route one first. Nothing is sent."""
    ips: List[str] = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("10.255.255.255", 1))     # UDP connect only picks a route
            ips.append(s.getsockname()[0])
        finally:
            s.close()
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip not in ips:
                ips.append(ip)
    except OSError:
        pass
    good = [ip for ip in ips if not ip.startswith("127.") and not ip.startswith("169.254.")]
    return good or ["127.0.0.1"]


def ensure_certificate(directory: Optional[str] = None) -> Tuple[str, str]:
    """Self-signed certificate for the local HTTPS server, made once and reused
    so the phone only has to accept the warning the first time."""
    directory = directory or config_dir()
    cert_path = os.path.join(directory, "phone-mic-cert.pem")
    key_path = os.path.join(directory, "phone-mic-key.pem")
    if os.path.exists(cert_path) and os.path.exists(key_path):
        return cert_path, key_path
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "DSP Tuner phone mic")])
    alt = [x509.DNSName("localhost")]
    for ip in local_ips():
        try:
            alt.append(x509.IPAddress(ipaddress.ip_address(ip)))
        except ValueError:
            pass
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=825))
            .add_extension(x509.SubjectAlternativeName(alt), critical=False)
            .sign(key, hashes.SHA256()))
    with open(key_path, "wb") as f:
        f.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                  serialization.NoEncryption()))
    with open(cert_path, "wb") as f:
        f.write(cert.public_bytes(serialization.Encoding.PEM))
    return cert_path, key_path


def resample(x: np.ndarray, rate_in: int, rate_out: int) -> np.ndarray:
    if rate_in == rate_out:
        return x
    g = gcd(int(rate_in), int(rate_out))
    return signal.resample_poly(x, rate_out // g, rate_in // g)


def find_first_sweep(rec: np.ndarray, sweep: np.ndarray, inv: np.ndarray, fs: int,
                     spacing: Optional[int] = None) -> int:
    """Index in rec where the (first) sweep starts. With spacing set, the
    recording holds two sweeps that far apart, and the earlier one is returned
    even when the later one is louder."""
    ir = impulse_response(rec, inv, len(sweep))
    env = np.abs(signal.hilbert(ir))
    k = int(np.argmax(env))
    if spacing is not None and k - spacing >= 0:
        w = int(0.03 * fs)
        a, b = max(0, k - spacing - w), k - spacing + w
        j = a + int(np.argmax(env[a:b]))
        if env[j] > 0.05 * env[k]:
            k = j
    return k


# ------------------------------------------------------------ server

class PhoneMicServer:
    """HTTPS server that receives mic samples from the phone's browser."""

    def __init__(self, port: int = DEFAULT_PORT, host: str = "0.0.0.0", cert_dir: Optional[str] = None):
        self.token = secrets.token_urlsafe(9)
        self.rate: Optional[int] = None
        self.session: Optional[str] = None
        self.last_seen = 0.0
        self.level_db = -120.0
        self.measuring = False
        self.device_name = ""
        self._chunks: Dict[int, np.ndarray] = {}
        self._end = 0
        self._cond = threading.Condition()
        cert, key = ensure_certificate(cert_dir)
        self._ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self._ctx.load_cert_chain(cert, key)
        handler = _make_handler(self)
        last_exc: Optional[Exception] = None
        for p in [port] + list(range(port + 1, port + 20)) + [0]:
            try:
                self._httpd = _TLSServer((host, p), handler, self._ctx)
                break
            except OSError as exc:
                last_exc = exc
        else:  # pragma: no cover
            raise OSError(f"no free port for the phone mic server: {last_exc}")
        self.port = self._httpd.server_address[1]
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

    # ---- addresses
    def urls(self) -> List[str]:
        return [f"https://{ip}:{self.port}/?k={self.token}" for ip in local_ips()]

    @property
    def url(self) -> str:
        return self.urls()[0]

    @property
    def connected(self) -> bool:
        return self.rate is not None and time.time() - self.last_seen < 2.0

    # ---- data in (called by the HTTP handler)
    def _receive(self, session: str, start: int, rate: int, data: np.ndarray, device: str = "") -> None:
        with self._cond:
            if session != self.session or rate != self.rate:
                self._chunks.clear()
                self._end = 0
                self.session, self.rate = session, rate
            self.device_name = device or self.device_name
            self._chunks[start] = data
            self._end = max(self._end, start + len(data))
            self.last_seen = time.time()
            if len(data):
                peak = float(np.max(np.abs(data)))
                self.level_db = 20 * np.log10(peak + 1e-9)
            cutoff = self._end - KEEP_SECONDS * rate
            for s in [s for s, d in self._chunks.items() if s + len(d) < cutoff]:
                del self._chunks[s]
            self._cond.notify_all()

    # ---- data out
    def position(self) -> Tuple[Optional[str], int]:
        with self._cond:
            return self.session, self._end

    def read(self, start: int, end: int, timeout: float = 10.0, session: Optional[str] = None) -> np.ndarray:
        """Samples [start, end) in the phone's own clock, waiting for them to arrive."""
        deadline = time.time() + timeout
        with self._cond:
            while self._end < end:
                left = deadline - time.time()
                if left <= 0:
                    raise TimeoutError("The phone stopped sending sound. Keep the page open with the screen on, "
                                       "and check that the phone is on the same Wi-Fi.")
                self._cond.wait(min(left, 0.25))
                if session is not None and self.session != session:
                    raise RuntimeError("The phone page was reloaded during the measurement. Please try again.")
            out = np.zeros(end - start, dtype=np.float64)
            for s, d in self._chunks.items():
                a, b = max(s, start), min(s + len(d), end)
                if a < b:
                    out[a - start:b - start] = d[a - s:b - s]
            return out

    def wait_connected(self, timeout: float = 0.0) -> bool:
        deadline = time.time() + timeout
        while not self.connected:
            if time.time() >= deadline:
                return False
            time.sleep(0.1)
        return True

    def close(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()


class _TLSServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, addr, handler, ctx):
        self._ctx = ctx
        super().__init__(addr, handler)

    def finish_request(self, request, client_address):
        # TLS handshake happens in the per-connection thread, so a slow or
        # refused handshake (the phone's first "not private" warning) can't
        # stall the server.
        try:
            request.settimeout(15)
            tls = self._ctx.wrap_socket(request, server_side=True)
        except (ssl.SSLError, OSError):
            return
        try:
            super().finish_request(tls, client_address)
        finally:
            try:
                tls.close()
            except OSError:
                pass

    def handle_error(self, request, client_address):  # quiet: phones drop connections all the time
        pass


def _make_handler(server: PhoneMicServer):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def _send(self, code: int, body: bytes, ctype: str = "text/plain; charset=utf-8"):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            path = self.path.split("?")[0]
            if path in ("/", "/index.html"):
                self._send(200, PHONE_PAGE.encode("utf-8"), "text/html; charset=utf-8")
            elif path == "/tap.js":
                self._send(200, WORKLET_JS.encode("utf-8"), "application/javascript")
            elif path == "/status":
                body = json.dumps({"measuring": server.measuring}).encode()
                self._send(200, body, "application/json")
            else:
                self._send(404, b"not found")

        def do_POST(self):
            if self.path.split("?")[0] != "/audio":
                self._send(404, b"not found")
                return
            if not secrets.compare_digest(self.headers.get("X-Token", ""), server.token):
                self._send(403, b"Scan the QR code in DSP Tuner again.")
                return
            try:
                n = int(self.headers.get("Content-Length", "0"))
                start = int(self.headers["X-Start"])
                rate = int(float(self.headers["X-Rate"]))
                session = self.headers.get("X-Session", "")[:64]
                device = self.headers.get("X-Device", "")[:80]
            except (KeyError, ValueError):
                self._send(400, b"bad request")
                return
            if n <= 0 or n > MAX_CHUNK_BYTES or n % 4 or not (8000 <= rate <= 192000) or start < 0:
                self._send(400, b"bad chunk")
                return
            body = self.rfile.read(n)
            data = np.frombuffer(body, dtype="<f4").astype(np.float64)
            server._receive(session, start, rate, data, device)
            self._send(200, json.dumps({"measuring": server.measuring}).encode(), "application/json")

    return Handler


# ------------------------------------------------------------ measurement session

class PhoneAudioSession:
    """Plays sweeps on a local output device and records them with the phone.

    Same interface as measure.AudioSession. `output` can be injected for tests:
    any object with start(callback) where callback(outdata, frames) fills the
    buffer, and a close() method."""

    def __init__(self, server: PhoneMicServer, output_device=None, fs: int = 48000,
                 output_channels: int = 2, output=None):
        self.server = server
        self.fs = fs
        self._clock = 0
        self._jobs: List[dict] = []
        self._lock = threading.Lock()
        if output is None:
            import sounddevice as sd

            def cb(outdata, frames, time_info, status):  # pragma: no cover - needs audio HW
                self._fill(outdata, frames)
            self._stream = sd.OutputStream(samplerate=fs, device=output_device, channels=output_channels,
                                           dtype="float32", callback=cb, latency="high")
            self._stream.start()
        else:
            self._stream = output
            output.start(self._fill)

    def _fill(self, outdata, frames):
        outdata.fill(0)
        t0 = self._clock
        with self._lock:
            for job in self._jobs:
                s, sig = job["start"], job["signal"]
                a, b = max(t0, s), min(t0 + frames, s + len(sig))
                if a < b:
                    outdata[a - t0:b - t0, :] += (sig[a - s:b - s] * job["gain"])[:, None]
                if t0 + frames >= s + len(sig):
                    job["done"].set()
        self._clock += frames

    def _play(self, sig: np.ndarray, gain: float, on_start=None) -> None:
        start = self._clock + int(0.3 * self.fs)
        job = {"start": start, "signal": sig.astype(np.float32), "gain": gain, "done": threading.Event()}
        with self._lock:
            self._jobs.append(job)
        if on_start:
            on_start(start)
        ok = job["done"].wait(timeout=len(sig) / self.fs + 5)
        with self._lock:
            self._jobs.remove(job)
        if not ok:
            raise TimeoutError("audio output stopped")

    def play_record(self, sig: np.ndarray, gain: float = 0.25, tail_s: float = 0.6, on_start=None) -> np.ndarray:
        """Plays sig and returns what the phone heard, resampled to self.fs.
        The sound is somewhere inside, after an unknown network delay."""
        srv = self.server
        if not srv.wait_connected(timeout=3.0):
            raise RuntimeError("The phone isn't connected. Scan the QR code in the Auto-tune tab with the phone, "
                               "tap Start microphone, and keep the page open.")
        session, p0 = srv.position()
        rate = srv.rate or self.fs
        srv.measuring = True
        try:
            self._play(sig, gain, on_start)
            first = max(0, p0 - int(0.2 * rate))
            last = p0 + int((0.3 + len(sig) / self.fs + tail_s + MAX_NETWORK_LAG_S) * rate)
            rec = srv.read(first, last, timeout=MAX_NETWORK_LAG_S + 8, session=session)
        finally:
            srv.measuring = False
        return resample(rec, rate, self.fs)

    def measure(self, duration: float = 3.0, label: str = "", mic_cal: Optional[MicCalibration] = None,
                level: float = 0.25) -> Measurement:
        sweep, inv = exp_sweep(self.fs, duration)
        rec = self.play_record(sweep, gain=level)
        k = find_first_sweep(rec, sweep, inv, self.fs)
        rec = rec[max(0, k - int(0.1 * self.fs)):]
        ir = impulse_response(rec, inv, len(sweep))
        return ir_to_measurement(ir, self.fs, label=label, mic_cal=mic_cal)

    def measure_with_reference(self, switch, duration: float = 2.5, label: str = "",
                               mic_cal: Optional[MicCalibration] = None, level: float = 0.25,
                               gap_s: float = 1.4) -> Measurement:
        sweep, inv = exp_sweep(self.fs, duration)
        gap = int(gap_s * self.fs)
        sig = np.concatenate([sweep, np.zeros(gap), sweep])
        switch_at = {}

        def on_start(start):
            switch_at["t"] = start + len(sweep) + gap // 2

        def switcher():
            while "t" not in switch_at:
                time.sleep(0.005)
            while self._clock < switch_at["t"]:
                time.sleep(0.005)
            switch()

        th = threading.Thread(target=switcher, daemon=True)
        th.start()
        rec = self.play_record(sig, gain=level, on_start=on_start)
        th.join(timeout=5)
        return measurement_from_recording(rec, sweep, inv, gap, self.fs, label, mic_cal)

    def close(self) -> None:
        try:
            self._stream.stop()
        except Exception:
            pass
        self._stream.close()


def measurement_from_recording(rec: np.ndarray, sweep: np.ndarray, inv: np.ndarray, gap: int, fs: int,
                               label: str = "", mic_cal: Optional[MicCalibration] = None) -> Measurement:
    """Like measurement_from_pair, but first finds where the reference sweep
    starts, since the phone recording has an unknown lead-in."""
    second = len(sweep) + gap
    k = find_first_sweep(rec, sweep, inv, fs, spacing=second)
    rec = rec[max(0, k - int(0.1 * fs)):]
    need = second + len(sweep) + int(0.5 * fs)
    if len(rec) < need:
        rec = np.pad(rec, (0, need - len(rec)))
    return measurement_from_pair(rec, sweep, inv, gap, fs, label, mic_cal)


# ------------------------------------------------------------ the phone's page

WORKLET_JS = r"""
class Tap extends AudioWorkletProcessor {
  process(inputs) {
    const ch = inputs[0] && inputs[0][0];
    if (ch) this.port.postMessage(ch.slice(0));
    return true;
  }
}
registerProcessor('tap', Tap);
"""

PHONE_PAGE = r"""<!doctype html>
<html lang="en"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#1f2530">
<title>DSP Tuner mic</title>
<style>
  :root { --bg:#1f2530; --panel:#2a3140; --border:#3d4659; --text:#e8ebf1; --muted:#9aa3b4; --accent:#ff5a1f; --good:#3ccf8e; --bad:#ff5c5c; }
  * { box-sizing:border-box; }
  body { margin:0; background:var(--bg); color:var(--text); font:16px/1.45 -apple-system, system-ui, "Segoe UI", Roboto, sans-serif;
         padding: max(20px, env(safe-area-inset-top)) 16px 24px; }
  h1 { font-size:22px; margin:4px 0 2px; } .muted { color:var(--muted); }
  .card { background:var(--panel); border:1px solid var(--border); border-radius:14px; padding:16px; margin-top:16px; }
  button { width:100%; font:inherit; font-weight:700; color:#fff; background:var(--accent); border:0; border-radius:12px; padding:16px; }
  button:disabled { background:var(--border); color:var(--muted); }
  .status { display:flex; align-items:center; gap:10px; font-weight:600; }
  .dot { width:12px; height:12px; border-radius:50%; background:var(--muted); flex:none; }
  .dot.ok { background:var(--good); } .dot.bad { background:var(--bad); } .dot.busy { background:var(--accent); }
  .meter { height:14px; background:var(--bg); border-radius:7px; overflow:hidden; margin-top:12px; }
  .meter > div { height:100%; width:0; background:var(--good); transition:width .1s; }
  ol { padding-left:20px; margin:8px 0 0; } li { margin:4px 0; }
  .big { font-size:20px; }
</style></head>
<body>
  <h1>DSP Tuner mic</h1>
  <div class="muted">This phone becomes the measurement mic.</div>

  <div class="card">
    <button id="go">Start microphone</button>
    <div class="status" style="margin-top:14px"><div class="dot" id="dot"></div><div id="msg">Not started</div></div>
    <div class="meter"><div id="bar"></div></div>
    <div class="muted" id="info" style="margin-top:8px"></div>
  </div>

  <div class="card">
    <b>For an accurate result</b>
    <ol class="muted">
      <li>Hold or mount the phone where your head is in the driver's seat, with the bottom mic pointing at the roof.</li>
      <li>Keep this page open with the screen on until the computer says it's done.</li>
      <li id="ios-tip" style="display:none">iPhone: in Control Center, set <b>Mic Mode</b> to <b>Standard</b> or <b>Wide Spectrum</b>, not Voice Isolation.</li>
      <li>Engine off, doors closed, no talking during the sweeps.</li>
    </ol>
  </div>

<script>
(() => {
  const qs = new URLSearchParams(location.search);
  const TOKEN = qs.get('k') || '';
  const SESSION = Math.random().toString(36).slice(2) + Date.now().toString(36);
  const ua = navigator.userAgent;
  const isIOS = /iPhone|iPad|iPod/.test(ua) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
  const DEVICE = isIOS ? 'iPhone' : (/Android/.test(ua) ? 'Android phone' : 'Phone');
  if (isIOS) document.getElementById('ios-tip').style.display = '';
  const $ = id => document.getElementById(id);
  const go = $('go'), dot = $('dot'), msg = $('msg'), bar = $('bar'), info = $('info');
  let ctx, idx = 0, pending = [], pendingLen = 0, peak = 0, lastOk = 0, failures = 0, measuring = false, wake = null;

  function status(cls, text) { dot.className = 'dot ' + cls; msg.textContent = text; }
  if (!TOKEN) status('bad', 'Open this page by scanning the QR code in DSP Tuner.');
  if (!window.isSecureContext || !navigator.mediaDevices) {
    status('bad', 'The browser blocked the mic on this page. Open it from the QR code (https) and accept the warning.');
    go.disabled = true;
  }

  async function keepAwake() {
    try { if ('wakeLock' in navigator) { wake = await navigator.wakeLock.request('screen'); } } catch (e) {}
  }
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible' && ctx) { keepAwake(); if (ctx.state !== 'running') ctx.resume(); }
  });

  function send(start, buf, tries) {
    fetch('/audio', { method: 'POST', body: buf.buffer, cache: 'no-store',
      headers: { 'Content-Type': 'application/octet-stream', 'X-Token': TOKEN, 'X-Start': String(start),
                 'X-Rate': String(ctx.sampleRate), 'X-Session': SESSION, 'X-Device': DEVICE } })
      .then(r => {
        if (r.status === 403) { status('bad', 'This link is out of date. Scan the QR code in DSP Tuner again.'); return null; }
        if (!r.ok) throw new Error(r.status);
        lastOk = Date.now(); failures = 0; return r.json();
      })
      .then(j => { if (j) measuring = !!j.measuring; })
      .catch(() => { if (tries < 3) setTimeout(() => send(start, buf, tries + 1), 150); else failures++; });
  }

  function flush() {
    const buf = new Float32Array(pendingLen);
    let o = 0; for (const p of pending) { buf.set(p, o); o += p.length; }
    const start = idx; idx += pendingLen; pending = []; pendingLen = 0;
    send(start, buf, 0);
  }

  function onSamples(a) {
    pending.push(a); pendingLen += a.length;
    for (let i = 0; i < a.length; i++) { const v = Math.abs(a[i]); if (v > peak) peak = v; }
    if (pendingLen >= Math.round(ctx.sampleRate * 0.1)) flush();
  }

  setInterval(() => {
    const db = 20 * Math.log10(peak + 1e-9); peak = 0;
    bar.style.width = Math.max(0, Math.min(100, (db + 70) / 70 * 100)) + '%';
    bar.style.background = db > -3 ? 'var(--bad)' : 'var(--good)';
    if (!ctx) return;
    const age = Date.now() - lastOk;
    if (age > 3000 || failures > 2) status('bad', "Can't reach the computer. Same Wi-Fi? Is DSP Tuner still open?");
    else if (measuring) status('busy', 'Measuring. Keep still and quiet.');
    else status('ok', 'Connected. Start the measurement on the computer.');
  }, 250);

  go.onclick = async () => {
    go.disabled = true; status('busy', 'Starting the mic...');
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: {
        echoCancellation: false, noiseSuppression: false, autoGainControl: false, channelCount: 1 } });
      ctx = new (window.AudioContext || window.webkitAudioContext)();
      const src = ctx.createMediaStreamSource(stream);
      if (ctx.audioWorklet) {
        await ctx.audioWorklet.addModule('/tap.js');
        const node = new AudioWorkletNode(ctx, 'tap', { numberOfInputs: 1, numberOfOutputs: 1, channelCount: 1 });
        node.port.onmessage = e => onSamples(e.data);
        const mute = ctx.createGain(); mute.gain.value = 0;
        src.connect(node); node.connect(mute); mute.connect(ctx.destination);
      } else {
        const sp = ctx.createScriptProcessor(4096, 1, 1);
        sp.onaudioprocess = e => onSamples(new Float32Array(e.inputBuffer.getChannelData(0)));
        const mute = ctx.createGain(); mute.gain.value = 0;
        src.connect(sp); sp.connect(mute); mute.connect(ctx.destination);
      }
      await ctx.resume();
      keepAwake();
      lastOk = Date.now();
      go.textContent = 'Microphone on';
      info.textContent = DEVICE + ' mic, ' + ctx.sampleRate + ' Hz';
    } catch (e) {
      go.disabled = false;
      status('bad', 'Could not start the mic: ' + (e && e.message ? e.message : e) + '. Allow microphone access and try again.');
    }
  };
})();
</script>
</body></html>
"""
