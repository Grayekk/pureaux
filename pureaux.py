# -*- coding: utf-8 -*-
"""
PureAux - odsluch dzwieku z konsoli (wejscie mikrofon / line-in / AUX) z filtrami.

Tor dzwieku (wszystko w dziedzinie czasu, bez dodatkowego opoznienia):
  1. Usuwanie pisku  - waskie filtry notch na czestotliwosciach wykrytych w ciszy.
  2. Usun dudnienie  - filtr gornoprzepustowy 40 Hz (opcjonalnie).
  3. Bramka szumow   - przepuszcza dzwiek tylko, gdy jego szczyt jest powyzej progu;
                       w ciszy wycisza szum. Dzwieku gry nie zmienia.
  4. Korektor        - bas / srodek / sopran.
  5. Tryb nocny      - kompresor: ciche glosniej, wybuchy ciszej (opcjonalnie).
  6. Glosnosc + wycisz + limiter.
Na wejsciu mozna wybrac tryb kanalow (stereo, mono, tylko lewy/prawy, zamiana).
"""
import collections
import datetime
import json
import os
import sys
import queue
import threading
import time
import wave

import numpy as np
import sounddevice as sd
from scipy.ndimage import maximum_filter1d, median_filter
from scipy.signal import butter, iirnotch, sosfilt, tf2sos

import tkinter as tk
from tkinter import messagebox, ttk

APP_NAME = "PureAux"
APP_VERSION = "1.4.0"
CONFIG_DIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "PureAux")
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")
REC_DIR = os.path.join(os.path.expanduser("~"), "Documents", "PureAux - nagrania")

BLOCK = 256                     # probek na blok wejscia (~5 ms przy 48 kHz)
LATENCY_MODES = {"Niskie": 1.5, "Normalne": 3.0, "Bezpieczne": 6.0}  # w blokach po 512 probek
METER_MIN = -80.0               # skala wskaznikow i progu bramki (dBFS)
THR_MIN, THR_MAX = -80.0, -10.0
WHINE_SECONDS = 3.0
GATE_FULL = 80.0                # "wyciszenie" >= tej wartosci = calkowite
SCOPE_N = 4096                  # probek do podgladu widma


# --------------------------------------------------------------------------- config
def load_config():
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_config(cfg):
    try:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        tmp = CONFIG_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=1)
        os.replace(tmp, CONFIG_PATH)
    except Exception as e:  # pragma: no cover
        print("Nie udalo sie zapisac konfiguracji:", e)


def hostapi_name(dev):
    return sd.query_hostapis(dev["hostapi"])["name"]


