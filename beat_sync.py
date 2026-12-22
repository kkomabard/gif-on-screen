"""PC에서 나오는 소리를 듣고 BPM과 박자 위치를 찾는 모듈.

소리는 WASAPI 루프백으로 메모리에서만 분석하고, 저장하거나 어디로 보내지 않음.
"""
import collections
import math
import threading
import time

import numpy as np
import pyaudiowpatch as pyaudio

ENV_RATE = 100  # 소리 변화량(온셋)을 1초에 몇 번 재는지
FFT_SIZE = 2048
HISTORY = 10.0  # BPM 계산에 쓰는 최근 길이(초)
MIN_HISTORY = 4.0  # 이만큼은 들어야 BPM을 냄
BPM_MIN, BPM_MAX = 60.0, 200.0
SILENCE = 1e-4  # 이보다 작은 소리는 무음으로 봄
MIN_CONFIDENCE = 0.2  # 말소리처럼 박자가 없는 소리를 거르는 기준
REOPEN_AFTER = 5.0  # 이만큼 조용하면 출력 장치가 바뀌었을 수 있으므로 다시 엶


def estimate_beat(env):
    """온셋 배열에서 (bpm, 마지막 박자가 끝에서 몇 초 전인지, 확신도)를 구함. 없으면 None."""
    n = len(env)
    if n < MIN_HISTORY * ENV_RATE:
        return None
    # 천천히 변하는 음량은 빼고 튀는 부분만 남김
    x = env - np.convolve(env, np.ones(ENV_RATE) / ENV_RATE, "same")
    x = np.maximum(x, 0)
    x = np.convolve(x, [0.25, 0.5, 0.25], "same")
    x = x - x.mean()
    if not x.any():
        return None

    spec = np.fft.rfft(x, 2 * n)
    ac = np.fft.irfft(np.abs(spec) ** 2)[:n]
    ac = ac / ac[0] * n / (n - np.arange(n) * 0.999)  # 뒤로 갈수록 겹치는 길이가 줄어드는 것을 보정
    bpms = np.arange(BPM_MIN, BPM_MAX, 0.25)
    lags = 60.0 * ENV_RATE / bpms
    ks = [k for k in (1, 2, 3, 4) if k * lags[0] < n * 0.8]
    comb = np.mean([np.interp(k * lags, np.arange(n), ac) for k in ks], axis=0)
    # 절반이나 두 배 빠르기로 헷갈리지 않게 흔한 빠르기(120 근처)에 가중치를 줌
    prior = np.exp(-0.5 * (np.log2(bpms / 120.0) / 0.8) ** 2)
    best = int(np.argmax(comb * prior))
    confidence = float(comb[best])
    if confidence < MIN_CONFIDENCE:
        return None

    # 고른 빠르기 주변을 촘촘히 살피며, 박자 간격으로 접었을 때 가장 잘 모이는 빠르기와 위치를 찾음
    ages = (n - 1 - np.arange(n)) / ENV_RATE  # 끝에서 몇 초 전인지
    fine = bpms[best] * np.linspace(0.98, 1.02, 41)
    turns = np.exp(-2j * np.pi * np.outer(fine / 60.0, ages))
    z = np.stack([turns @ x, turns**2 @ x, turns**3 @ x], axis=1)
    i = int(np.argmax((np.abs(z) ** 2).sum(axis=1)))
    phases = np.arange(64) / 64
    fit = sum((z[i, h] * np.exp(2j * np.pi * (h + 1) * phases)).real for h in range(3))
    bpm = float(fine[i])
    return bpm, float(phases[int(np.argmax(fit))] * 60.0 / bpm), confidence


