"""Phone mic link: HTTPS upload, buffer rebuild, and reference timing through a fake phone."""
import http.client
import ssl
import threading
import time
from collections import deque

import numpy as np
import pytest

pytest.importorskip("cryptography")

from dsptuner.measure import exp_sweep
from dsptuner.phonemic import (PhoneAudioSession, PhoneMicServer, find_first_sweep, measurement_from_recording,
                               resample)


@pytest.fixture()
def server(tmp_path):
    s = PhoneMicServer(port=0, host="127.0.0.1", cert_dir=str(tmp_path))
    yield s
    s.close()


def _post(server, start, data, token=None, session="abc", rate=48000):
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    c = http.client.HTTPSConnection("127.0.0.1", server.port, context=ctx, timeout=5)
    body = np.asarray(data, dtype="<f4").tobytes()
    c.request("POST", "/audio", body=body, headers={
        "X-Token": token or server.token, "X-Start": str(start), "X-Rate": str(rate),
        "X-Session": session, "X-Device": "Test phone", "Content-Type": "application/octet-stream"})
    r = c.getresponse()
    r.read()
    c.close()
    return r.status


def test_page_and_upload_out_of_order(server):
    ctx = ssl.create_default_context(); ctx.check_hostname = False; ctx.verify_mode = ssl.CERT_NONE
    c = http.client.HTTPSConnection("127.0.0.1", server.port, context=ctx, timeout=5)
    c.request("GET", "/?k=" + server.token)
    page = c.getresponse().read().decode()
    assert "Start microphone" in page
    c.close()
    assert _post(server, 0, np.zeros(10), token="wrong") == 403
    a = np.arange(0, 100) / 1000.0
    assert _post(server, 50, a[50:]) == 200          # later chunk first
    assert _post(server, 0, a[:50]) == 200
    got = server.read(0, 100, timeout=1)
    assert np.allclose(got, a, atol=1e-6)
    assert server.connected and server.rate == 48000 and server.device_name == "Test phone"
    # a reloaded page (new session) starts a fresh buffer
    assert _post(server, 0, np.ones(10), session="new") == 200
    assert server.position() == ("new", 10)


def test_resample_keeps_timing():
    fs_in, fs_out = 44100, 48000
    x = np.zeros(fs_in); x[22050] = 1.0
    y = resample(x, fs_in, fs_out)
    assert abs(int(np.argmax(np.abs(y))) - 24000) <= 1


def test_find_first_sweep_with_louder_second():
    fs = 48000
    sweep, inv = exp_sweep(fs, 1.0)
    gap = int(0.5 * fs)
    rec = np.zeros(4 * fs)
    lead = 7777
    rec[lead:lead + len(sweep)] += 0.2 * sweep
    rec[lead + len(sweep) + gap:lead + 2 * len(sweep) + gap] += 1.0 * sweep
    assert abs(find_first_sweep(rec, sweep, inv, fs, spacing=len(sweep) + gap) - lead) <= 2


class FakeOutput:
    """Runs the output callback faster than real time and feeds a fake phone."""

    def __init__(self, phone):
        self.phone = phone
        self._stop = False

    def start(self, cb):
        def loop():
            while not self._stop:
                buf = np.zeros((1024, 2), dtype=np.float32)
                cb(buf, 1024)
                self.phone.hear(buf[:, 0].astype(np.float64))
                time.sleep(0.002)
        self.t = threading.Thread(target=loop, daemon=True)
        self.t.start()

    def stop(self):
        self._stop = True

    def close(self):
        self._stop = True


class FakePhone:
    """Speaker delays -> mic samples -> server, with a lag and an index offset."""

    def __init__(self, server, delays_ms, fs=48000, lag_blocks=12, offset=123456):
        self.server, self.fs, self.delays = server, fs, delays_ms
        self.active = None
        self.idx = offset
        self.hist = np.zeros(4096)
        self.queue = deque()
        self.lag = lag_blocks
        self.rng = np.random.default_rng(1)

    def hear(self, out):
        self.hist = np.concatenate([self.hist, out])[-(4096 + len(out)):]
        d = int(round(self.delays[self.active] * 1e-3 * self.fs))
        n = len(out)
        mic = self.hist[len(self.hist) - n - d:len(self.hist) - d] * 0.5 + self.rng.normal(0, 1e-4, n)
        self.queue.append((self.idx, mic))
        self.idx += n
        while len(self.queue) > self.lag:
            s, m = self.queue.popleft()
            self.server._receive("phone1", s, self.fs, m, "Fake phone")


def test_reference_timing_through_phone(server):
    phone = FakePhone(server, {1: 3.0, 2: 4.5})
    phone.active = 1
    out = FakeOutput(phone)
    sess = PhoneAudioSession(server, output=out)
    try:
        time.sleep(0.3)

        def switch_to(ch):
            def f():
                phone.active = ch
            return f
        phone.active = 1
        m_ref = sess.measure_with_reference(switch_to(1), duration=1.0, gap_s=0.8)
        phone.active = 1
        m_2 = sess.measure_with_reference(switch_to(2), duration=1.0, gap_s=0.8)
    finally:
        sess.close()
    assert abs(m_ref.arrival_s) < 0.1e-3
    assert abs((m_2.arrival_s - m_ref.arrival_s) - 1.5e-3) < 0.1e-3