# --------------------------------------------------------------------------- DSP
def detect_whine(raw, sr):
    """Szuka stalych tonow (pisku) wystajacych ponad tlo. Zwraca (czestotliwosci, bylo_glosno)."""
    x = raw.mean(axis=1) if raw.ndim > 1 else raw
    x = x.astype(np.float64)
    peak = float(np.abs(x).max()) if len(x) else 0.0
    loud = peak > 0 and 20 * np.log10(peak) > -35
    n = 16384
    if len(x) < n:
        return [], loud
    win = np.hanning(n)
    frames = np.array([x[i:i + n] * win for i in range(0, len(x) - n + 1, n // 2)])
    P = np.mean(np.abs(np.fft.rfft(frames, axis=1)) ** 2, axis=0)
    avg = 10 * np.log10(P / (win.sum() / 2) ** 2 + 1e-30)     # 0 dB = sinus pelnej skali
    binhz = sr / n
    lo = max(4, int(np.ceil(40 / binhz)))
    hi = min(len(avg) - 8, int(20000 / binhz))
    is_max = avg >= maximum_filter1d(avg, 7)
    prom = avg - median_filter(avg, size=129, mode="nearest")
    cand = []
    for i in range(lo, hi + 1):
        if is_max[i] and prom[i] > 12 and avg[i] > -130:
            a, b, c = avg[i - 1], avg[i], avg[i + 1]
            den = a - 2 * b + c
            p = 0.5 * (a - c) / den if den else 0.0
            cand.append(((i + p) * binhz, prom[i]))
    cand.sort(key=lambda t: -t[1])
    freqs = []
    for f, _ in cand:
        if len(freqs) >= 6:
            break
        if all(abs(f - g) > 20 for g in freqs):
            freqs.append(round(float(f), 1))
    return sorted(freqs), loud


def _biquad(kind, f0, gain_db, sr, q=0.9):
    """Filtr RBJ (Audio EQ Cookbook) jako jeden wiersz SOS."""
    A = 10 ** (gain_db / 40.0)
    w0 = 2 * np.pi * f0 / sr
    cw, sw = np.cos(w0), np.sin(w0)
    if kind == "peak":
        al = sw / (2 * q)
        b = [1 + al * A, -2 * cw, 1 - al * A]
        a = [1 + al / A, -2 * cw, 1 - al / A]
    else:
        al = sw / 2 * np.sqrt(2.0)
        sq = 2 * np.sqrt(A) * al
        if kind == "low":
            b = [A * ((A + 1) - (A - 1) * cw + sq), 2 * A * ((A - 1) - (A + 1) * cw), A * ((A + 1) - (A - 1) * cw - sq)]
            a = [(A + 1) + (A - 1) * cw + sq, -2 * ((A - 1) + (A + 1) * cw), (A + 1) + (A - 1) * cw - sq]
        else:
            b = [A * ((A + 1) + (A - 1) * cw + sq), -2 * A * ((A - 1) + (A + 1) * cw), A * ((A + 1) + (A - 1) * cw - sq)]
            a = [(A + 1) - (A - 1) * cw + sq, 2 * ((A - 1) - (A + 1) * cw), (A + 1) - (A - 1) * cw - sq]
    return np.array([b[0] / a[0], b[1] / a[0], b[2] / a[0], 1.0, a[1] / a[0], a[2] / a[0]])


CH_MODES = ["stereo", "mono", "left", "right", "swap"]


class Chain:
    """Tor filtrow w dziedzinie czasu: notch -> gornoprzepustowy -> bramka -> kompresor."""

    def __init__(self, sr, nch=2):
        self.sr = sr
        self.nch = nch
        self.gate_on = True
        self.gate_thr = -45.0
        self.gate_hold = 150.0
        self.gate_release = 80.0
        self.gate_range = GATE_FULL
        self.notch_on = True
        self.highpass = False
        self.night = False
        self.enabled = True                    # glowny przelacznik "Filtry wlaczone"
        self.ch_mode = "stereo"
        self.gate_auto = False                 # prog sam podaza za poziomem szumu
        self.gate_margin = 8.0
        self._eq = None
        self._hist_db = collections.deque(maxlen=int(4 * sr / BLOCK))
        self._auto_cnt = 0
        self._notch = None                     # [sos, zi] - podmieniane w calosci z watku GUI
        self._hp_sos = butter(2, 40.0, "highpass", fs=sr, output="sos")
        self._hp_zi = np.zeros((self._hp_sos.shape[0], 2, nch))
        self._att = 1 - np.exp(-1 / (0.002 * sr))
        self.g = 0.0
        self.open = False
        self.hold = 0.0
        self.lvl_db = -140.0
        self.peak_ch = np.zeros(nch)
        self.comp_env = -140.0
        self.comp_g = 1.0
        self._meas = None
        self._meas_left = 0
        self._cap = None
        self._cap_left = 0

    # ---- ustawienia z watku GUI
    def set_notches(self, freqs):
        sos = [tf2sos(*iirnotch(f, max(30.0, f / 40.0), fs=self.sr))
               for f in freqs if 20.0 < f < self.sr / 2 - 200]
        if not sos:
            self._notch = None
            return
        sos = np.vstack(sos)
        self._notch = [sos, np.zeros((sos.shape[0], 2, self.nch))]

    def set_eq(self, bass, mid, treble):
        rows = []
        if abs(bass) >= 0.5:
            rows.append(_biquad("low", 120.0, bass, self.sr))
        if abs(mid) >= 0.5:
            rows.append(_biquad("peak", 1000.0, mid, self.sr))
        if abs(treble) >= 0.5:
            rows.append(_biquad("high", 6000.0, treble, self.sr))
        if not rows:
            self._eq = None
            return
        sos = np.vstack(rows)
        self._eq = [sos, np.zeros((sos.shape[0], 2, self.nch))]

    def _follow_noise(self, db, n):
        """Prog nadazajacy za szumem: najnizszy ze szczytow okien 0,5 s z ostatnich 4 s + zapas (>= histereza)."""
        self._hist_db.append(db)
        self._auto_cnt += n
        if self._auto_cnt < 0.25 * self.sr:
            return
        self._auto_cnt = 0
        arr = np.fromiter(self._hist_db, float)
        k = max(1, int(0.5 * self.sr / BLOCK))
        m = len(arr) // k
        if m < 2:
            return
        floor = min(float(arr[i * k:(i + 1) * k].max()) for i in range(m))
        target = max(THR_MIN, min(THR_MAX, floor + self.gate_margin))
        thr = self.gate_thr
        # w dol od razu, w gore powoli (3 dB/s) - glosna gra nie podbije progu skokowo
        self.gate_thr = target if target < thr else thr + min(target - thr, 0.75)

    def start_measure(self, seconds):
        self._meas = []
        self._meas_left = int(seconds * self.sr)

    def measure_result(self):
        """None dopoki trwa pomiar; potem proponowany prog bramki (dB)."""
        if self._meas is None or self._meas_left > 0:
            return None
        arr = np.array(self._meas or [-140.0])
        self._meas = None
        thr = float(np.percentile(arr, 95)) + 6.0
        return float(round(max(THR_MIN, min(THR_MAX, thr))))

    def start_capture(self, seconds):
        self._cap = []
        self._cap_left = int(seconds * self.sr)

    def capture_result(self):
        if self._cap is None or self._cap_left > 0:
            return None
        data = np.concatenate(self._cap) if self._cap else np.zeros((0, self.nch), np.float32)
        self._cap = None
        return data

    @property
    def busy(self):
        return self._cap is not None or self._meas is not None

    @property
    def gate_is_open(self):
        return (not self.gate_on) or (not self.enabled) or self.g > 0.5

    # ---- przetwarzanie (watek audio)
    def process(self, x):
        n = len(x)
        if self._cap is not None and self._cap_left > 0:
            self._cap.append(x.copy())
            self._cap_left -= n
        m = self.ch_mode
        if m == "mono":
            x = np.repeat(x.mean(axis=1, keepdims=True), 2, axis=1)
        elif m == "left":
            x = np.repeat(x[:, :1], 2, axis=1)
        elif m == "right":
            x = np.repeat(x[:, 1:2], 2, axis=1)
        elif m == "swap":
            x = np.ascontiguousarray(x[:, ::-1])
        y = x
        on = self.enabled
        nt = self._notch
        if on and self.notch_on and nt is not None:
            y, nt[1] = sosfilt(nt[0], y, axis=0, zi=nt[1])
        if on and self.highpass:
            y, self._hp_zi = sosfilt(self._hp_sos, y, axis=0, zi=self._hp_zi)
        y = np.asarray(y, dtype=np.float32)

        pk_ch = np.abs(y).max(axis=0)
        self.peak_ch = np.maximum(self.peak_ch, pk_ch)
        pk = float(pk_ch.max())
        db = 20 * np.log10(pk) if pk > 1e-7 else -140.0
        self.lvl_db = db
        if self._meas is not None and self._meas_left > 0:
            self._meas.append(db)
            self._meas_left -= n
        if self.gate_auto:
            self._follow_noise(db, n)

        # bramka: szybkie otwarcie (2 ms), przytrzymanie, plynne zamkniecie, histereza 6 dB
        thr = self.gate_thr
        if db > thr or (self.open and db > thr - 6.0):
            self.open = True
            self.hold = self.gate_hold / 1000.0 * self.sr
        else:
            self.hold -= n
            if self.hold <= 0:
                self.open = False
        if on and self.gate_on:
            floor = 0.0 if self.gate_range >= GATE_FULL - 0.5 else 10 ** (-self.gate_range / 20.0)
            tgt = 1.0 if self.open else floor
            k = self._att if tgt > self.g else 1 - np.exp(-1 / (max(5.0, self.gate_release) / 1000.0 * self.sr))
            ramp = tgt + (self.g - tgt) * np.power(1.0 - k, np.arange(1, n + 1, dtype=np.float32))
            self.g = float(ramp[-1])
            y = y * ramp[:, None].astype(np.float32)
        else:
            self.g = 1.0

        eq = self._eq
        if on and eq is not None:
            y, eq[1] = sosfilt(eq[0], y, axis=0, zi=eq[1])
            y = np.asarray(y, dtype=np.float32)
        # tryb nocny: kompresor (prog -28 dB, 4:1, kolano 12 dB, +8 dB wyrownania)
        if on and self.night:
            p2 = float(np.abs(y).max())
            d = 20 * np.log10(p2) if p2 > 1e-7 else -140.0
            tau = 0.003 if d > self.comp_env else 0.25
            a = np.exp(-n / (tau * self.sr))
            self.comp_env = d + (self.comp_env - d) * a
            over = self.comp_env + 28.0
            if over <= -6.0:
                gr = 0.0
            elif over < 6.0:
                gr = (0.25 - 1) * (over + 6.0) ** 2 / 24.0
            else:
                gr = (0.25 - 1) * over
            tgt = 10 ** ((gr + 8.0) / 20.0)
            y = y * np.linspace(self.comp_g, tgt, n, dtype=np.float32)[:, None]
            self.comp_g = tgt
        else:
            self.comp_g = 1.0
            self.comp_env = -140.0
        return y


# --------------------------------------------------------------------------- bufor
class Ring:
    def __init__(self, cap, nch):
        self.buf = np.zeros((cap, nch), np.float32)
        self.cap = cap
        self.r = 0
        self.count = 0
        self.lock = threading.Lock()

    def write(self, x):
        with self.lock:
            n = len(x)
            if n >= self.cap:
                x = x[-self.cap:]
                n = self.cap
            over = self.count + n - self.cap
            if over > 0:
                self.r = (self.r + over) % self.cap
                self.count -= over
            w = (self.r + self.count) % self.cap
            first = min(n, self.cap - w)
            self.buf[w:w + first] = x[:first]
            if first < n:
                self.buf[:n - first] = x[first:]
            self.count += n

    def skip(self, n):
        with self.lock:
            n = min(n, self.count)
            self.r = (self.r + n) % self.cap
            self.count -= n

    def read(self, n):
        with self.lock:
            n = min(n, self.count)
            first = min(n, self.cap - self.r)
            out = np.empty((n, self.buf.shape[1]), np.float32)
            out[:first] = self.buf[self.r:self.r + first]
            if first < n:
                out[first:] = self.buf[:n - first]
            self.r = (self.r + n) % self.cap
            self.count -= n
            return out


# --------------------------------------------------------------------------- nagrywanie
class Recorder:
    def __init__(self, path, sr, nch=2):
        self.path = path
        self.q = queue.Queue()
        self.wf = wave.open(path, "wb")
        self.wf.setnchannels(nch)
        self.wf.setsampwidth(2)
        self.wf.setframerate(sr)
        self.frames = 0
        self.sr = sr
        self.th = threading.Thread(target=self._run, daemon=True)
        self.th.start()

    def write(self, block):
        self.q.put(block.copy())

    def _run(self):
        while True:
            b = self.q.get()
            if b is None:
                break
            self.wf.writeframes((np.clip(b, -1, 1) * 32767).astype("<i2").tobytes())
            self.frames += len(b)
        self.wf.close()

    def stop(self):
        self.q.put(None)
        self.th.join(timeout=5)


# --------------------------------------------------------------------------- silnik audio
DEFAULT_PARAMS = dict(enabled=True, gate_on=True, gate_thr=-45.0, gate_hold=150.0, gate_release=80.0,
                      gate_range=GATE_FULL, gate_auto=False, gate_margin=8.0, notch_on=True, notches=[],
                      night=False, highpass=False, ch_mode="stereo", eq_bass=0.0, eq_mid=0.0, eq_treble=0.0,
                      volume_pct=100.0)
CHAIN_KEYS = ("enabled", "gate_on", "gate_thr", "gate_hold", "gate_release", "gate_range", "gate_auto",
              "gate_margin", "notch_on", "night", "highpass", "ch_mode")
EQ_KEYS = ("eq_bass", "eq_mid", "eq_treble")


class Engine:
    def __init__(self):
        self.params = {k: (list(v) if isinstance(v, list) else v) for k, v in DEFAULT_PARAMS.items()}
        self.latency_blocks = LATENCY_MODES["Normalne"]
        self.muted = False
        self.chain = None
        self.sin = None
        self.sout = None
        self.ring = None
        self.sr = 0
        self.outch = 2
        self.recorder = None
        self.hist = collections.deque(maxlen=1400)     # (szczyt wejscia, szczyt wyjscia) na blok
        self.scope_in = np.zeros(SCOPE_N, np.float32)  # ostatnie probki do podgladu widma
        self.scope_out = np.zeros(SCOPE_N, np.float32)
        self.scope_pos = 0
        self.reset_stats()

    def reset_stats(self):
        self.peak_in = 0.0
        self.peak_out = 0.0
        self.gain = 0.0
        self.lim = 1.0
        self.primed = False
        self.underruns = 0
        self.error = None

    @property
    def running(self):
        return self.sin is not None

    def set_param(self, k, v):
        self.params[k] = v
        ch = self.chain
        if ch is not None:
            if k in CHAIN_KEYS:
                setattr(ch, k, v)
            elif k == "notches":
                ch.set_notches(v)
            elif k in EQ_KEYS:
                ch.set_eq(*(self.params[q] for q in EQ_KEYS))

    def start(self, in_idx, out_idx):
        self.stop()
        self.reset_stats()
        self.hist.clear()
        self.scope_in[:] = 0
        self.scope_out[:] = 0
        din = sd.query_devices(in_idx)
        wasapi_in = "WASAPI" in hostapi_name(din)
        sr = 48000 if wasapi_in else int(din["default_samplerate"])
        inch = max(1, min(2, int(din["max_input_channels"])))
        ch = Chain(sr)
        for k in CHAIN_KEYS:
            setattr(ch, k, self.params[k])
        ch.set_notches(self.params["notches"])
        ch.set_eq(*(self.params[q] for q in EQ_KEYS))
        self.chain = ch
        self.sr = sr
        self.ring = Ring(sr * 2, 2)
        self.target = int(self.latency_blocks * 512)
        self.max_fill = self.target + 4 * 512

        sin = sd.InputStream(
            device=in_idx, samplerate=sr, channels=inch, dtype="float32", blocksize=BLOCK,
            latency="low", callback=self._in_cb,
            extra_settings=sd.WasapiSettings(auto_convert=True) if wasapi_in else None)
        sout = None
        try:
            if out_idx is not None:
                dout = sd.query_devices(out_idx)
                wasapi_out = "WASAPI" in hostapi_name(dout)
                self.outch = max(1, min(2, int(dout["max_output_channels"])))
                sout = sd.OutputStream(
                    device=out_idx, samplerate=sr, channels=self.outch, dtype="float32",
                    blocksize=0, latency="low", callback=self._out_cb,
                    extra_settings=sd.WasapiSettings(auto_convert=True) if wasapi_out else None)
        except Exception:
            sin.close()
            raise
        self.sin, self.sout = sin, sout
        sin.start()
        if sout is not None:
            sout.start()

    def stop(self):
        self.stop_recording()
        for s in (self.sin, self.sout):
            if s is not None:
                try:
                    s.stop()
                    s.close()
                except Exception:
                    pass
        self.sin = self.sout = None

    def healthy(self):
        try:
            ok = self.sin is not None and self.sin.active
            if self.sout is not None:
                ok = ok and self.sout.active
            return ok
        except Exception:
            return False

    def latency_ms(self):
        if not self.sr:
            return 0
        ms = (self.target if self.sout is not None else 0) / self.sr * 1000
        try:
            ms += self.sin.latency * 1000
            if self.sout is not None:
                ms += self.sout.latency * 1000
        except Exception:
            pass
        return ms

    # ---- nagrywanie
    def start_recording(self):
        os.makedirs(REC_DIR, exist_ok=True)
        name = datetime.datetime.now().strftime("nagranie_%Y-%m-%d_%H-%M-%S.wav")
        self.recorder = Recorder(os.path.join(REC_DIR, name), self.sr)
        return self.recorder.path

    def stop_recording(self):
        rec, self.recorder = self.recorder, None
        if rec is not None:
            rec.stop()
            return rec
        return None

    # ---- callbacki
    def _in_cb(self, indata, frames, t, status):
        try:
            x = indata
            if x.shape[1] == 1:
                x = np.repeat(x, 2, axis=1)
            elif x.shape[1] > 2:
                x = x[:, :2]
            x = np.ascontiguousarray(x, dtype=np.float32)
            if not len(x):
                return
            y = self.chain.process(x)
            rec = self.recorder
            if rec is not None:
                rec.write(y)
            tgt = 0.0 if self.muted else self.params["volume_pct"] / 100.0
            y = y * np.linspace(self.gain, tgt, len(y), dtype=np.float32)[:, None]
            self.gain = tgt
            # limiter (zeby nie przesterowac przy podglosnieniu)
            peak = float(np.abs(y).max())
            lt = 1.0 if peak <= 0.97 else 0.97 / peak
            new = lt if lt < self.lim else self.lim + (lt - self.lim) * 0.05
            y *= np.linspace(self.lim, new, len(y), dtype=np.float32)[:, None]
            self.lim = new
            np.clip(y, -1.0, 1.0, out=y)
            if self.sout is not None:
                self.ring.write(y)
            # podglad: przed i po filtrach
            pi, po = float(np.abs(x).max()), float(np.abs(y).max())
            self.peak_in = max(self.peak_in, pi)
            self.peak_out = max(self.peak_out, po)
            self.hist.append((pi, po))
            n = min(len(y), SCOPE_N)
            pos = self.scope_pos
            idx = (pos + np.arange(n)) % SCOPE_N
            self.scope_in[idx] = x[-n:].mean(axis=1)
            self.scope_out[idx] = y[-n:].mean(axis=1)
            self.scope_pos = (pos + n) % SCOPE_N
        except Exception as e:
            self.error = repr(e)

    def _out_cb(self, outdata, frames, t, status):
        try:
            ring = self.ring
            if not self.primed:
                if ring.count >= self.target:
                    self.primed = True
                else:
                    outdata.fill(0)
                    return
            if ring.count > self.max_fill:  # dryf zegarow - zrzuc nadmiar
                ring.skip(ring.count - self.target)
            data = ring.read(frames)
            got = len(data)
            outdata.fill(0)
            if self.outch == 1:
                outdata[:got, 0] = data.mean(axis=1)
            else:
                outdata[:got, :2] = data
            if got < frames:
                self.primed = False
                self.underruns += 1
        except Exception as e:
            outdata.fill(0)
            self.error = repr(e)


# --------------------------------------------------------------------------- jezyk
EN = {
    'czysty dźwięk z AUX': 'clean sound from AUX',
    'Czysty dźwięk z AUX – filtr szumów i pisków': 'Clean sound from AUX – hiss & whine filter',
    'Filtry włączone': 'Filters on',
    'Urządzenia': 'Devices',
    'Wybór jest zapamiętywany – przy każdym uruchomieniu to samo urządzenie.': 'Your choice is remembered – the same device every time you start.',
    'Odsłuch (gdzie ma grać)': 'Monitoring (where to play)',
    'Odśwież listę': 'Refresh list',
    'Odsłuch i nagrywanie': 'Monitoring & recording',
    'Głośność działa za filtrem – nie zmienia jego pracy.': "Volume is applied after the filter – it doesn't change how it works.",
    'Głośność odsłuchu': 'Monitoring volume',
    '100% = oryginalna głośność, 200% = dwa razy głośniej.': '100% = original volume, 200% = twice as loud.',
    'Wyciszaj skrótem Ctrl+Shift+M (działa też w grze)': 'Mute with Ctrl+Shift+M (works in games too)',
    'Brzmienie i kanały': 'Tone & channels',
    'Korektor działa za bramką – nie zmienia jej pracy.': "The equalizer works after the gate – it doesn't change how the gate works.",
    'Bas': 'Bass',
    'Środek': 'Mid',
    'Sopran': 'Treble',
    'Wyzeruj korektor': 'Reset equalizer',
    'Kanały': 'Channels',
    'Mono pomaga, gdy dźwięk z konsoli słychać tylko w jednym uchu.': 'Mono helps when you hear the console in one ear only.',
    'Tryb nocny (ciche głośniej, wybuchy ciszej)': 'Night mode (quiet louder, explosions softer)',
    'Usuń dudnienie (poniżej 40 Hz)': 'Remove rumble (below 40 Hz)',
    'Wycina dźwięk tylko w ciszy – nie rusza dźwięku gry. Bez nauki.': 'Cuts sound only in silence – game sound stays untouched. No learning.',
    'Bramka włączona': 'Gate on',
    'Pasek = poziom wejścia, linia = próg. Kliknij albo przeciągnij, żeby ustawić próg.': 'Bar = input level, line = threshold. Click or drag to set the threshold.',
    'Ustaw próg automatycznie': 'Set threshold automatically',
    '(2 s ciszy w konsoli)': '(2 s of silence on the console)',
    'Próg sam podąża za szumem (np. po zmianie głośności konsoli)': 'Threshold follows the noise (e.g. after changing console volume)',
    'Poniżej progu = cisza i dźwięk jest wycinany. Ustaw tuż nad szumem.': 'Below the threshold = silence, the sound is cut. Set it just above the noise.',
    'Zapas nad szumem': 'Margin above noise',
    'Dłużej = łagodniejsze wyciszanie końcówek dźwięku.': 'Longer = softer fade-out of sound tails.',
    'Wycisz grę i kliknij „Wykryj pisk” – program sam znajdzie piski i je wytnie.': 'Silence the game and click “Detect whine” – it finds and removes the whine.',
    'Wycinaj piski': 'Remove whine',
    'Podgląd': 'Preview',
    'Skrót Ctrl+Shift+M jest zajęty przez inny program.': 'Ctrl+Shift+M is already used by another program.',
    'Najpierw kliknij Start.': 'Click Start first.',
    'Mierzę szum… zostaw konsolę w ciszy': 'Measuring noise… keep the console silent',
    'Nie udało się uruchomić audio:\n\n{}\n\nSpróbuj zaznaczyć „Pokaż wszystkie sterowniki” i wybrać to samo urządzenie z innym sterownikiem.': "Couldn't start audio:\n\n{}\n\nTry turning on “Show all drivers” and pick the same device with a different driver.",
    '■  Zatrzymaj nagrywanie': '■  Stop recording',
    '●  Nagrywaj do WAV': '●  Record to WAV',
    'Wyciszone': 'Muted',
    'Wycisz': 'Mute',
    '●  Zatrzymane': '●  Stopped',
    '●  Wyciszone': '●  Muted',
    '●  Działa': '●  Running',
    'Nagrywanie: {}': 'Recording: {}',
    'Próg ustawiony: {} dB': 'Threshold set: {} dB',
    'Urządzenie się rozłączyło – próbuję wznowić…': 'Device disconnected – trying to reconnect…',
    'WEJ': 'IN',
    'WYJ': 'OUT',
    'bramka czeka na Start': 'gate waits for Start',
    'bramka wyłączona': 'gate off',
    '●  otwarta – gra': '●  open – playing',
    '●  zamknięta – cisza': '●  closed – silence',
    'Systemowy przełącza się razem z Windowsem.': 'System follows your Windows setting.',
    'Stereo': 'Stereo',
    'Mono (oba uszy)': 'Mono (both ears)',
    'Tylko lewy kanał': 'Left channel only',
    'Tylko prawy kanał': 'Right channel only',
    'Zamień lewy ↔ prawy': 'Swap left ↔ right',
    "Czysty dźwięk z AUX": "Clean sound from AUX",
    "Ustawienia": "Settings",
    "Na żywo": "Live",
    "Wyciszony": "Muted",
    "Zatrzymane": "Stopped",
    "Błąd": "Error",
    "Poziom dźwięku": "Sound level",
    "Przeciągnij linię, aby ustawić próg": "Drag the line to set the threshold",
    "Bramka: otwarta – gra": "Gate: open – playing",
    "Bramka: zamknięta – cisza": "Gate: closed – silence",
    "Bramka wyłączona": "Gate off",
    "Odsłuch zatrzymany": "Monitoring stopped",
    "Wejście (konsola / AUX)": "Input (console / AUX)",
    "Odsłuch na": "Play on",
    "Głośność": "Volume",
    "Wycisz (M)": "Mute (M)",
    "Włącz dźwięk (M)": "Unmute (M)",
    "Bramka szumów": "Noise gate",
    "Wycisza szum, gdy w grze jest cicho": "Silences hiss when the game is quiet",
    "Próg": "Threshold",
    "Ustaw automatycznie": "Set automatically",
    "Mierzę… zachowaj ciszę w grze": "Measuring… keep the game silent",
    "Próg ustawiony na {} dB": "Threshold set to {} dB",
    "Za wysoki próg ucina ciche dźwięki gry – wtedy przesuń w lewo.":
        "Too high a threshold cuts quiet game sounds – then move it left.",
    "Więcej ustawień": "More settings",
    "Mniej ustawień": "Fewer settings",
    "Przytrzymanie": "Hold",
    "Zamykanie": "Release",
    "Wyciszenie": "Reduction",
    "całkowite": "full",
    "Usuwanie pisku": "Whine removal",
    "Wycina stałe tony z nagrywarki": "Removes steady tones from the capture device",
    "Wykryj pisk": "Detect whine",
    "Wyczyść": "Clear",
    "Mierzę…": "Measuring…",
    "Brak wyciętych częstotliwości": "No frequencies removed",
    "Wycisz grę (np. pauza w menu bez muzyki) i kliknij „Wykryj pisk”.":
        "Silence the game (e.g. pause in a menu without music) and click “Detect whine”.",
    "Zachowaj ciszę w grze przez 3 sekundy…": "Keep the game silent for 3 seconds…",
    "Było za głośno. Wycisz grę i spróbuj ponownie.": "It was too loud. Silence the game and try again.",
    "Nie wykryto pisku, nie trzeba nic wycinać.": "No whine found, nothing to remove.",
    "Wycięto częstotliwości: {}.": "Frequencies removed: {}.",
    " Było dość głośno – jeśli pisk został, zmierz jeszcze raz w ciszy.":
        " It was fairly loud – if the whine is still there, measure again in silence.",
    "Wyczyszczono. Kliknij „Wykryj pisk”, żeby zmierzyć ponownie.":
        "Cleared. Click “Detect whine” to measure again.",
    "Najpierw musi działać dźwięk z konsoli (Start).": "Sound from the console must be running first (Start).",
    "Tryb nocny": "Night mode",
    "Ciche głośniej, wybuchy ciszej": "Quiet sounds louder, explosions softer",
    "Usuń dudnienie": "Remove rumble",
    "Wycina buczenie poniżej 40 Hz": "Cuts hum below 40 Hz",
    "Start": "Start",
    "Stop": "Stop",
    "Nagrywaj": "Record",
    "Zatrzymaj nagrywanie": "Stop recording",
    "Folder nagrań": "Recordings folder",
    "M – wycisz / włącz dźwięk": "M – mute / unmute",
    "opóźnienie": "latency",
    "przerwy": "dropouts",
    "błąd": "error",
    "Zapisano: {}": "Saved: {}",
    "(bez odsłuchu – tylko przechwytywanie)": "(no monitoring – capture only)",
    "Nie znaleziono zapamiętanego wejścia: {}": "Saved input not found: {}",
    "Wybierz urządzenie wejściowe (konsolę).": "Choose an input device (your console).",
    "Błąd uruchomienia: {}": "Start error: {}",
    "Nie udało się uruchomić audio:\n\n{}\n\nW Ustawieniach zaznacz „Pokaż wszystkie sterowniki” i wybierz to samo urządzenie z innym sterownikiem.":
        "Couldn't start audio:\n\n{}\n\nIn Settings turn on “Show all drivers” and pick the same device with a different driver.",
    "Urządzenie się rozłączyło – wznawiam…": "Device disconnected – reconnecting…",
    "Brak wejścia": "No input",
    "W czasie": "Over time",
    "Częstotliwości": "Frequencies",
    "po filtrach": "after filters",
    "przed": "before",
    "próg {} dB": "threshold {} dB",
    "ostatnie 6 s": "last 6 s",
    "Kliknij Start, żeby zobaczyć podgląd dźwięku": "Click Start to see the sound preview",
    # okno ustawien
    "Wygląd": "Appearance",
    "Tryb": "Mode",
    "Ciemny": "Dark", "Jasny": "Light", "Systemowy": "System",
    "Kolor akcentu": "Accent color",
    "Tęcza": "Rainbow",
    "Podstawowe": "Basic",
    "Własny kolor…": "Custom color…",
    "Gotowe": "Done",
    "Wybierz kolor akcentu": "Choose accent color",
    "Własny ({})": "Custom ({})",
    "Wybrany: {}": "Selected: {}",
    "Język": "Language",
    "Jak w systemie": "System",
    "Dźwięk": "Audio",
    "Opóźnienie bufora": "Buffer latency",
    "Pokaż wszystkie sterowniki": "Show all drivers",
    "Startuj od razu po uruchomieniu programu": "Start audio as soon as the app opens",
    "Niskie": "Low", "Normalne": "Normal", "Bezpieczne": "Safe",
    "Czerwony": "Red", "Pomarańczowy": "Orange", "Żółty": "Yellow", "Zielony": "Green",
    "Turkusowy": "Teal", "Błękitny": "Sky", "Niebieski": "Blue", "Indygo": "Indigo",
    "Fioletowy": "Purple", "Różowy": "Pink", "Domyślny": "Default", "Grafit": "Graphite",
    "Czarno-biały": "Black & white",
}
LANG = "pl"


def system_lang():
    try:
        import ctypes
        k = ctypes.windll.kernel32
        # polski interfejs Windows ALBO polskie ustawienia regionalne -> polski
        langs = (k.GetUserDefaultUILanguage(), k.GetUserDefaultLangID(), k.GetSystemDefaultLangID())
        return "pl" if any((x & 0x3FF) == 0x15 for x in langs) else "en"
    except Exception:
        return "pl"


def set_lang(mode):
    global LANG
    LANG = system_lang() if mode == "auto" else mode


def tr(text):
    return EN.get(text, text) if LANG == "en" else text


def fmt_hz(f):
    if f >= 1000:
        s = f"{f / 1000:.2f}".rstrip("0").rstrip(".")
        return (s.replace(".", ",") if LANG == "pl" else s) + " kHz"
    return f"{f:.0f} Hz"


# --------------------------------------------------------------------------- motyw
ACCENTS_RAINBOW = [
    ("Czerwony", "#ef4444"), ("Pomarańczowy", "#f97316"), ("Żółty", "#eab308"),
    ("Zielony", "#22c55e"), ("Turkusowy", "#14b8a6"), ("Błękitny", "#0ea5e9"),
    ("Niebieski", "#3b82f6"), ("Indygo", "#6366f1"), ("Fioletowy", "#a855f7"),
    ("Różowy", "#ec4899"),
]
ACCENTS_BASIC = [("Domyślny", "#5b6cff"), ("Grafit", "#64748b"), ("Czarno-biały", "mono")]
THEME_MODES = [("dark", "Ciemny"), ("light", "Jasny"), ("system", "Systemowy")]

NEUTRALS = {
    "dark": dict(bg="#0f1115", surface="#171a21", surface2="#222631", hover="#2b303c",
                 border="#2c313d", text="#e8eaef", muted="#a0a7b4", track="#262b36", spec_bg="#0b0d11", grid_text="#646b78",
                 success="#34d399", warning="#fbbf24", danger="#f87171"),
    "light": dict(bg="#f2f3f7", surface="#ffffff", surface2="#eceef3", hover="#e1e4eb",
                  border="#d8dbe3", text="#151922", muted="#5a6170", track="#e4e7ee", spec_bg="#f8f9fb", grid_text="#8b919c",
                  success="#047857", warning="#b45309", danger="#dc2626"),
}


def _hex2rgb(h):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def _rgb2hex(c):
    return "#%02x%02x%02x" % tuple(max(0, min(255, int(round(v)))) for v in c)


def _mix(a, b, t):
    ca, cb = _hex2rgb(a), _hex2rgb(b)
    return _rgb2hex([ca[i] + (cb[i] - ca[i]) * t for i in range(3)])


def _lum(h):
    def ch(v):
        v /= 255.0
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    r, g, b = (ch(v) for v in _hex2rgb(h))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a, b):
    la, lb = _lum(a), _lum(b)
    return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)


def readable_on(bg):
    return "#ffffff" if contrast("#ffffff", bg) >= contrast("#111318", bg) else "#111318"


def ensure_contrast(color, bg, target=4.5):
    """Rozjasnia/przyciemnia kolor az osiagnie wymagany kontrast z tlem (WCAG)."""
    toward = "#ffffff" if _lum(bg) < 0.4 else "#000000"
    c = color
    for i in range(1, 21):
        if contrast(c, bg) >= target:
            break
        c = _mix(color, toward, i * 0.05)
    return c


def system_is_light():
    try:
        import winreg
        k = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                           r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize")
        return bool(winreg.QueryValueEx(k, "AppsUseLightTheme")[0])
    except Exception:
        return False


def build_theme(mode, accent):
    m = mode if mode in ("dark", "light") else ("light" if system_is_light() else "dark")
    T = dict(NEUTRALS[m])
    T["mode"] = m
    acc = ("#e5e7eb" if m == "dark" else "#1f2937") if accent == "mono" else accent
    T["accent"] = acc
    T["accent_fg"] = readable_on(acc)
    T["accent_hover"] = _mix(acc, "#ffffff" if m == "dark" else "#000000", 0.15)
    T["accent_text"] = ensure_contrast(acc, T["surface"])
    T["accent_soft"] = _mix(T["surface"], acc, 0.16 if m == "dark" else 0.12)
    T["chip_text"] = ensure_contrast(acc, T["accent_soft"])
    T["danger_fg"] = readable_on(T["danger"])
    T["meter_off"] = _mix(T["muted"], T["surface2"], 0.35)
    T["accent_line"] = ensure_contrast(acc, T["spec_bg"], 3.0)
    T["viz_fill"] = _mix(T["spec_bg"], acc, 0.28)
    T["viz_in"] = _mix(T["spec_bg"], T["muted"], 0.8)
    T["grid"] = _mix(T["spec_bg"], T["muted"], 0.16)
    return T


def style_titlebar(win, T):
    """Pasek tytulu Windows w kolorach motywu (Windows 10/11)."""
    try:
        import ctypes
        win.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(win.winfo_id())
        dwm = ctypes.windll.dwmapi
        val = ctypes.c_int(1 if T["mode"] == "dark" else 0)
        dwm.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(val), 4)
        for attr, key in ((35, "bg"), (36, "text")):
            r, g, b = _hex2rgb(T[key])
            col = ctypes.c_int(r | (g << 8) | (b << 16))
            dwm.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(col), 4)
    except Exception:
        pass