class OnsetMeter:
    """소리 조각을 받아 온셋 배열을 이어서 만듦."""

    def __init__(self, rate):
        self.hop = rate / ENV_RATE
        self.window = np.hanning(FFT_SIZE).astype(np.float32)
        freqs = np.fft.rfftfreq(FFT_SIZE, 1 / rate)
        # 킥과 베이스가 박자를 가장 잘 나타내므로 저음을 따로 떼어 더 크게 봄
        edges = [30, 150, 400, 1000, 2500, 6000, 12000]
        self.bands = [(freqs >= lo) & (freqs < hi) for lo, hi in zip(edges, edges[1:])]
        self.weights = np.array([3, 1, 1, 1, 1, 1], dtype=float)
        self.audio = np.zeros(0, np.float32)
        self.start = 0  # self.audio 첫 샘플의 번호
        self.count = 0  # 지금까지 만든 온셋 수
        self.prev = None
        self.env = collections.deque(maxlen=int(HISTORY * ENV_RATE))

    def feed(self, samples):
        self.audio = np.concatenate([self.audio, samples])
        while True:
            pos = round(self.count * self.hop) - self.start
            if pos + FFT_SIZE > len(self.audio):
                break
            mag = np.abs(np.fft.rfft(self.audio[pos:pos + FFT_SIZE] * self.window))
            level = np.array([np.log1p(10 * mag[b].mean()) for b in self.bands])
            if self.prev is not None:
                self.env.append(float(self.weights @ np.maximum(level - self.prev, 0)))
            self.prev = level
            self.count += 1
        cut = min(max(0, round(self.count * self.hop) - self.start), len(self.audio))
        self.audio = self.audio[cut:]
        self.start += cut

    def last_sample(self):
        """마지막 온셋이 가리키는 샘플 번호 (분석 창의 가운데)."""
        return (self.count - 1) * self.hop + FFT_SIZE / 2


class TempoLock:
    """잠깐의 오판으로 빠르기가 튀지 않게, 새 빠르기는 연달아 나올 때만 받아들임."""

    def __init__(self):
        self.bpm = self.candidate = None
        self.hits = self.misses = 0

    def update(self, bpm):
        """bpm 은 이번 계산 결과나 None. 이번 결과의 박자 위치를 써도 되면 True."""
        if bpm is None:
            self.misses += 1
            if self.misses >= 6:
                self.bpm = self.candidate = None
            return False
        self.misses = 0
        if self.bpm and abs(bpm / self.bpm - 1) < 0.03:
            self.bpm += 0.3 * (bpm - self.bpm)
            self.candidate = None
            return True
        if self.candidate and abs(bpm / self.candidate - 1) < 0.03:
            self.hits += 1
        else:
            self.hits = 1
        self.candidate = bpm
        if self.hits >= (4 if self.bpm else 2):
            self.bpm, self.candidate = bpm, None
            return True
        return False


class BeatTracker:
    """뒤에서 소리를 듣는 스레드.

    beat 는 (bpm, 박자가 있었던 perf_counter 시각) 또는 박자를 못 찾았으면 None.
    state 는 "listening"(찾는 중), "silent"(무음), "beat"(찾음), "error"(소리를 들을 수 없음).
    """

    def __init__(self):
        self.beat, self.state = None, "listening"
        self.stopping = threading.Event()
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def stop(self):
        self.stopping.set()

    def run(self):
        while not self.stopping.is_set():
            try:
                self.listen()
            except Exception:  # 출력 장치가 없거나 빠졌음. 잠시 뒤 다시 시도
                self.beat, self.state = None, "error"
                self.stopping.wait(3)
        self.beat = None

    def listen(self):
        """지금의 기본 출력 장치를 들음. 오래 조용하면 돌아가서 장치를 다시 고름."""
        chunks = collections.deque()

        def on_audio(data, frames, info, status):
            chunks.append((time.perf_counter(), data))
            return None, pyaudio.paContinue

        pa = pyaudio.PyAudio()
        try:
            dev = pa.get_default_wasapi_loopback()
            rate, channels = int(dev["defaultSampleRate"]), dev["maxInputChannels"]
            stream = pa.open(
                format=pyaudio.paFloat32, channels=channels, rate=rate, input=True,
                input_device_index=dev["index"], frames_per_buffer=rate // 100, stream_callback=on_audio,
            )
            try:
                self.analyze(chunks, rate, channels, stream)
            finally:
                stream.close()
        finally:
            pa.terminate()

    def analyze(self, chunks, rate, channels, stream):
        meter, lock, clock, total = OnsetMeter(rate), TempoLock(), collections.deque(maxlen=200), 0
        opened, heard = time.perf_counter(), 0.0  # heard 는 마지막으로 소리가 난 시각
        while not self.stopping.wait(0.5):
            if not stream.is_active():
                raise OSError("stream stopped")
            parts = []
            while chunks:
                at, data = chunks.popleft()
                part = np.frombuffer(data, np.float32).reshape(-1, channels).mean(axis=1)
                start = at - (total + len(part)) / rate  # 샘플 0번이 들어온 시각
                if clock and start - min(clock) > 0.3:
                    # 중간에 소리가 끊겼으면 앞뒤 박자가 이어지지 않으므로 처음부터 다시 들음
                    meter, total, parts = OnsetMeter(rate), 0, []
                    clock.clear()
                    start = at - len(part) / rate
                clock.append(start)
                total += len(part)
                parts.append(part)
            now = time.perf_counter()
            if parts:
                samples = np.concatenate(parts)
                meter.feed(samples)
                if np.sqrt(np.mean(samples**2)) > SILENCE:
                    heard = now
            if now - heard > 1.0:
                if lock.bpm or meter.env:
                    meter, lock, total = OnsetMeter(rate), TempoLock(), 0
                    clock.clear()
                self.beat, self.state = None, "silent"
                if now - max(opened, heard) > REOPEN_AFTER:
                    return
                continue
            found = estimate_beat(np.array(meter.env))
            if lock.update(found and found[0]):
                # 도착 시각은 늦어지기만 하므로 가장 이른 값이 실제에 가까움
                self.beat = (lock.bpm, min(clock) + meter.last_sample() / rate - found[1])
            elif not lock.bpm:
                self.beat = None
            self.state = "beat" if self.beat else "listening"