ICONS = ("logo", "vol", "mute", "mute_on", "gate", "whine", "moon", "rumble", "input", "output")


class ThemeImages:
    """Rysowane (antyaliasowane) przelaczniki, suwaki i ikony liniowe, przemalowywane przy zmianie motywu."""

    def __init__(self, scale):
        from PIL import Image, ImageDraw, ImageTk
        self.Image, self.ImageDraw, self.ImageTk = Image, ImageDraw, ImageTk
        s = scale
        self.sw_size = (int(round(52 * s)), int(round(24 * s)))   # przelacznik + odstep od tekstu
        self.sw_track = (int(round(42 * s)), int(round(24 * s)))
        self.tr_size = (int(round(40 * s)), int(round(22 * s)))
        self.sl_size = (int(round(20 * s)), int(round(22 * s)))
        self.ic = int(round(20 * s))
        self.s = s
        blank = lambda size: ImageTk.PhotoImage(Image.new("RGBA", size, (0, 0, 0, 0)))
        self.img = {k: blank(self.sw_size) for k in ("off", "off_h", "on", "on_h", "off_d", "on_d")}
        self.img.update({"trough": blank(self.tr_size)})
        self.img.update({k: blank(self.sl_size) for k in ("knob", "knob_h", "knob_d")})
        self.img.update({k: blank((self.ic, self.ic)) for k in ICONS})
        self.img["logo_big"] = blank((int(round(26 * s)), int(round(26 * s))))

    def _canvas(self, size, ss=4):
        im = self.Image.new("RGBA", (size[0] * ss, size[1] * ss), (0, 0, 0, 0))
        return im, self.ImageDraw.Draw(im), ss

    def _done(self, im, size):
        return im.resize(size, self.Image.LANCZOS)

    def _switch(self, track, knob, on, border=None):
        im, d, ss = self._canvas(self.sw_size)
        tw, th = self.sw_track[0] * ss, self.sw_track[1] * ss
        d.rounded_rectangle((0, 0, tw - 1, th - 1), radius=th // 2, fill=track,
                            outline=border, width=max(1, int(self.s * ss)) if border else 0)
        r = th // 2 - int(4 * self.s * ss)
        cx = tw - th // 2 if on else th // 2
        d.ellipse((cx - r, th // 2 - r, cx + r, th // 2 + r), fill=knob)
        return self._done(im, self.sw_size)

    def _icon(self, name, color, bg, size=None):
        S = size or self.ic
        im, d, ss = self._canvas((S, S))
        k = S * ss / 24.0
        w = max(1, int(round(2.0 * k)))
        P = lambda pts: [(x * k, y * k) for x, y in pts]
        if name in ("vol", "mute", "mute_on"):
            d.polygon(P([(3, 9), (7, 9), (12, 4.5), (12, 19.5), (7, 15), (3, 15)]), fill=color)
            if name == "vol":
                for r in (4.5, 8.5):
                    d.arc(((12 - r) * k, (12 - r) * k, (12 + r) * k, (12 + r) * k), -48, 48, fill=color, width=w)
            else:
                d.line(P([(16, 9), (22, 15)]), fill=color, width=w)
                d.line(P([(22, 9), (16, 15)]), fill=color, width=w)
        elif name == "gate":
            d.line(P([(2, 12), (5, 12), (7.5, 5), (11, 19), (14, 8), (16, 12), (22, 12)]), fill=color,
                   width=w, joint="curve")
        elif name == "whine":
            d.line(P([(2, 12), (4.5, 6), (7, 18), (9.5, 6), (12, 18), (14.5, 6), (17, 18), (19.5, 6), (22, 12)]),
                   fill=color, width=w, joint="curve")
        elif name == "moon":
            d.ellipse(P([(3, 3), (21, 21)]), fill=color)
            d.ellipse(P([(8.5, 0.5), (25, 17)]), fill=bg)
        elif name == "rumble":
            xs = np.linspace(2, 22, 40)
            d.line(P(list(zip(xs, 12 + 6 * np.sin((xs - 2) / 20 * 2 * np.pi)))), fill=color, width=w, joint="curve")
        elif name == "input":    # mikrofon
            d.rounded_rectangle(P([(9, 2.5), (15, 14.5)]), radius=3 * k, outline=color, width=w)
            d.arc(P([(5, 5), (19, 18)]), 10, 170, fill=color, width=w)
            d.line(P([(12, 18), (12, 21.5)]), fill=color, width=w)
        elif name == "output":   # sluchawki
            d.arc(P([(3, 3), (21, 21)]), 180, 360, fill=color, width=w)
            d.line(P([(3, 12), (3, 18)]), fill=color, width=w)
            d.line(P([(21, 12), (21, 18)]), fill=color, width=w)
            d.rounded_rectangle(P([(2.5, 13), (8, 21)]), radius=2 * k, fill=color)
            d.rounded_rectangle(P([(16, 13), (21.5, 21)]), radius=2 * k, fill=color)
        elif name == "logo":     # paski fali
            for x, h in ((5, 6), (9.5, 12), (14, 16), (18.5, 9)):
                d.rounded_rectangle(P([(x - 1.5, 12 - h / 2), (x + 1.5, 12 + h / 2)]), radius=1.5 * k, fill=color)
        return self._done(im, (S, S))

    def paint(self, T):
        knob = "#ffffff" if contrast("#ffffff", T["accent"]) >= 1.6 else "#111318"
        self.img["off"].paste(self._switch(T["surface2"], T["muted"], False, T["border"]))
        self.img["off_h"].paste(self._switch(T["hover"], T["text"], False, T["muted"]))
        self.img["on"].paste(self._switch(T["accent"], knob, True))
        self.img["on_h"].paste(self._switch(T["accent_hover"], knob, True))
        self.img["off_d"].paste(self._switch(T["surface2"], T["border"], False, T["border"]))
        self.img["on_d"].paste(self._switch(_mix(T["accent"], T["surface"], 0.55), T["surface"], True))
        im, d, ss = self._canvas(self.tr_size)
        h = int(6 * self.s * ss)
        cy = self.tr_size[1] * ss // 2
        d.rounded_rectangle((0, cy - h // 2, self.tr_size[0] * ss - 1, cy + h // 2), radius=h // 2, fill=T["track"])
        self.img["trough"].paste(self._done(im, self.tr_size))
        for key, col in (("knob", T["accent"]), ("knob_h", T["accent_hover"]), ("knob_d", T["border"])):
            im, d, ss = self._canvas(self.sl_size)
            w, hh = self.sl_size[0] * ss, self.sl_size[1] * ss
            r = w // 2 - 1
            ring = int(3 * self.s * ss)
            d.ellipse((w // 2 - r, hh // 2 - r, w // 2 + r, hh // 2 + r), fill=T["surface"])
            d.ellipse((w // 2 - r + ring, hh // 2 - r + ring, w // 2 + r - ring, hh // 2 + r - ring), fill=col)
            self.img[key].paste(self._done(im, self.sl_size))
        for name in ICONS:
            if name == "mute_on":
                col, bg = T["danger_fg"], T["danger"]
            elif name in ("vol", "mute", "input", "output"):
                col, bg = T["muted"] if name in ("input", "output") else T["text"], T["surface"]
            else:
                col, bg = T["accent_text"], T["accent_soft"]
            self.img[name].paste(self._icon(name, col, bg))
        S = self.img["logo_big"].width()
        self.img["logo_big"].paste(self._icon("logo", T["accent_text"], T["accent_soft"], S))

    def install(self, style):
        i = self.img
        style.element_create("Checkbutton.indicator", "image", i["off"],
                             ("selected", "disabled", i["on_d"]), ("disabled", i["off_d"]),
                             ("selected", "active", i["on_h"]), ("selected", i["on"]),
                             ("active", i["off_h"]), sticky="w")
        style.element_create("Horizontal.Scale.trough", "image", i["trough"],
                             border=(int(10 * self.s), 0), sticky="ew")
        style.element_create("Horizontal.Scale.slider", "image", i["knob"], ("disabled", i["knob_d"]),
                             ("active", i["knob_h"]), ("pressed", i["knob_h"]), sticky="")


# --------------------------------------------------------------------------- GUI
ICON_DIR = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
F_BODY = ("Segoe UI", 10)
F_SMALL = ("Segoe UI", 9)
F_TINY = ("Segoe UI", 8)
F_TITLE = ("Segoe UI Semibold", 15)
F_H = ("Segoe UI Semibold", 11)
F_BTN = ("Segoe UI Semibold", 10)
F_VALUE = ("Segoe UI Semibold", 10)
F_PILL = ("Segoe UI Semibold", 9)


class ScrollArea(ttk.Frame):
    """Przewijany kontener - pasek przewijania pojawia sie tylko, gdy tresc sie nie miesci."""

    def __init__(self, parent):
        super().__init__(parent)
        self.canvas = tk.Canvas(self, highlightthickness=0, bd=0)
        self.vsb = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.inner = ttk.Frame(self.canvas)
        self.win = self.canvas.create_window(0, 0, window=self.inner, anchor="nw")
        self.canvas.configure(yscrollcommand=self.vsb.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.inner.bind("<Configure>", lambda e: (self.canvas.configure(scrollregion=(0, 0, e.width, e.height)),
                                                  self._bar()))
        self.canvas.bind("<Configure>", lambda e: (self.canvas.itemconfigure(self.win, width=e.width), self._bar()))

    def _overflow(self):
        return self.inner.winfo_reqheight() > self.canvas.winfo_height() + 1

    def _bar(self):
        if self._overflow():
            if not self.vsb.winfo_ismapped():
                self.vsb.pack(side="right", fill="y", before=self.canvas)
        elif self.vsb.winfo_ismapped():
            self.vsb.pack_forget()
            self.canvas.yview_moveto(0)

    def wheel(self, e):
        if self._overflow():
            self.canvas.yview_scroll(int(-e.delta / 120), "units")
        return "break"


class GlobalHotkey:
    """Globalny skrot (dziala tez, gdy okno nie jest aktywne - np. w grze). Liczy nacisniecia."""

    def __init__(self, mods=0x0002 | 0x0004, vk=0x4D):   # Ctrl + Shift + M
        self.mods, self.vk = mods | 0x4000, vk             # MOD_NOREPEAT
        self.pressed = 0
        self.ok = None
        self._tid = None
        self._th = None

    def start(self):
        if self._th is not None:
            return

        def run():
            import ctypes
            import ctypes.wintypes as wt
            u = ctypes.windll.user32
            self._tid = ctypes.windll.kernel32.GetCurrentThreadId()
            self.ok = bool(u.RegisterHotKey(None, 1, self.mods, self.vk))
            if not self.ok:
                return
            msg = wt.MSG()
            while u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == 0x0312:      # WM_HOTKEY
                    self.pressed += 1
            u.UnregisterHotKey(None, 1)
        self._th = threading.Thread(target=run, daemon=True)
        self._th.start()

    def stop(self):
        if self._th is None:
            return
        try:
            import ctypes
            if self._tid:
                ctypes.windll.user32.PostThreadMessageW(self._tid, 0x0012, 0, 0)   # WM_QUIT
        except Exception:
            pass
        self._th = None
        self._tid = None
        self.ok = None


CH_LABELS = ["Stereo", "Mono (oba uszy)", "Tylko lewy kanał", "Tylko prawy kanał", "Zamień lewy ↔ prawy"]


class App:
    def __init__(self, root):
        self.root = root
        self.cfg = load_config()
        self.cfg.pop("noise_profile", None)     # profil starego filtra nie jest juz uzywany
        self.engine = Engine()
        self.in_list = []   # [(idx, label)]
        self.out_list = []
        self._save_job = None
        self._last_health = time.time()
        self._last_sys_check = time.time()
        self._want_running = False
        self._meter = [-90.0, -90.0]
        self._glvl = -90.0
        self._gate_measuring = False
        self._whine_measuring = False
        self._roles = {}          # widget -> rola koloru (success/warning/...)
        self._settings = None
        self.hotkey = GlobalHotkey()
        self._hk_seen = 0
        self.lang_mode = self.cfg.get("lang", "auto")
        set_lang(self.lang_mode)
        self.theme_mode = self.cfg.get("theme_mode", "dark")
        self.accent = self.cfg.get("accent", ACCENTS_BASIC[0][1])
        self.T = build_theme(self.theme_mode, self.accent)

        root.title(f"{APP_NAME} - " + tr("czysty dźwięk z AUX"))
        self.style = ttk.Style()
        self.scale = root.winfo_fpixels("1i") / 96.0
        self.timg = None
        try:
            self.style.theme_create("pureaux", parent="clam")
            self.style.theme_use("pureaux")
            self.timg = ThemeImages(self.scale)
            self.timg.paint(self.T)
            self.timg.install(self.style)
        except Exception:
            self.style.theme_use("clam")
        try:
            self.icon_full = tk.PhotoImage(file=os.path.join(ICON_DIR, "ikona.png"))
            self.icon_small = self.icon_full.subsample(24)
            root.iconphoto(True, self.icon_full)
        except Exception:
            self.icon_full = self.icon_small = None
        root.bind_class("TCombobox", "<MouseWheel>", lambda e: self.area.wheel(e))
        root.bind_all("<MouseWheel>", lambda e: self.area.wheel(e))
        root.bind("<KeyPress-m>", self._key_mute)
        root.bind("<KeyPress-M>", self._key_mute)
        self._build()
        self._load_params_from_cfg()
        self.refresh_devices(select_saved=True)
        self.apply_theme()
        self._set_status()
        self._fit_window()
        self._hotkey_toggled(save=False)
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        root.after(40, self.tick)
        if self.cfg.get("autostart", True) and self.cfg.get("input"):
            root.after(300, lambda: self.start(auto=True))

    def img(self, name):
        return self.timg.img[name] if self.timg is not None else ""

    def _fit_window(self):
        root = self.root
        root.update_idletasks()
        s = self.scale
        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        top, bottom = 0, sh - int(48 * s)
        try:   # obszar roboczy ekranu (bez paska zadan)
            import ctypes
            import ctypes.wintypes as wt
            rc = wt.RECT()
            if ctypes.windll.user32.SystemParametersInfoW(0x30, 0, ctypes.byref(rc), 0):
                top, bottom = rc.top, rc.bottom
        except Exception:
            pass
        W = min(max(self.outer.winfo_reqwidth(), int(1000 * s)), sw - 40)
        H = self.area.inner.winfo_reqheight() + self.hdr.winfo_reqheight() + int(40 * s)
        title = int(40 * s)
        H = min(H, bottom - top - title - int(16 * s))
        y = top + max(0, (bottom - top - title - H) // 2)
        root.geometry(f"{W}x{H}+{max(0, (sw - W) // 2)}+{y}")
        root.minsize(int(760 * s), int(480 * s))

    # ------------------------------------------------------------------ motyw
    def set_text(self, widget, text=None, role=None):
        if role is not None:
            self._roles[widget] = role
        kw = {}
        if text is not None:
            kw["text"] = text
        r = self._roles.get(widget)
        if r:
            kw["foreground"] = self.T.get(r, self.T["text"])
        widget.configure(**kw)

    def set_theme(self, mode=None, accent=None):
        if mode is not None:
            self.theme_mode = mode
        if accent is not None:
            self.accent = accent
        self.T = build_theme(self.theme_mode, self.accent)
        self.apply_theme()
        self.schedule_save()

    def apply_theme(self):
        T, st = self.T, self.style
        if self.timg is not None:
            self.timg.paint(T)
        st.configure(".", background=T["bg"], foreground=T["text"], fieldbackground=T["surface2"],
                     bordercolor=T["border"], lightcolor=T["surface"], darkcolor=T["surface"],
                     troughcolor=T["surface2"], focuscolor=T["accent"], selectbackground=T["accent"],
                     selectforeground=T["accent_fg"], insertcolor=T["text"], font=F_BODY)
        st.configure("TFrame", background=T["bg"])
        st.configure("Card.TFrame", background=T["surface"], bordercolor=T["border"], relief="solid", borderwidth=1)
        st.configure("Inner.TFrame", background=T["surface"])
        st.configure("TLabel", background=T["bg"], foreground=T["text"])
        st.configure("Card.TLabel", background=T["surface"], foreground=T["text"])
        st.configure("Field.TLabel", background=T["surface"], foreground=T["muted"], font=F_SMALL)
        st.configure("Hint.TLabel", background=T["surface"], foreground=T["muted"], font=F_SMALL)
        st.configure("CardTitle.TLabel", background=T["surface"], foreground=T["text"], font=F_H)
        st.configure("Value.TLabel", background=T["surface"], foreground=T["accent_text"], font=F_VALUE)
        st.configure("Title.TLabel", background=T["bg"], foreground=T["text"], font=F_TITLE)
        st.configure("Sub.TLabel", background=T["bg"], foreground=T["muted"], font=F_SMALL)
        st.configure("Pill.TLabel", background=T["surface"], foreground=T["muted"], font=F_SMALL,
                     padding=(14, 8), relief="solid", borderwidth=1, bordercolor=T["border"])
        st.configure("Chip.TLabel", background=T["accent_soft"], foreground=T["chip_text"], font=F_PILL,
                     padding=(10, 4))

        def btn(name, bg, fg, hover, border=None, pad=(16, 9)):
            st.configure(name, background=bg, foreground=fg, bordercolor=border or bg, lightcolor=bg,
                         darkcolor=bg, focuscolor=fg, padding=pad, relief="flat", font=F_BTN,
                         focusthickness=1, anchor="center")
            st.map(name, background=[("disabled", T["surface2"]), ("pressed", hover), ("active", hover)],
                   foreground=[("disabled", T["muted"])],
                   lightcolor=[("active", hover)], darkcolor=[("active", hover)],
                   bordercolor=[("focus", T["accent"])])
        btn("TButton", T["surface2"], T["text"], T["hover"], T["border"])
        btn("Accent.TButton", T["accent"], T["accent_fg"], T["accent_hover"])
        btn("Danger.TButton", T["danger"], T["danger_fg"], _mix(T["danger"], T["bg"], 0.2))
        btn("Small.TButton", T["surface2"], T["text"], T["hover"], T["border"], pad=(12, 5))
        st.configure("Small.TButton", font=F_SMALL)
        btn("Mute.TButton", T["surface2"], T["text"], T["hover"], T["border"], pad=(9, 6))
        btn("MuteOn.TButton", T["danger"], T["danger_fg"], _mix(T["danger"], T["bg"], 0.2), pad=(9, 6))

        st.configure("TCheckbutton", background=T["surface"], foreground=T["text"],
                     indicatormargin=(0, 0, 10, 0), focuscolor=T["accent"], padding=(0, 5))
        st.map("TCheckbutton", background=[("active", T["surface"])], foreground=[("disabled", T["muted"])])
        st.configure("Hdr.TCheckbutton", background=T["bg"], foreground=T["text"], font=F_BTN)
        st.map("Hdr.TCheckbutton", background=[("active", T["bg"])])
        st.configure("Seg.Toolbutton", background=T["surface2"], foreground=T["text"], padding=(18, 9),
                     bordercolor=T["border"], lightcolor=T["surface2"], darkcolor=T["surface2"],
                     font=F_BTN, relief="flat", anchor="center")
        st.map("Seg.Toolbutton",
               background=[("selected", T["accent"]), ("active", T["hover"])],
               foreground=[("selected", T["accent_fg"])],
               lightcolor=[("selected", T["accent"])], darkcolor=[("selected", T["accent"])])
        st.configure("SegS.Toolbutton", background=T["surface2"], foreground=T["muted"], padding=(12, 5),
                     bordercolor=T["border"], lightcolor=T["surface2"], darkcolor=T["surface2"], font=F_SMALL,
                     relief="flat", anchor="center")
        st.map("SegS.Toolbutton", background=[("selected", T["accent"]), ("active", T["hover"])],
               foreground=[("selected", T["accent_fg"])],
               lightcolor=[("selected", T["accent"])], darkcolor=[("selected", T["accent"])])
        st.configure("Horizontal.TScale", background=T["surface"], troughcolor=T["surface"],
                     bordercolor=T["surface"], lightcolor=T["surface"], darkcolor=T["surface"])
        st.map("Horizontal.TScale", background=[("active", T["surface"])])
        st.configure("Vertical.TScrollbar", background=T["surface2"], troughcolor=T["bg"], bordercolor=T["bg"],
                     lightcolor=T["surface2"], darkcolor=T["surface2"], arrowcolor=T["muted"], gripcount=0)
        st.map("Vertical.TScrollbar", background=[("active", T["hover"])])
        st.configure("TCombobox", fieldbackground=T["surface2"], background=T["surface2"],
                     foreground=T["text"], arrowcolor=T["text"], bordercolor=T["border"],
                     lightcolor=T["surface2"], darkcolor=T["surface2"], padding=(8, 6), arrowsize=14)
        st.map("TCombobox",
               fieldbackground=[("readonly", T["surface2"])], foreground=[("readonly", T["text"])],
               selectbackground=[("readonly", T["surface2"])], selectforeground=[("readonly", T["text"])],
               bordercolor=[("focus", T["accent"]), ("hover", T["muted"])],
               background=[("active", T["hover"])])
        r = self.root
        r.option_add("*TCombobox*Listbox.background", T["surface"])
        r.option_add("*TCombobox*Listbox.foreground", T["text"])
        r.option_add("*TCombobox*Listbox.selectBackground", T["accent"])
        r.option_add("*TCombobox*Listbox.selectForeground", T["accent_fg"])
        r.option_add("*TCombobox*Listbox.font", F_BODY)
        for cb in (self.cb_in, self.cb_out, self.cb_lat, self.cb_ch):
            try:
                pd = cb.tk.call("ttk::combobox::PopdownWindow", cb)
                cb.tk.call(f"{pd}.f.l", "configure", "-background", T["surface"], "-foreground", T["text"],
                           "-selectbackground", T["accent"], "-selectforeground", T["accent_fg"])
            except Exception:
                pass

        r.configure(bg=T["bg"])
        self.area.canvas.configure(bg=T["bg"])
        if self.icon_lbl is not None:
            self.icon_lbl.configure(bg=T["bg"])
        self.meter.configure(bg=T["surface"])
        self.gmeter.configure(bg=T["surface"])
        self.viz.configure(bg=T["spec_bg"], highlightbackground=T["border"])
        for dot, key in self.legend_dots:
            dot.configure(bg=T["surface"], fg=T["viz_in"] if key == "in" else T["accent_text"])
        for w in list(self._roles):
            try:
                self.set_text(w)
            except tk.TclError:
                self._roles.pop(w, None)
        style_titlebar(r, T)
        if self._settings is not None:
            self._settings.refresh()

    # ------------------------------------------------------------------ budowa
    def _card(self, parent, title, subtitle=None):
        c = ttk.Frame(parent, style="Card.TFrame", padding=(18, 16))
        ttk.Label(c, text=title, style="CardTitle.TLabel").grid(row=0, column=0, columnspan=3, sticky="w")
        c.wrap = []
        if subtitle:
            sub = ttk.Label(c, text=subtitle, style="Hint.TLabel", justify="left")
            sub.grid(row=1, column=0, columnspan=3, sticky="w", pady=(2, 12))
            c.wrap.append(sub)
        c.columnconfigure(0, weight=1)
        pad = int(44 * self.scale)
        c.bind("<Configure>", lambda e: [l.configure(wraplength=max(120, e.width - pad)) for l in c.wrap])
        return c

    def _field(self, parent, row, label, widget):
        ttk.Label(parent, text=label, style="Field.TLabel").grid(row=row, column=0, columnspan=3, sticky="w",
                                                                  pady=(6, 3))
        widget.grid(row=row + 1, column=0, columnspan=3, sticky="ew")

    def _slider(self, parent, row, label, var, frm, to, fmt, cmd, hint=None, col=0, span=3, padx=(0, 0)):
        top = ttk.Frame(parent, style="Inner.TFrame")
        top.grid(row=row, column=col, columnspan=span, sticky="ew", pady=(10, 2), padx=padx)
        ttk.Label(top, text=label, style="Card.TLabel").pack(side="left")
        val = ttk.Label(top, text="", style="Value.TLabel")
        val.pack(side="right")
        sc = ttk.Scale(parent, from_=frm, to=to, variable=var, orient="horizontal",
                       command=lambda _=None: (val.configure(text=fmt(var.get())), cmd()))
        sc.grid(row=row + 1, column=col, columnspan=span, sticky="ew", padx=padx)
        if hint:
            h = ttk.Label(parent, text=hint, style="Hint.TLabel", justify="left")
            h.grid(row=row + 2, column=col, columnspan=span, sticky="w", padx=padx)
            if hasattr(parent, "wrap"):
                parent.wrap.append(h)
        refresh = lambda: val.configure(text=fmt(var.get()))
        refresh()
        self._refreshers.append(refresh)
        return sc, refresh

    def set_language(self, mode):
        """Zmiana jezyka bez restartu: zapisuje ustawienia i buduje interfejs od nowa."""
        if self._save_job:
            self.root.after_cancel(self._save_job)
        self.save_now()
        self.lang_mode = mode
        set_lang(mode)
        self.cfg["lang"] = mode
        had_settings = self._settings is not None
        if had_settings:
            self._settings.close()
        self.outer.destroy()
        self._roles = {}
        self.root.title(f"{APP_NAME} - " + tr("czysty dźwięk z AUX"))
        self._build()
        self._load_params_from_cfg()
        self.refresh_devices(select_saved=True)
        self.apply_theme()
        self._sync_buttons()
        self._set_status()
        self.save_now()
        if had_settings:
            self.open_settings()

    def _build(self):
        s = self.scale
        self._refreshers = []
        self.outer = outer = ttk.Frame(self.root, padding=(20, 16, 10, 0))
        outer.pack(fill="both", expand=True)

        # --- naglowek
        self.hdr = hdr = ttk.Frame(outer, padding=(0, 0, 10, 16))
        hdr.pack(fill="x")
        self.icon_lbl = None
        if self.icon_small is not None:
            self.icon_lbl = tk.Label(hdr, image=self.icon_small, bd=0)
            self.icon_lbl.pack(side="left", padx=(0, 12))
        tt = ttk.Frame(hdr)
        tt.pack(side="left")
        ttk.Label(tt, text=APP_NAME, style="Title.TLabel").pack(anchor="w")
        ttk.Label(tt, text=tr("Czysty dźwięk z AUX – filtr szumów i pisków"), style="Sub.TLabel").pack(anchor="w")
        ttk.Button(hdr, text=tr("Wygląd"), command=self.open_settings).pack(side="right")
        self.var_enabled = tk.BooleanVar(value=True)
        ttk.Checkbutton(hdr, text=tr("Filtry włączone"), variable=self.var_enabled, style="Hdr.TCheckbutton",
                        command=self._cmd("time")).pack(side="right", padx=(0, 16))
        self.lbl_status = ttk.Label(hdr, text="", style="Pill.TLabel")
        self.lbl_status.pack(side="right", padx=(0, 12))

        self.area = ScrollArea(outer)
        self.area.pack(fill="both", expand=True)
        body = ttk.Frame(self.area.inner, padding=(0, 0, 10, 4))
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=1, uniform="col")
        body.columnconfigure(1, weight=1, uniform="col")
        left = ttk.Frame(body)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        right = ttk.Frame(body)
        right.grid(row=0, column=1, sticky="nsew", padx=(8, 0))

        # --- urzadzenia
        p = self._card(left, tr("Urządzenia"), tr("Wybór jest zapamiętywany – przy każdym uruchomieniu to samo urządzenie."))
        p.pack(fill="x", pady=(0, 16))
        self.cb_in = ttk.Combobox(p, state="readonly")
        self._field(p, 2, tr("Wejście (konsola / AUX)"), self.cb_in)
        self.cb_out = ttk.Combobox(p, state="readonly")
        self._field(p, 4, tr("Odsłuch (gdzie ma grać)"), self.cb_out)
        self.cb_lat = ttk.Combobox(p, state="readonly", values=[tr(k) for k in LATENCY_MODES], width=16)
        ttk.Label(p, text=tr("Opóźnienie bufora"), style="Field.TLabel").grid(row=6, column=0, sticky="w", pady=(6, 3))
        self.cb_lat.grid(row=7, column=0, sticky="w")
        for cb in (self.cb_in, self.cb_out, self.cb_lat):
            cb.bind("<<ComboboxSelected>>", lambda e: self._devices_changed())
        chk = ttk.Frame(p, style="Inner.TFrame")
        chk.grid(row=8, column=0, columnspan=3, sticky="w", pady=(10, 0))
        self.var_all = tk.BooleanVar(value=self.cfg.get("show_all_apis", False))
        ttk.Checkbutton(chk, text=tr("Pokaż wszystkie sterowniki"), variable=self.var_all,
                        command=lambda: self.refresh_devices(select_saved=False)).pack(anchor="w")
        self.var_auto = tk.BooleanVar(value=self.cfg.get("autostart", True))
        ttk.Checkbutton(chk, text=tr("Startuj od razu po uruchomieniu programu"), variable=self.var_auto,
                        command=self.schedule_save).pack(anchor="w")
        row = ttk.Frame(p, style="Inner.TFrame")
        row.grid(row=9, column=0, columnspan=3, sticky="ew", pady=(14, 0))
        self.btn_start = ttk.Button(row, text="", style="Accent.TButton", command=self.toggle)
        self.btn_start.pack(side="left")
        ttk.Button(row, text=tr("Odśwież listę"), command=lambda: self.refresh_devices(select_saved=False)).pack(
            side="left", padx=10)

        # --- odsluch i nagrywanie
        p = self._card(left, tr("Odsłuch i nagrywanie"), tr("Głośność działa za filtrem – nie zmienia jego pracy."))
        p.pack(fill="x", pady=(0, 16))
        self.var_volume = tk.DoubleVar(value=100.0)
        _, self._ref_vol = self._slider(p, 2, tr("Głośność odsłuchu"), self.var_volume, 0.0, 400.0,
                                        lambda v: f"{round(v / 5) * 5:.0f}%",
                                        lambda: (self._set_view("time"), self._on_volume()),
                                        tr("100% = oryginalna głośność, 200% = dwa razy głośniej."))
        pr = ttk.Frame(p, style="Inner.TFrame")
        pr.grid(row=5, column=0, columnspan=3, sticky="ew", pady=(8, 0))
        self.btn_mute = ttk.Button(pr, image=self.img("vol"), text="", compound="left", style="Mute.TButton",
                                   command=self.toggle_mute)
        self.btn_mute.pack(side="left", padx=(0, 10))
        for pct in (50, 100, 150, 200, 300):
            ttk.Button(pr, text=f"{pct}%", style="Small.TButton",
                       command=lambda v=pct: self.set_volume(v)).pack(side="left", padx=(0, 6))
        self.var_hotkey = tk.BooleanVar(value=self.cfg.get("global_hotkey", True))
        ttk.Checkbutton(p, text=tr("Wyciszaj skrótem Ctrl+Shift+M (działa też w grze)"), variable=self.var_hotkey,
                        command=self._hotkey_toggled).grid(row=6, column=0, columnspan=3, sticky="w", pady=(10, 0))
        r = ttk.Frame(p, style="Inner.TFrame")
        r.grid(row=7, column=0, columnspan=3, sticky="ew", pady=(12, 0))
        self.btn_rec = ttk.Button(r, text="", command=self.toggle_rec)
        self.btn_rec.pack(side="left")
        ttk.Button(r, text=tr("Folder nagrań"), command=self.open_rec_dir).pack(side="left", padx=10)
        self.lbl_rec = ttk.Label(p, text="", style="Hint.TLabel")
        self.lbl_rec.grid(row=8, column=0, columnspan=3, sticky="w", pady=(8, 0))

        # --- brzmienie i kanaly
        p = self._card(left, tr("Brzmienie i kanały"), tr("Korektor działa za bramką – nie zmienia jej pracy."))
        p.pack(fill="both", expand=True)
        for c in range(3):
            p.columnconfigure(c, weight=1, uniform="eq")
        self.var_bass = tk.DoubleVar(value=0.0)
        self.var_mid = tk.DoubleVar(value=0.0)
        self.var_treble = tk.DoubleVar(value=0.0)
        fmt_eq = lambda v: f"{round(v):+.0f} dB" if round(v) else "0 dB"
        self.eq_sliders = []
        for c, (lbl, var) in enumerate(((tr("Bas"), self.var_bass), (tr("Środek"), self.var_mid),
                                        (tr("Sopran"), self.var_treble))):
            sc, _ = self._slider(p, 2, lbl, var, -12.0, 12.0, fmt_eq, self._cmd("freq"), col=c, span=1,
                                 padx=(0 if c == 0 else 8, 0 if c == 2 else 8))
            self.eq_sliders.append(sc)
        er = ttk.Frame(p, style="Inner.TFrame")
        er.grid(row=4, column=0, columnspan=3, sticky="ew", pady=(14, 0))
        ttk.Label(er, text=tr("Kanały"), style="Field.TLabel").pack(side="left", padx=(0, 8))
        self.cb_ch = ttk.Combobox(er, state="readonly", values=[tr(x) for x in CH_LABELS], width=22)
        self.cb_ch.pack(side="left")
        ttk.Button(er, text=tr("Wyzeruj korektor"), style="Small.TButton", command=self.reset_eq).pack(side="right")
        self.cb_ch.bind("<<ComboboxSelected>>", lambda e: self._cmd("time")())
        h = ttk.Label(p, text=tr("Mono pomaga, gdy dźwięk z konsoli słychać tylko w jednym uchu."), style="Hint.TLabel",
                      justify="left")
        h.grid(row=5, column=0, columnspan=3, sticky="w", pady=(4, 0))
        p.wrap.append(h)
        chk = ttk.Frame(p, style="Inner.TFrame")
        chk.grid(row=6, column=0, columnspan=3, sticky="w", pady=(8, 0))
        self.var_night = tk.BooleanVar(value=False)
        ttk.Checkbutton(chk, text=tr("Tryb nocny (ciche głośniej, wybuchy ciszej)"), variable=self.var_night,
                        command=self._cmd("time")).pack(anchor="w")
        self.var_hp = tk.BooleanVar(value=False)
        ttk.Checkbutton(chk, text=tr("Usuń dudnienie (poniżej 40 Hz)"), variable=self.var_hp,
                        command=self._cmd("freq")).pack(anchor="w")

        # --- bramka szumow
        p = self._card(right, tr("Bramka szumów"),
                       tr("Wycina dźwięk tylko w ciszy – nie rusza dźwięku gry. Bez nauki."))
        p.pack(fill="x", pady=(0, 16))
        gtop = ttk.Frame(p, style="Inner.TFrame")
        gtop.grid(row=2, column=0, columnspan=3, sticky="ew")
        self.var_gate_on = tk.BooleanVar(value=True)
        ttk.Checkbutton(gtop, text=tr("Bramka włączona"), variable=self.var_gate_on,
                        command=self._cmd("time")).pack(side="left")
        self.lbl_gate = ttk.Label(gtop, text="", style="Card.TLabel")
        self.lbl_gate.pack(side="right")
        self.gmeter = tk.Canvas(p, height=int(30 * s), highlightthickness=0, bd=0, cursor="sb_h_double_arrow")
        self.gmeter.grid(row=3, column=0, columnspan=3, sticky="ew", pady=(10, 2))
        self.gmeter.bind("<Button-1>", self._gmeter_click)
        self.gmeter.bind("<B1-Motion>", self._gmeter_click)
        h = ttk.Label(p, text=tr("Pasek = poziom wejścia, linia = próg. Kliknij albo przeciągnij, żeby ustawić próg."),
                      style="Hint.TLabel", justify="left")
        h.grid(row=4, column=0, columnspan=3, sticky="w")
        p.wrap.append(h)
        arow = ttk.Frame(p, style="Inner.TFrame")
        arow.grid(row=5, column=0, columnspan=3, sticky="w", pady=(10, 0))
        self.btn_gauto = ttk.Button(arow, text=tr("Ustaw próg automatycznie"), command=self.gate_auto)
        self.btn_gauto.pack(side="left")
        self.lbl_gauto = ttk.Label(arow, text=tr("(2 s ciszy w konsoli)"), style="Hint.TLabel")
        self.lbl_gauto.pack(side="left", padx=10)
        self.var_gfollow = tk.BooleanVar(value=False)
        ttk.Checkbutton(p, text=tr("Próg sam podąża za szumem (np. po zmianie głośności konsoli)"),
                        variable=self.var_gfollow, command=self._follow_toggled).grid(
            row=6, column=0, columnspan=3, sticky="w", pady=(8, 0))
        self.var_gthr = tk.DoubleVar(value=-45.0)
        self.var_gmargin = tk.DoubleVar(value=8.0)
        self.var_grange = tk.DoubleVar(value=GATE_FULL)
        self.var_ghold = tk.DoubleVar(value=150.0)
        self.var_grel = tk.DoubleVar(value=80.0)
        self.sc_thr, self._ref_thr = self._slider(
            p, 7, tr("Próg"), self.var_gthr, THR_MIN, THR_MAX, lambda v: f"{round(v):.0f} dB", self._cmd("time"))
        self.margin_box = ttk.Frame(p, style="Inner.TFrame")
        self.margin_box.grid(row=10, column=0, columnspan=3, sticky="ew")
        self.margin_box.columnconfigure(0, weight=1)
        self.sc_margin, _ = self._slider(self.margin_box, 0, tr("Zapas nad szumem"), self.var_gmargin, 6.0, 20.0,
                                         lambda v: f"{round(v):.0f} dB", self._cmd("time"))
        self.sc_range, _ = self._slider(p, 11, tr("Wyciszenie"), self.var_grange, 6.0, GATE_FULL,
                                        lambda v: tr("całkowite") if v >= GATE_FULL - 0.5 else f"{v:.0f} dB",
                                        self._cmd("time"))
        self.sc_hold, _ = self._slider(p, 13, tr("Przytrzymanie"), self.var_ghold, 0.0, 1000.0,
                                       lambda v: f"{round(v / 10) * 10:.0f} ms", self._cmd("time"))
        self.sc_rel, _ = self._slider(p, 15, tr("Zamykanie"), self.var_grel, 10.0, 1000.0,
                                      lambda v: f"{round(v / 10) * 10:.0f} ms", self._cmd("time"))

        # --- usuwanie pisku
        p = self._card(right, tr("Usuwanie pisku"),
                       tr("Wycisz grę i kliknij „Wykryj pisk” – program sam znajdzie piski i je wytnie."))
        p.pack(fill="x", pady=(0, 16))
        self.var_notch = tk.BooleanVar(value=True)
        ttk.Checkbutton(p, text=tr("Wycinaj piski"), variable=self.var_notch,
                        command=self._cmd("freq")).grid(row=2, column=0, columnspan=3, sticky="w")
        self.chips = ttk.Frame(p, style="Inner.TFrame")
        self.chips.grid(row=3, column=0, columnspan=3, sticky="w", pady=(8, 0))
        wr = ttk.Frame(p, style="Inner.TFrame")
        wr.grid(row=4, column=0, columnspan=3, sticky="w", pady=(10, 0))
        self.btn_whine = ttk.Button(wr, text=tr("Wykryj pisk"), style="Accent.TButton", command=self.detect_whine)
        self.btn_whine.pack(side="left")
        self.btn_wclear = ttk.Button(wr, text=tr("Wyczyść"), command=self.clear_whine)
        self.btn_wclear.pack(side="left", padx=10)
        self.lbl_whine = ttk.Label(wr, text="", style="Hint.TLabel", justify="left", wraplength=int(250 * s))
        self.lbl_whine.pack(side="left", padx=(4, 0))

        # --- podglad
        p = self._card(right, tr("Podgląd"))
        p.pack(fill="both", expand=True)
        self.meter = tk.Canvas(p, height=int(48 * s), highlightthickness=0, bd=0)
        self.meter.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(10, 0))
        vb = ttk.Frame(p, style="Inner.TFrame")
        vb.grid(row=3, column=0, columnspan=3, sticky="ew", pady=(10, 6))
        self.var_view = tk.StringVar(value="time")
        for val, text in (("time", tr("W czasie")), ("freq", tr("Częstotliwości"))):
            ttk.Radiobutton(vb, text=text, value=val, variable=self.var_view, style="SegS.Toolbutton",
                            command=lambda: setattr(self, "_viz_cache", None)).pack(side="left", padx=(0, 4))
        self.legend_dots = []
        for key, text in (("out", tr("po filtrach")), ("in", tr("przed"))):
            ttk.Label(vb, text=text, style="Hint.TLabel").pack(side="right", padx=(4, 0))
            d = tk.Label(vb, text="●", font=F_BODY, bd=0)
            d.pack(side="right", padx=(12, 0))
            self.legend_dots.append((d, key))
        self.viz = tk.Canvas(p, height=int(104 * s), highlightthickness=1, bd=0)
        self.viz.grid(row=4, column=0, columnspan=3, sticky="ew")
        self._viz_cache = None
        self._spec_db = None
        self._sync_buttons()

    # ------------------------------------------------------------------ okno Wyglad
    def open_settings(self):
        if self._settings is not None:
            self._settings.win.deiconify()
            self._settings.win.lift()
            self._settings.win.focus_force()
            return
        self._settings = SettingsWindow(self)

    # ------------------------------------------------------------------ parametry
    def _load_params_from_cfg(self):
        c = self.cfg.get("params", {})
        ver = self.cfg.get("params_version", 0)
        self.var_enabled.set(c.get("enabled", True) if ver >= 2 else True)
        self.var_gate_on.set(c.get("gate_on", True))
        # od 1.2 prog liczony jest ze szczytu sygnalu (jak w Odsluchu Xbox) - stare progi RMS nie pasuja
        self.var_gthr.set(max(THR_MIN, min(THR_MAX, c.get("gate_thr", -45.0) if ver >= 2 else -45.0)))
        self.var_ghold.set(c.get("gate_hold", 150.0) if ver >= 2 else 150.0)
        self.var_grel.set(c.get("gate_release", 80.0) if ver >= 2 else 80.0)
        self.var_grange.set(c.get("gate_range", GATE_FULL) if ver >= 2 else GATE_FULL)
        self.var_gfollow.set(c.get("gate_auto", False))
        self.var_gmargin.set(max(6.0, c.get("gate_margin", 8.0)))
        self.var_notch.set(c.get("notch_on", True))
        self.var_night.set(c.get("night", False))
        self.var_hp.set(c.get("highpass", False) if ver >= 2 else False)
        self.var_bass.set(c.get("eq_bass", 0.0))
        self.var_mid.set(c.get("eq_mid", 0.0))
        self.var_treble.set(c.get("eq_treble", 0.0))
        mode = c.get("ch_mode", "stereo")
        self.cb_ch.current(CH_MODES.index(mode) if mode in CH_MODES else 0)
        self.engine.set_param("notches", [float(f) for f in c.get("notches", [])][:6])
        vol = c.get("volume_pct", 100.0)
        if vol < 5:                 # 0% zapisane przez przypadek = "nic nie gra" - wracamy do 100%
            vol = 100.0
        self.var_volume.set(max(0.0, min(400.0, vol)))
        lat = self.cfg.get("latency", "Normalne")
        self.cb_lat.current(list(LATENCY_MODES).index(lat) if lat in LATENCY_MODES else 1)
        for f in self._refreshers:
            f()
        self._render_chips()
        self._follow_toggled(save=False)
        self.apply_params(save=False)
        self._on_volume(save=False)

    def _cmd(self, view):
        """Polecenie dla kontrolki: przelacza podglad na widok, w ktorym widac efekt, i stosuje ustawienia."""
        def f():
            self._set_view(view)
            self.apply_params()
        return f

    def _set_view(self, view):
        if self.var_view.get() != view:
            self.var_view.set(view)
            self._viz_cache = None

    def apply_params(self, save=True):
        e = self.engine
        e.set_param("enabled", bool(self.var_enabled.get()))
        e.set_param("gate_on", bool(self.var_gate_on.get()))
        e.set_param("gate_auto", bool(self.var_gfollow.get()))
        e.set_param("gate_margin", float(round(self.var_gmargin.get())))
        if not self.var_gfollow.get():
            e.set_param("gate_thr", float(round(self.var_gthr.get())))
        else:
            e.params["gate_thr"] = float(round(self.var_gthr.get()))
        e.set_param("gate_hold", float(round(self.var_ghold.get() / 10) * 10))
        e.set_param("gate_release", float(round(self.var_grel.get() / 10) * 10))
        e.set_param("gate_range", float(round(self.var_grange.get())))
        e.set_param("notch_on", bool(self.var_notch.get()))
        e.set_param("night", bool(self.var_night.get()))
        e.set_param("highpass", bool(self.var_hp.get()))
        i = self.cb_ch.current()
        e.set_param("ch_mode", CH_MODES[i] if 0 <= i < len(CH_MODES) else "stereo")
        e.set_param("eq_bass", float(round(self.var_bass.get())))
        e.set_param("eq_mid", float(round(self.var_mid.get())))
        e.set_param("eq_treble", float(round(self.var_treble.get())))
        on = bool(self.var_gate_on.get())
        follow = bool(self.var_gfollow.get())
        for w in (self.sc_range, self.sc_hold, self.sc_rel, self.sc_margin):
            w.state(["!disabled"] if on else ["disabled"])
        self.sc_thr.state(["!disabled"] if (on and not follow) else ["disabled"])
        self.btn_gauto.state(["!disabled"] if (on and not follow and not self._gate_measuring) else ["disabled"])
        if save:
            self.schedule_save()

    def _follow_toggled(self, save=True):
        if self.var_gfollow.get():
            self.margin_box.grid()
        else:
            self.margin_box.grid_remove()
        if save:
            self._cmd("time")()

    def reset_eq(self):
        for v in (self.var_bass, self.var_mid, self.var_treble):
            v.set(0.0)
        for f in self._refreshers:
            f()
        self._cmd("freq")()

    def set_volume(self, pct):
        self.var_volume.set(pct)
        self._ref_vol()
        self._set_view("time")
        self._on_volume()

    def _on_volume(self, save=True):
        v = float(round(self.var_volume.get() / 5) * 5)
        self.engine.set_param("volume_pct", v)
        if save:
            self.schedule_save()
        self._set_status()

    def toggle_mute(self):
        self._set_view("time")
        self.engine.muted = not self.engine.muted
        self._sync_buttons()
        self._set_status()

    def _key_mute(self, e):
        if e.widget.winfo_class() in ("TCombobox", "Entry", "TEntry"):
            return
        self.toggle_mute()

    def _hotkey_toggled(self, save=True):
        if self.var_hotkey.get():
            self.hotkey.start()
            self.root.after(400, self._hotkey_check)
        else:
            self.hotkey.stop()
        if save:
            self.schedule_save()

    def _hotkey_check(self):
        if self.var_hotkey.get() and self.hotkey.ok is False:
            self.set_text(self.lbl_rec, tr("Skrót Ctrl+Shift+M jest zajęty przez inny program."), "warning")

    def schedule_save(self):
        if self._save_job:
            self.root.after_cancel(self._save_job)
        self._save_job = self.root.after(600, self.save_now)

    def save_now(self):
        self._save_job = None
        p = self.engine.params
        self.cfg["params"] = {k: (list(v) if isinstance(v, list) else v) for k, v in p.items()}
        self.cfg["params_version"] = 2
        self.cfg["autostart"] = bool(self.var_auto.get())
        self.cfg["show_all_apis"] = bool(self.var_all.get())
        self.cfg["latency"] = self._lat_key()
        self.cfg["global_hotkey"] = bool(self.var_hotkey.get())
        self.cfg["theme_mode"] = self.theme_mode
        self.cfg["lang"] = self.lang_mode
        self.cfg["accent"] = self.accent
        for k in ("learn_time", "learn_bursts"):
            self.cfg.pop(k, None)
        save_config(self.cfg)

    def _lat_key(self):
        i = self.cb_lat.current()
        keys = list(LATENCY_MODES)
        return keys[i] if 0 <= i < len(keys) else "Normalne"

    # ------------------------------------------------------------------ bramka
    def _gmeter_x2db(self, x):
        w = max(10, self.gmeter.winfo_width())
        return float(round(max(THR_MIN, min(THR_MAX, METER_MIN + (0 - METER_MIN) * x / w))))

    def _gmeter_click(self, e):
        if not self.var_gate_on.get() or self.var_gfollow.get():
            return
        self.var_gthr.set(self._gmeter_x2db(e.x))
        self._ref_thr()
        self._cmd("time")()

    def gate_auto(self):
        ch = self.engine.chain
        if not self.engine.running or ch is None:
            messagebox.showinfo(APP_NAME, tr("Najpierw kliknij Start."))
            return
        ch.start_measure(2.0)
        self._gate_measuring = True
        self.btn_gauto.state(["disabled"])
        self._set_view("time")
        self.set_text(self.lbl_gauto, tr("Mierzę szum… zostaw konsolę w ciszy"), "warning")

    # ------------------------------------------------------------------ pisk
    def _render_chips(self):
        for w in self.chips.winfo_children():
            w.destroy()
        freqs = self.engine.params["notches"]
        if not freqs:
            ttk.Label(self.chips, text=tr("Brak wyciętych częstotliwości"), style="Hint.TLabel").grid(row=0, column=0)
            self.btn_wclear.state(["disabled"])
        else:
            for i, f in enumerate(freqs):
                ttk.Label(self.chips, text=fmt_hz(f), style="Chip.TLabel").grid(
                    row=i // 6, column=i % 6, padx=(0, 6), pady=(0, 6), sticky="w")
            self.btn_wclear.state(["!disabled"])

    def detect_whine(self):
        ch = self.engine.chain
        if not self.engine.running or ch is None:
            messagebox.showinfo(APP_NAME, tr("Najpierw kliknij Start."))
            return
        self._set_view("freq")
        ch.start_capture(WHINE_SECONDS)
        self._whine_measuring = True
        self.btn_whine.state(["disabled"])
        self.btn_whine.configure(text=tr("Mierzę…"))
        self.set_text(self.lbl_whine, tr("Zachowaj ciszę w grze przez 3 sekundy…"), "warning")

    def _finish_whine(self, data):
        self._whine_measuring = False
        self.btn_whine.state(["!disabled"])
        self.btn_whine.configure(text=tr("Wykryj pisk"))
        try:
            freqs, loud = detect_whine(data, self.engine.sr)
        except Exception as ex:
            self.set_text(self.lbl_whine, f"{tr('błąd')}: {ex}", "danger")
            return
        if not freqs:
            self.set_text(self.lbl_whine, tr("Było za głośno. Wycisz grę i spróbuj ponownie.") if loud
                          else tr("Nie wykryto pisku, nie trzeba nic wycinać."), "warning" if loud else "success")
            return
        self.engine.set_param("notches", freqs)
        self.var_notch.set(True)
        self.apply_params()
        self._render_chips()
        msg = tr("Wycięto częstotliwości: {}.").format(len(freqs))
        if loud:
            msg += tr(" Było dość głośno – jeśli pisk został, zmierz jeszcze raz w ciszy.")
        self.set_text(self.lbl_whine, msg, "warning" if loud else "success")
        self.save_now()

    def clear_whine(self):
        self._set_view("freq")
        self.engine.set_param("notches", [])
        self._render_chips()
        self.set_text(self.lbl_whine, tr("Wyczyszczono. Kliknij „Wykryj pisk”, żeby zmierzyć ponownie."), "muted")
        self.schedule_save()

    # ------------------------------------------------------------------ urzadzenia
    def _dev_key(self, idx):
        d = sd.query_devices(idx)
        return {"name": d["name"], "hostapi": hostapi_name(d)}

    def _find_saved(self, saved, items):
        if not saved or not saved.get("name"):
            return None
        devs = {i: sd.query_devices(i) for i, _ in items}
        for i, d in devs.items():
            if d["name"] == saved["name"] and hostapi_name(d) == saved.get("hostapi"):
                return i
        for i, d in devs.items():
            if d["name"] == saved["name"]:
                return i
        sn = saved["name"].lower()
        for i, d in devs.items():  # MME skraca nazwy do 31 znakow
            dn = d["name"].lower()
            if dn.startswith(sn[:28]) or sn.startswith(dn[:28]):
                return i
        return None

    def refresh_devices(self, select_saved):
        if not self.engine.running:
            try:
                sd._terminate()
                sd._initialize()
            except Exception:
                pass
        saved_in = self.cfg.get("input")
        saved_out = self.cfg.get("output")
        if not select_saved:
            cur_in, cur_out = self._sel_in(), self._sel_out()
            saved_in = self._dev_key(cur_in) if cur_in is not None else saved_in
            if self.cb_out.current() == 0:
                saved_out = {"name": None}
            elif cur_out is not None:
                saved_out = self._dev_key(cur_out)

        show_all = self.var_all.get()
        ins, outs = [], []
        for i, d in enumerate(sd.query_devices()):
            api = hostapi_name(d)
            if not show_all and "WASAPI" not in api:
                continue
            label = d["name"] + (f"   [{api}]" if show_all else "")
            if d["max_input_channels"] > 0:
                ins.append((i, label))
            if d["max_output_channels"] > 0:
                outs.append((i, label))
        if not show_all and not ins:  # brak WASAPI - pokaz wszystko
            self.var_all.set(True)
            return self.refresh_devices(select_saved)
        if select_saved and saved_in and not show_all and saved_in.get("hostapi") and "WASAPI" not in saved_in["hostapi"]:
            self.var_all.set(True)
            return self.refresh_devices(select_saved)

        self.in_list, self.out_list = ins, outs
        self.cb_in["values"] = [l for _, l in ins]
        self.cb_out["values"] = [tr("(bez odsłuchu – tylko przechwytywanie)")] + [l for _, l in outs]

        i = self._find_saved(saved_in, ins)
        if i is None:
            try:
                di = sd.default.device[0]
                i = di if any(x == di for x, _ in ins) else (ins[0][0] if ins else None)
            except Exception:
                i = ins[0][0] if ins else None
            if saved_in and select_saved:
                self.set_text(self.lbl_status, tr("Nie znaleziono zapamiętanego wejścia: {}").format(saved_in["name"]),
                              "warning")
        if i is not None:
            self.cb_in.current([x for x, _ in ins].index(i))

        if saved_out and saved_out.get("name") is None:
            self.cb_out.current(0)
        else:
            o = self._find_saved(saved_out, outs)
            if o is None:
                try:
                    wasapi = [h for h in sd.query_hostapis() if "WASAPI" in h["name"]]
                    o = wasapi[0]["default_output_device"] if wasapi and not show_all else sd.default.device[1]
                except Exception:
                    o = None
            idxs = [x for x, _ in outs]
            self.cb_out.current(idxs.index(o) + 1 if o in idxs else (1 if outs else 0))

    def _sel_in(self):
        c = self.cb_in.current()
        return self.in_list[c][0] if 0 <= c < len(self.in_list) else None

    def _sel_out(self):
        c = self.cb_out.current()
        return self.out_list[c - 1][0] if c >= 1 and c - 1 < len(self.out_list) else None

    def _remember_devices(self):
        i, o = self._sel_in(), self._sel_out()
        if i is not None:
            self.cfg["input"] = self._dev_key(i)
        self.cfg["output"] = self._dev_key(o) if o is not None else {"name": None}
        self.schedule_save()

    def _devices_changed(self):
        self.engine.latency_blocks = LATENCY_MODES.get(self._lat_key(), 3.0)
        self._remember_devices()
        if self.engine.running:
            self.start()

    # ------------------------------------------------------------------ start/stop
    def toggle(self):
        if self.engine.running:
            self.stop()
        else:
            self.start()

    def start(self, auto=False):
        i, o = self._sel_in(), self._sel_out()
        if i is None:
            if not auto:
                messagebox.showwarning(APP_NAME, tr("Wybierz urządzenie wejściowe (konsolę)."))
            return
        self.engine.latency_blocks = LATENCY_MODES.get(self._lat_key(), 3.0)
        try:
            self.engine.start(i, o)
        except Exception as ex:
            self.engine.stop()
            self._want_running = auto and self._want_running
            self._sync_buttons()
            self.set_text(self.lbl_status, tr("Błąd uruchomienia: {}").format(ex), "danger")
            if not auto:
                messagebox.showerror(APP_NAME, tr("Nie udało się uruchomić audio:\n\n{}\n\nSpróbuj zaznaczyć „Pokaż wszystkie sterowniki” i wybrać to samo urządzenie z innym sterownikiem.").format(ex))
            return
        self._want_running = True
        self._gate_measuring = self._whine_measuring = False
        self.btn_whine.state(["!disabled"])
        self.btn_whine.configure(text=tr("Wykryj pisk"))
        self.apply_params(save=False)
        self._remember_devices()
        self._sync_buttons()
        self._set_status()

    def stop(self):
        self._want_running = False
        self.engine.stop()
        self._sync_buttons()
        self._set_status()

    def _sync_buttons(self):
        e = self.engine
        if e.running:
            self.btn_start.configure(text="■  " + tr("Stop"), style="Danger.TButton")
        else:
            self.btn_start.configure(text="▶  " + tr("Start"), style="Accent.TButton")
        if e.recorder is not None:
            self.btn_rec.configure(text=tr("■  Zatrzymaj nagrywanie"), style="Danger.TButton")
        else:
            self.btn_rec.configure(text=tr("●  Nagrywaj do WAV"), style="TButton")
        m = e.muted
        self.btn_mute.configure(image=self.img("mute_on" if m else "vol"),
                                text=("  " + tr("Wyciszone")) if m else ("  " + tr("Wycisz")),
                                style="MuteOn.TButton" if m else "Mute.TButton")

    # ------------------------------------------------------------------ status
    def _set_status(self):
        e = self.engine
        if not e.running:
            self.set_text(self.lbl_status, tr("●  Zatrzymane"), "muted")
            return
        if e.muted or e.params["volume_pct"] <= 0:
            st, role = tr("●  Wyciszone"), "warning"
        else:
            st, role = tr("●  Działa"), "success"
        st += f"  •  {e.sr} Hz  •  {tr('opóźnienie')} ~{e.latency_ms():.0f} ms"
        if e.underruns:
            st += f"  •  {tr('przerwy')}: {e.underruns}"
        if e.recorder is not None:
            st += f"  •  REC {e.recorder.frames / max(1, e.sr):.0f} s"
        if e.error:
            st += f"  •  {tr('błąd')}: {e.error}"
            role = "danger"
        if self.lbl_status.cget("text") != st or self._roles.get(self.lbl_status) != role:
            self.set_text(self.lbl_status, st, role)

    # ------------------------------------------------------------------ nagrywanie
    def toggle_rec(self):
        if self.engine.recorder is not None:
            rec = self.engine.stop_recording()
            self._sync_buttons()
            if rec:
                self.set_text(self.lbl_rec, tr("Zapisano: {}").format(os.path.basename(rec.path)), "success")
            return
        if not self.engine.running:
            messagebox.showinfo(APP_NAME, tr("Najpierw kliknij Start."))
            return
        path = self.engine.start_recording()
        self._sync_buttons()
        self.set_text(self.lbl_rec, tr("Nagrywanie: {}").format(os.path.basename(path)), "danger")

    def open_rec_dir(self):
        os.makedirs(REC_DIR, exist_ok=True)
        os.startfile(REC_DIR)

    # ------------------------------------------------------------------ petla UI
    def tick(self):
        try:
            self._tick()
        finally:
            self.root.after(40, self.tick)

    def _tick(self):
        e = self.engine
        ch = e.chain if e.running else None
        pin, pout = (e.peak_in, e.peak_out) if ch is not None else (0.0, 0.0)
        e.peak_in = e.peak_out = 0.0
        for k, p in enumerate((pin, pout)):
            db = 20 * np.log10(p) if p > 1e-6 else -90.0
            self._meter[k] = max(db, self._meter[k] - 1.5)
        self._draw_meters()
        self._draw_gmeter()
        self._draw_viz()

        # globalny skrot wyciszenia
        hp = self.hotkey.pressed
        if hp != self._hk_seen:
            n = hp - self._hk_seen
            self._hk_seen = hp
            if n % 2:
                self.toggle_mute()

        now = time.time()
        if self.theme_mode == "system" and now - self._last_sys_check > 2:
            self._last_sys_check = now
            if ("light" if system_is_light() else "dark") != self.T["mode"]:
                self.set_theme()

        if ch is not None:
            if self.var_gfollow.get() and abs(ch.gate_thr - self.var_gthr.get()) >= 0.5:
                self.var_gthr.set(round(ch.gate_thr))
                self._ref_thr()
                e.params["gate_thr"] = float(round(ch.gate_thr))
            if self._gate_measuring:
                thr = ch.measure_result()
                if thr is not None:
                    self._gate_measuring = False
                    self.var_gthr.set(thr)
                    self._ref_thr()
                    self.apply_params()
                    self.set_text(self.lbl_gauto, tr("Próg ustawiony: {} dB").format(f"{thr:.0f}"), "success")
            if self._whine_measuring:
                data = ch.capture_result()
                if data is not None:
                    self._finish_whine(data)
            if int(now * 4) % 2 == 0:
                self._set_status()

        # auto-wznowienie po odlaczeniu urzadzenia
        if self._want_running and now - self._last_health > 3:
            self._last_health = now
            if not e.healthy():
                self.set_text(self.lbl_status, tr("Urządzenie się rozłączyło – próbuję wznowić…"), "warning")
                e.stop()
                self.refresh_devices(select_saved=True)
                self.start(auto=True)
                self._want_running = True

    def _draw_meters(self):
        T = self.T
        c = self.meter
        w = max(10, c.winfo_width())
        c.delete("all")
        s = self.scale
        for k, (name, db) in enumerate(((tr("WEJ"), self._meter[0]), (tr("WYJ"), self._meter[1]))):
            y = (4 + k * 22) * s
            c.create_text(0, y + 8 * s, text=name, fill=T["muted"], anchor="w", font=F_SMALL)
            x0, x1 = 44 * s, w - 64 * s
            c.create_rectangle(x0, y + 3 * s, x1, y + 13 * s, fill=T["surface2"], outline="")
            frac = (min(0.0, db) + 60) / 60
            if frac > 0:
                col = T["success"] if db < -12 else (T["warning"] if db < -3 else T["danger"])
                c.create_rectangle(x0, y + 3 * s, x0 + (x1 - x0) * frac, y + 13 * s, fill=col, outline="")
            c.create_text(w, y + 8 * s, text=f"{db:.0f} dB" if db > -89 else "—", fill=T["text"],
                          anchor="e", font=F_SMALL)

    def _draw_gmeter(self):
        T, c, s = self.T, self.gmeter, self.scale
        e = self.engine
        ch = e.chain if e.running else None
        w, h = max(10, c.winfo_width()), max(10, c.winfo_height())
        lvl = ch.lvl_db if ch is not None else -90.0
        self._glvl = max(lvl, self._glvl - 2.0)
        c.delete("all")
        y0, y1 = 4 * s, h - 4 * s
        c.create_rectangle(0, y0, w, y1, fill=T["surface2"], outline="")
        frac = (max(METER_MIN, min(0.0, self._glvl)) - METER_MIN) / -METER_MIN
        on = bool(self.var_gate_on.get()) and bool(self.var_enabled.get())
        is_open = (ch is not None and ch.gate_is_open) if on else True
        col = T["success"] if is_open else T["muted"]
        if frac > 0:
            c.create_rectangle(0, y0, w * frac, y1, fill=col, outline="")
        thr = self.var_gthr.get()
        x = (thr - METER_MIN) / -METER_MIN * w
        c.create_line(x, 0, x, h, fill=T["accent_text"], width=max(2, int(2 * s)))
        c.create_polygon(x - 5 * s, 0, x + 5 * s, 0, x, 6 * s, fill=T["accent_text"], outline="")
        if not e.running:
            txt, role = tr("bramka czeka na Start"), "muted"
        elif not on:
            txt, role = tr("bramka wyłączona"), "muted"
        elif is_open:
            txt, role = tr("●  otwarta – gra"), "success"
        else:
            txt, role = tr("●  zamknięta – cisza"), "muted"
        if self.lbl_gate.cget("text") != txt or self._roles.get(self.lbl_gate) != role:
            self.set_text(self.lbl_gate, txt, role)

    # ------------------------------------------------------------------ podglad przed / po
    def _draw_viz(self):
        c, T, s = self.viz, self.T, self.scale
        w, h = max(40, c.winfo_width()), max(40, c.winfo_height())
        c.delete("all")
        e = self.engine
        if not e.running:
            c.create_text(w / 2, h / 2, text=tr("Kliknij Start, żeby zobaczyć podgląd dźwięku"), fill=T["muted"],
                          font=F_SMALL)
            return
        if self.var_view.get() == "freq":
            self._draw_freq(c, T, s, w, h)
        else:
            self._draw_time(c, T, s, w, h)

    def _draw_time(self, c, T, s, w, h):
        lo = METER_MIN
        top, bot = 4 * s, h - 4 * s
        Y = lambda db: top + (min(0.0, max(lo, db)) / lo) * (bot - top)
        for db in (-20, -40, -60):
            c.create_line(0, Y(db), w, Y(db), fill=T["grid"])
            c.create_text(4, Y(db) - 1, text=f"{db} dB", fill=T["grid_text"], font=F_TINY, anchor="sw")
        data = np.array(self.engine.hist, dtype=np.float64) if self.engine.hist else np.zeros((0, 2))
        cols = max(10, int(w / (2 * s)))
        per = max(1, 1200 // cols)
        n = (len(data) // per) * per
        if n >= per:
            d = data[len(data) - n:].reshape(-1, per, 2).max(axis=1)
            db = 20 * np.log10(np.maximum(d, 1e-7))
            k = len(db)
            xs = w - (k - 1 - np.arange(k)) * (w / (1200 / per))
            yo = [Y(v) for v in db[:, 1]]
            yi = [Y(v) for v in db[:, 0]]
            poly = [xs[0], bot] + [v for xy in zip(xs, yo) for v in xy] + [xs[-1], bot]
            c.create_polygon(poly, fill=T["viz_fill"], outline="")
            if k > 1:
                c.create_line(*[v for xy in zip(xs, yi) for v in xy], fill=T["viz_in"], width=max(1, int(1.2 * s)))
                c.create_line(*[v for xy in zip(xs, yo) for v in xy], fill=T["accent_line"], width=max(2, int(2 * s)))
        if self.var_gate_on.get() and self.var_enabled.get():
            y = Y(self.var_gthr.get())
            c.create_line(0, y, w, y, fill=T["text"], dash=(6, 4), width=max(1, int(s)))
            c.create_text(w - 4, y - 2, text=tr("próg {} dB").format(f"{self.var_gthr.get():.0f}"), fill=T["text"],
                          font=F_TINY, anchor="se")
        c.create_text(w - 4, bot, text=tr("ostatnie 6 s"), fill=T["grid_text"], font=F_TINY, anchor="se")

    def _draw_freq(self, c, T, s, w, h):
        e = self.engine
        sr = e.sr or 48000
        fmax = min(20000.0, sr / 2)
        key = (w, sr)
        if self._viz_cache is None or self._viz_cache[0] != key:
            fr = np.geomspace(30.0, fmax, max(40, int(w / (1.5 * s))))
            bins = np.clip(np.round(fr / sr * SCOPE_N).astype(int), 1, SCOPE_N // 2)
            xs = (np.log(fr) - np.log(30.0)) / (np.log(fmax) - np.log(30.0)) * w
            win = np.hanning(SCOPE_N).astype(np.float32)
            self._viz_cache = (key, bins, xs, win)
            self._spec_db = None
        _, bins, xs, win = self._viz_cache
        ref = win.sum() / 2
        pos = e.scope_pos
        a_in = np.roll(e.scope_in, -pos)
        a_out = np.roll(e.scope_out, -pos)
        cur = np.stack([20 * np.log10(np.abs(np.fft.rfft(a * win))[bins] / ref + 1e-9) for a in (a_in, a_out)])
        self._spec_db = cur if self._spec_db is None else 0.55 * self._spec_db + 0.45 * cur
        lo, hi = -120.0, -10.0
        top, bot = 4 * s, h - 14 * s
        Y = lambda v: top + (hi - np.clip(v, lo, hi)) / (hi - lo) * (bot - top)
        X = lambda f: (np.log(f) - np.log(30.0)) / (np.log(fmax) - np.log(30.0)) * w
        for f in (50, 100, 200, 500, 1000, 2000, 5000, 10000):
            if f < fmax:
                c.create_line(X(f), top, X(f), bot, fill=T["grid"])
                c.create_text(X(f) + 3, h - 1, text=(f"{f // 1000}k" if f >= 1000 else str(f)),
                              fill=T["grid_text"], font=F_TINY, anchor="sw")
        yi, yo = Y(self._spec_db[0]), Y(self._spec_db[1])
        poly = [xs[0], bot] + [v for xy in zip(xs, yo) for v in xy] + [xs[-1], bot]
        c.create_polygon(poly, fill=T["viz_fill"], outline="")
        c.create_line(*[v for xy in zip(xs, yi) for v in xy], fill=T["viz_in"], width=max(1, int(1.2 * s)))
        c.create_line(*[v for xy in zip(xs, yo) for v in xy], fill=T["accent_line"], width=max(2, int(1.6 * s)))
        if self.var_notch.get() and self.var_enabled.get():
            for f in e.params["notches"]:
                if 30 < f < fmax:
                    c.create_polygon(X(f) - 4 * s, bot + 1, X(f) + 4 * s, bot + 1, X(f), bot - 5 * s,
                                     fill=T["accent_line"], outline="")
        if self.var_hp.get() and self.var_enabled.get():
            c.create_rectangle(0, top, X(40.0), bot, fill=T["grid"], outline="", stipple="gray50")

    def on_close(self):
        self._want_running = False
        self.hotkey.stop()
        self.engine.stop()
        if self._save_job:
            self.root.after_cancel(self._save_job)
        self.save_now()
        self.root.destroy()


class SettingsWindow:
    """Okno 'Wyglad': tryb jasny/ciemny/systemowy + kolor akcentu (tecza, podstawowe, wlasny) + jezyk."""
    def __init__(self, app):
        self.app = app
        self.SW = int(32 * app.scale)    # srednica probki koloru
        self.GAP = int(12 * app.scale)
        T = app.T
        self.win = w = tk.Toplevel(app.root)
        w.title(f"{tr('Wygląd')} – {APP_NAME}")
        w.transient(app.root)
        w.resizable(False, False)
        w.protocol("WM_DELETE_WINDOW", self.close)
        self.hover = None

        card = ttk.Frame(w, style="Card.TFrame", padding=(22, 20))
        card.pack(fill="both", expand=True, padx=16, pady=16)
        card.columnconfigure(0, weight=1)

        ttk.Label(card, text=tr("Tryb"), style="CardTitle.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(card, text=tr("Systemowy przełącza się razem z Windowsem."), style="Hint.TLabel").grid(
            row=1, column=0, sticky="w", pady=(2, 10))
        seg = ttk.Frame(card, style="Inner.TFrame")
        seg.grid(row=2, column=0, sticky="w")
        self.var_mode = tk.StringVar(value=app.theme_mode)
        for val, text in THEME_MODES:
            ttk.Radiobutton(seg, text=tr(text), value=val, variable=self.var_mode, style="Seg.Toolbutton",
                            command=lambda: app.set_theme(mode=self.var_mode.get()), width=11).pack(
                side="left", padx=(0, 6))

        ttk.Label(card, text=tr("Kolor akcentu"), style="CardTitle.TLabel").grid(row=3, column=0, sticky="w", pady=(22, 0))
        self.lbl_sel = ttk.Label(card, text="", style="Hint.TLabel")
        self.lbl_sel.grid(row=4, column=0, sticky="w", pady=(2, 10))

        ttk.Label(card, text=tr("Tęcza"), style="Field.TLabel").grid(row=5, column=0, sticky="w", pady=(0, 4))
        self.c_rain = self._swatches(card, 6, ACCENTS_RAINBOW)
        ttk.Label(card, text=tr("Podstawowe"), style="Field.TLabel").grid(row=7, column=0, sticky="w", pady=(14, 4))
        basic = ttk.Frame(card, style="Inner.TFrame")
        basic.grid(row=8, column=0, sticky="w")
        self.c_basic = self._swatches(basic, None, ACCENTS_BASIC)
        self.c_basic.pack(side="left")
        ttk.Button(basic, text=tr("Własny kolor…"), command=self.pick_custom).pack(side="left", padx=(12, 0))

        ttk.Label(card, text=tr("Język"), style="CardTitle.TLabel").grid(row=9, column=0, sticky="w", pady=(22, 10))
        lseg = ttk.Frame(card, style="Inner.TFrame")
        lseg.grid(row=10, column=0, sticky="w")
        self.var_lang = tk.StringVar(value=app.lang_mode)
        for val, text in (("pl", "Polski"), ("en", "English"), ("auto", tr("Jak w systemie"))):
            ttk.Radiobutton(lseg, text=text, value=val, variable=self.var_lang, style="Seg.Toolbutton", width=11,
                            command=lambda: app.root.after(10, lambda: app.set_language(self.var_lang.get()))).pack(
                side="left", padx=(0, 6))

        bottom = ttk.Frame(card, style="Inner.TFrame")
        bottom.grid(row=11, column=0, sticky="e", pady=(24, 0))
        ttk.Button(bottom, text=tr("Gotowe"), style="Accent.TButton", command=self.close).pack(side="right")

        self.refresh()
        w.update_idletasks()
        x = app.root.winfo_rootx() + app.root.winfo_width() - w.winfo_reqwidth() - 40
        y = app.root.winfo_rooty() + 60
        w.geometry(f"+{max(0, x)}+{max(0, y)}")
        w.focus_force()

    def _swatches(self, parent, row, items):
        n = len(items)
        c = tk.Canvas(parent, width=n * (self.SW + self.GAP) - self.GAP + 8, height=self.SW + 8,
                      highlightthickness=0, bd=0, cursor="hand2")
        c.items = items
        if row is not None:
            c.grid(row=row, column=0, sticky="w")
        c.bind("<Button-1>", lambda e: self._click(c, e.x))
        c.bind("<Motion>", lambda e: self._hover(c, e.x))
        c.bind("<Leave>", lambda e: self._hover(None, 0))
        return c

    def _index(self, c, x):
        i = int((x - 4) // (self.SW + self.GAP))
        return i if 0 <= i < len(c.items) else None

    def _click(self, c, x):
        i = self._index(c, x)
        if i is not None:
            self.app.set_theme(accent=c.items[i][1])

    def _hover(self, c, x):
        self.hover = tr(c.items[self._index(c, x)][0]) if c is not None and self._index(c, x) is not None else None
        self._update_label()

    def pick_custom(self):
        from tkinter import colorchooser
        cur = self.app.T["accent"]
        res = colorchooser.askcolor(color=cur, title=tr("Wybierz kolor akcentu"), parent=self.win)
        if res and res[1]:
            self.app.set_theme(accent=res[1].lower())

    def _accent_name(self):
        a = self.app.accent
        for name, col in ACCENTS_RAINBOW + ACCENTS_BASIC:
            if col == a:
                return tr(name)
        return tr("Własny ({})").format(a)

    def _update_label(self):
        txt = tr("Wybrany: {}").format(self._accent_name())
        if self.hover:
            txt += f"     •     {self.hover}"
        self.lbl_sel.configure(text=txt)

    def _draw(self, c):
        T = self.app.T
        c.configure(bg=T["surface"])
        c.delete("all")
        for i, (name, col) in enumerate(c.items):
            x = 4 + i * (self.SW + self.GAP)
            y = 4
            sel = col == self.app.accent
            if col == "mono":
                c.create_arc(x, y, x + self.SW, y + self.SW, start=45, extent=180, fill="#111318", outline="")
                c.create_arc(x, y, x + self.SW, y + self.SW, start=225, extent=180, fill="#f5f5f7", outline="")
                c.create_oval(x, y, x + self.SW, y + self.SW, outline=T["border"])
            else:
                c.create_oval(x, y, x + self.SW, y + self.SW, fill=col, outline="")
            if sel:
                c.create_oval(x - 3, y - 3, x + self.SW + 3, y + self.SW + 3, outline=T["text"], width=2)
                if col != "mono":
                    c.create_text(x + self.SW / 2, y + self.SW / 2, text="✓", fill=readable_on(col),
                                  font=("Segoe UI Semibold", 12))

    def refresh(self):
        T = self.app.T
        self.win.configure(bg=T["bg"])
        self.var_mode.set(self.app.theme_mode)
        self._draw(self.c_rain)
        self._draw(self.c_basic)
        self._update_label()
        style_titlebar(self.win, T)

    def close(self):
        self.app._settings = None
        self.win.destroy()


def main():
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("PureAux.App")
    except Exception:
        pass
    root = tk.Tk()
    try:
        root.iconbitmap(default=os.path.join(ICON_DIR, "ikona.ico"))
    except Exception:
        pass
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