class LoopMotion:
    """GIF가 한 바퀴 도는 동안 몇 번 흔들리는지 보고, 몇 박에 한 바퀴를 돌릴지 정함."""

    STEPS = 128

    def __init__(self, frames, delays):
        self.seconds = sum(delays) / 1000
        ends = np.cumsum(delays) / sum(delays)
        picks = np.searchsorted(ends, np.arange(self.STEPS) / self.STEPS, side="right")
        small = {}
        for i in set(picks.tolist()):
            img = frames[i].resize((48, 48))
            rgba = np.asarray(img, np.float32)
            small[i] = (rgba[..., :3] * (rgba[..., 3:] / 255)).ravel()
        x = np.stack([small[i] for i in picks.tolist()])
        x -= x.mean(axis=0)
        power = (np.abs(np.fft.rfft(x, axis=0)) ** 2).sum(axis=1)
        power[0] = 0
        self.cycles, self.beats = 1, None
        if power.sum() > 0:
            # 움직임 대부분이 c의 배수 성분이면 같은 동작을 c번 반복하는 GIF
            for c in range(min(16, len(frames) // 4), 1, -1):
                if power[::c].sum() > 0.8 * power.sum() and power[c] > 0.3 * power.sum():
                    self.cycles = c
                    break
        self.speed = np.abs(np.diff(x, axis=0, append=x[:1])).sum(axis=1)

    def beats_per_loop(self, bpm):
        """원래 속도와 가장 가까워지는 박자 수. 한 동작은 1, 2, 4, 8...박 중 하나로 맞춤."""
        natural = self.seconds * bpm / 60 / self.cycles
        exact = math.log2(natural)
        # 두 값의 경계에서 왔다 갔다 하지 않게, 확실히 벗어났을 때만 바꿈
        if self.beats is None or abs(exact - self.beats) > 0.6:
            self.beats = max(0, round(exact))
        return self.cycles * 2**self.beats

    def offset(self, beats):
        """박자에 맞출 위치(0~1). 움직임이 멈칫하는 자세가 박자에 오게 함."""
        t = (np.arange(self.STEPS) + 0.5) / self.STEPS
        z = np.sum(self.speed * np.exp(-2j * np.pi * beats * t))
        if beats * 2 >= self.STEPS or abs(z) < 0.02 * self.speed.sum():
            return 0.0
        return float(((-np.angle(z) / (2 * np.pi) + 0.5) % 1) / beats)
