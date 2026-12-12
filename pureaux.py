# -*- coding: utf-8 -*-
"""
PureAux - przechwytywanie dzwieku z konsoli (wejscie mikrofon / line-in),
odszumianie (piski, szum, buczenie), odsluch na wybranym wyjsciu i nagrywanie.

Jak dziala filtr:
  1. Na "czystym" wejsciu (konsola bez dzwieku) klikasz "Naucz sie szumu" -
     program przez 8 s mierzy widmo szumu i zapamietuje je (tez po restarcie).
  2. Kazda ramka dzwieku jest filtrowana w dziedzinie czestotliwosci
     (redukcja szumu metoda Wienera / odejmowania widmowego) + wycinanie
     wykrytych pisków (tonów) + filtr gornoprzepustowy na dudnienie.
  3. Adaptacja: program na biezaco sledzi poziom szumu, wiec gdy zmienisz
     glosnosc (konsoli / Windowsa), filtr przesuwa profil szumu i brzmi tak samo.
  4. Suwak glosnosci odsluchu dziala PO filtrze - nie zmienia jego pracy.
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
from scipy.ndimage import binary_dilation, median_filter
from scipy.signal import butter, sosfilt

import tkinter as tk
from tkinter import messagebox, ttk

APP_NAME = "PureAux"
APP_VERSION = "1.1.0"
CONFIG_DIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "PureAux")
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")
REC_DIR = os.path.join(os.path.expanduser("~"), "Documents", "PureAux - nagrania")

NFFT = 1024
HOP = 256          # 75% zakladki - gladszy dzwiek
LEARN_SECONDS = 10.0
LEARN_CHOICES = ["5 s", "10 s", "20 s", "30 s", "60 s"]
DN_PARAMS = ("enabled", "denoise", "strength", "floor_db", "adaptive", "notch", "highpass",
             "gate_on", "gate_thr", "gate_range", "gate_hold", "gate_release")
LATENCY_MODES = {"Niskie": 1.5, "Normalne": 3.0, "Bezpieczne": 6.0}  # w blokach po 512 probek
DD_ALPHA = 0.98    # wygladzanie estymatora decision-directed (mniej "metalicznego" szumu)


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
class Denoiser:
    """Odszumianie STFT (sqrt-Hann, 50% zakladki) z profilem szumu i adaptacja poziomu."""

    def __init__(self, sr, nch=2):
        self.sr = sr
        self.nch = nch
        self.n = NFFT
        self.hop = HOP
        self.nb = self.n // 2 + 1
        self.freqs = np.fft.rfftfreq(self.n, 1.0 / sr)
        self.win = np.sqrt(0.5 - 0.5 * np.cos(2 * np.pi * np.arange(self.n) / self.n)).astype(np.float32)
        self.win2 = self.win[:, None]
        self.ola_gain = np.float32(self.hop / np.sum(self.win.astype(np.float64) ** 2))
        self.p_ref = (self.win.sum() / 2.0) ** 2  # moc pelnoskalowego sinusa -> 0 dB
        self.in_buf = np.zeros((self.n, nch), np.float32)
        self.ola = np.zeros((self.n, nch), np.float32)
        self.pending = np.zeros((0, nch), np.float32)
        self.prev_snr = None

        # parametry (ustawiane z GUI)
        self.enabled = True
        self.strength = 1.5
        self.floor_db = 25.0
        self.adaptive = True
        self.notch = True
        self.highpass = True
        self.denoise = False      # redukcja szumu z profilem (widmowa)
        # bramka szumow (czasowa, z wyprzedzeniem)
        self.gate_on = True
        self.gate_thr = -50.0     # dBFS
        self.gate_range = 40.0    # dB wyciszenia, gdy zamknieta
        self.gate_hold = 120.0    # ms
        self.gate_release = 250.0 # ms
        self.g_lookahead = (self.n - self.hop) // self.hop   # opoznienie STFT w blokach
        self.g_queue = collections.deque([0.0] * (self.g_lookahead + 1), maxlen=self.g_lookahead + 1)
        self.g_open = False
        self.g_hold_left = 0
        self.g_gain = 1.0
        self.g_applied = 1.0
        self.gate_lvl = -120.0
        self.gate_measure_left = 0
        self.gate_lvls = []
        self.gate_auto = None
        self.band = (self.freqs > 150) & (self.freqs < 15000)

        # filtr gornoprzepustowy 40 Hz (dudnienie / DC)
        self.sos = butter(2, 40.0, "highpass", fs=sr, output="sos")
        self.zi = np.zeros((self.sos.shape[0], 2, nch))

        # profil szumu
        self.profile = None
        self.tonal = np.zeros(self.nb, bool)
        self.valid = np.zeros(self.nb, bool)
        self.k_ref = None
        self.logk = 0.0

        # tracker minimum (minimum statistics)
        self.sub_len = max(1, int(round(0.5 * sr / self.hop)))
        self._reset_tracker()

        # nauka
        self.learn_total = 0
        self.learn_left = 0
        self.learn_frames = []
        self.learn_n = 0
        self.learn_status = None  # None / "ok" / "silent"

        # do wyswietlania
        self.disp = None

    # ---- tracker
    def _reset_tracker(self):
        self.sm = None
        self.min_cur = np.full(self.nb, np.inf)
        self.hist = collections.deque(maxlen=8)
        self.hist_min = None
        self.sub_ct = 0

    def _track(self, P):
        self.sm = P.copy() if self.sm is None else 0.92 * self.sm + 0.08 * P
        np.minimum(self.min_cur, self.sm, out=self.min_cur)
        self.sub_ct += 1
        if self.sub_ct >= self.sub_len:
            self.hist.append(self.min_cur.copy())
            self.hist_min = np.min(np.stack(self.hist), axis=0)
            self.min_cur = self.sm.copy()
            self.sub_ct = 0

    def _trk(self):
        if self.hist_min is None:
            return None
        return np.minimum(self.hist_min, self.min_cur)

    # ---- nauka profilu
    def start_learning(self, seconds=LEARN_SECONDS, bursts=False):
        self._reset_tracker()
        self.learn_bursts = bursts
        self.learn_trk = None
        self.learn_frames = []
        self.learn_n = 0
        self.learn_status = None
        self.learn_total = int(seconds * self.sr / self.hop)
        self.learn_left = self.learn_total

    def finish_learning(self):
        """Liczy profil (wywolywane z watku GUI, zeby nie blokowac dzwieku)."""
        F = np.stack(self.learn_frames).astype(np.float64) if self.learn_frames else np.zeros((1, self.nb))
        self.learn_frames = []
        if getattr(self, "learn_bursts", False) and len(F) > 16:
            # tryb "lap zakloceni": profil obejmuje tez chwilowe skoki szumu (mysz, USB, dysk).
            # Ramki wygladzone w czasie (~25 ms), potem 95. percentyl w kazdym pasmie.
            k = 4
            c = np.cumsum(F, axis=0)
            Fs = (c[k:] - c[:-k]) / k
            prof = np.maximum(F.mean(axis=0), np.percentile(Fs, 97, axis=0))
        else:
            # zwykly tryb: odrzucamy 10% najglosniejszych ramek (stuki, trzaski)
            e = F.sum(axis=1)
            keep = e <= np.percentile(e, 90)
            prof = F[keep].mean(axis=0) if keep.any() else F.mean(axis=0)
        if prof.max() < 1e-14:
            self.learn_status = "silent"
            return
        db = 10 * np.log10(prof + 1e-20)
        med = median_filter(db, size=15, mode="nearest")
        ton = (db - med > 9.0) & (self.freqs > 300) & (self.freqs < 18000)
        ton = binary_dilation(ton, iterations=1)
        self._set_profile(prof, ton, None)
        trk = self.learn_trk
        if trk is not None and self.valid.any():
            r = trk[self.valid] / self.profile[self.valid]
            self.k_ref = float(max(np.percentile(r, 20), 1e-6))
        else:
            self.k_ref = None
        self.learn_status = "ok"

    def _set_profile(self, prof, tonal, k_ref):
        prof = np.asarray(prof, np.float64)
        valid = (~tonal) & (self.freqs > 150) & (self.freqs < 15000) & (prof > 1e-16)
        if valid.sum() < 20:
            valid = prof > 1e-16
        self.tonal = tonal
        self.valid = valid
        self.k_ref = k_ref
        self.logk = 0.0
        self.profile = prof

    def load_profile(self, data):
        prof = np.array(data["profile"], np.float64)
        if len(prof) != self.nb:
            return False
        tonal = np.zeros(self.nb, bool)
        tonal[[i for i in data.get("tonal", []) if 0 <= i < self.nb]] = True
        self._set_profile(prof, tonal, data.get("k_ref"))
        # ostatnio zmierzony poziom szumu - po restarcie filtr dziala od razu jak przed zamknieciem
        self.logk = float(np.clip(data.get("logk", 0.0), np.log(0.01), np.log(100.0)))
        return True

    def export_profile(self):
        if self.profile is None:
            return None
        return {
            "sr": self.sr,
            "nfft": self.n,
            "profile": [float(v) for v in self.profile],
            "tonal": [int(i) for i in np.nonzero(self.tonal)[0]],
            "k_ref": self.k_ref,
            "logk": float(self.logk),
        }

    def clear_profile(self):
        self.profile = None
        self.tonal = np.zeros(self.nb, bool)
        self.k_ref = None
        self.logk = 0.0

    # ---- estymata szumu
    def _update_k(self):
        if self.profile is None or not self.k_ref or not self.adaptive:
            return
        trk = self._trk()
        if trk is None:
            return
        r = trk[self.valid] / self.profile[self.valid]
        idx = int(len(r) * 0.2)
        q = np.partition(r, idx)[idx]
        kn = float(np.clip(q / self.k_ref, 0.01, 100.0))
        d = np.log(kn) - self.logk
        self.logk += (0.03 if d < 0 else 0.005) * d

    def noise_estimate(self):
        if self.profile is not None:
            if self.adaptive and self.k_ref:
                return self.profile * np.exp(self.logk)
            return self.profile
        trk = self._trk()
        if trk is not None:
            return trk * 2.0
        return None

    def noise_shift_db(self):
        return 10 * np.log10(np.exp(self.logk)) if (self.adaptive and self.k_ref) else 0.0

    # ---- przetwarzanie
    def _gain(self, P, N):
        # Wiener z estymatorem a-priori SNR "decision-directed" (Ephraim-Malah):
        # gain zmienia sie plynnie w czasie, wiec nie ma "metalicznych" blyskow szumu.
        gamma = P / (N * self.strength + 1e-20)
        inst = np.maximum(gamma - 1.0, 0.0)
        if self.prev_snr is None:
            xi = inst
        else:
            xi = DD_ALPHA * self.prev_snr + (1.0 - DD_ALPHA) * inst
        xi = np.maximum(xi, 1e-3)
        G = xi / (1.0 + xi)
        floor = 10 ** (-self.floor_db / 20.0)
        G = np.maximum(G, floor)
        Gs = G.copy()
        Gs[1:-1] = 0.25 * G[:-2] + 0.5 * G[1:-1] + 0.25 * G[2:]
        self.prev_snr = Gs * Gs * gamma
        return Gs.astype(np.float32)

    # ---- bramka szumow
    def gate_start_measure(self, seconds=2.0):
        self.gate_lvls = []
        self.gate_auto = None
        self.gate_measure_left = int(seconds * self.sr / self.hop)

    def _gate_detect(self, x):
        """Poziom wejscia (RMS bloku ~5 ms) -> decyzja otwarta/zamknieta z histereza i przytrzymaniem."""
        lvl = 10 * np.log10(float(np.mean(x.astype(np.float64) ** 2)) + 1e-12)
        self.gate_lvl = lvl
        if self.gate_measure_left > 0:
            self.gate_lvls.append(lvl)
            self.gate_measure_left -= 1
            if self.gate_measure_left == 0 and self.gate_lvls:
                # prog: tuz nad najglosniejszymi momentami samego szumu
                self.gate_auto = float(min(-10.0, np.percentile(self.gate_lvls, 99) + 6.0))
        hold = int(self.gate_hold / 1000.0 * self.sr / self.hop)
        if lvl > self.gate_thr:
            self.g_open = True
            self.g_hold_left = hold
        elif lvl < self.gate_thr - 3.0:      # histereza 3 dB
            if self.g_hold_left > 0:
                self.g_hold_left -= 1
            else:
                self.g_open = False
        floor = 10 ** (-self.gate_range / 20.0)
        target = 1.0 if self.g_open else floor
        if target > self.g_gain:
            self.g_gain = target
        else:
            rel = max(5.0, self.gate_release) / 1000.0
            self.g_gain += (target - self.g_gain) * (1.0 - np.exp(-self.hop / (self.sr * rel)))
        self.g_queue.append(self.g_gain)

    def _gate_apply(self, out):
        # wyjscie STFT jest opoznione o g_lookahead blokow -> bramka "widzi przyszlosc"
        # i otwiera sie zanim dzwiek gry do niej dojdzie (nie ucina poczatkow).
        g = max(self.g_queue)
        ramp = np.linspace(self.g_applied, g, len(out), dtype=np.float32)
        self.g_applied = g
        return out * ramp[:, None]

    @property
    def gate_is_open(self):
        return self.g_applied > 0.5

    def _process_hop(self, x):
        self.in_buf[:-self.hop] = self.in_buf[self.hop:]
        self.in_buf[-self.hop:] = x
        X = np.fft.rfft(self.in_buf * self.win2, axis=0)
        P = (X.real ** 2 + X.imag ** 2).mean(axis=1)

        self._track(P)
        if self.learn_left > 0:
            self.learn_frames.append(P.copy())
            self.learn_n += 1
            self.learn_left -= 1
            if self.learn_left == 0:
                trk = self._trk()
                self.learn_trk = None if trk is None else trk.copy()
                self.learn_status = "pending"
        self._update_k()

        self._gate_detect(x)
        N = self.noise_estimate()
        G = None
        if self.enabled and self.denoise and N is not None:
            G = self._gain(P, N)
        else:
            self.prev_snr = None
        if self.enabled and self.notch and self.profile is not None and self.tonal.any():
            if G is None:
                G = np.ones(self.nb, np.float32)
            G = G.copy()
            G[self.tonal] = min(10 ** (-self.floor_db / 20.0), 0.1) * 0.3
        if G is not None:
            X *= G[:, None]
        else:
            G = np.ones(self.nb, np.float32)
        self.disp = (P, N if self.denoise else None, G)

        y = np.fft.irfft(X, n=self.n, axis=0).astype(np.float32) * (self.win2 * self.ola_gain)
        self.ola += y
        out = self.ola[:self.hop].copy()
        self.ola[:-self.hop] = self.ola[self.hop:]
        self.ola[-self.hop:] = 0
        if self.enabled and self.gate_on:
            out = self._gate_apply(out)
        else:
            self.g_applied = 1.0
        return out

    def process(self, x):
        if self.highpass and self.enabled:
            x, self.zi = sosfilt(self.sos, x, axis=0, zi=self.zi)
            x = x.astype(np.float32)
        if len(self.pending):
            x = np.concatenate([self.pending, x])
        outs = []
        pos = 0
        while len(x) - pos >= self.hop:
            outs.append(self._process_hop(x[pos:pos + self.hop]))
            pos += self.hop
        self.pending = x[pos:].copy()
        if not outs:
            return np.zeros((0, self.nch), np.float32)
        return outs[0] if len(outs) == 1 else np.concatenate(outs)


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
class Engine:
    def __init__(self):
        self.params = dict(enabled=True, strength=1.0, floor_db=15.0, adaptive=True,
                           notch=True, highpass=True, denoise=False, gate_on=True, gate_thr=-50.0,
                           gate_range=40.0, gate_hold=120.0, gate_release=250.0, volume_pct=100.0)
        self.latency_blocks = LATENCY_MODES["Normalne"]
        self.profile_store = None
        self.dn = None
        self.sin = None
        self.sout = None
        self.ring = None
        self.sr = 0
        self.outch = 2
        self.recorder = None
        self.reset_stats()

    def reset_stats(self):
        self.peak_in = 0.0
        self.peak_out = 0.0
        self.lim = 1.0
        self.primed = False
        self.underruns = 0
        self.overflows = 0
        self.error = None

    @property
    def running(self):
        return self.sin is not None

    def set_param(self, k, v):
        self.params[k] = v
        if self.dn is not None and k in DN_PARAMS:
            setattr(self.dn, k, v)

    def start(self, in_idx, out_idx):
        self.stop()
        self.reset_stats()
        din = sd.query_devices(in_idx)
        wasapi_in = "WASAPI" in hostapi_name(din)
        sr = 48000 if wasapi_in else int(din["default_samplerate"])
        inch = max(1, min(2, int(din["max_input_channels"])))
        dn = Denoiser(sr)
        for k in DN_PARAMS:
            setattr(dn, k, self.params[k])
        ps = self.profile_store
        if ps and ps.get("sr") == sr and ps.get("nfft") == NFFT:
            dn.load_profile(ps)
        self.dn = dn
        self.sr = sr
        self.ring = Ring(sr * 2, 2)
        self.target = int(self.latency_blocks * 512)
        self.max_fill = self.target + 4 * 512

        sin = sd.InputStream(
            device=in_idx, samplerate=sr, channels=inch, dtype="float32", blocksize=HOP,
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
        lat = NFFT + (self.target if self.sout is not None else 0)
        ms = lat / self.sr * 1000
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
            if status.input_overflow:
                self.overflows += 1
            x = indata
            if x.shape[1] == 1:
                x = np.repeat(x, 2, axis=1)
            elif x.shape[1] > 2:
                x = x[:, :2]
            x = np.ascontiguousarray(x, dtype=np.float32)
            if len(x):
                self.peak_in = max(self.peak_in, float(np.abs(x).max()))
            y = self.dn.process(x)
            if not len(y):
                return
            rec = self.recorder
            if rec is not None:
                rec.write(y)
            y = y * (self.params["volume_pct"] / 100.0)
            # limiter (zeby nie przesterowac przy podglosnieniu)
            peak = float(np.abs(y).max())
            tgt = 1.0 if peak <= 0.97 else 0.97 / peak
            new = tgt if tgt < self.lim else self.lim + (tgt - self.lim) * 0.05
            y *= np.linspace(self.lim, new, len(y), dtype=np.float32)[:, None]
            self.lim = new
            np.clip(y, -1.0, 1.0, out=y)
            self.peak_out = max(self.peak_out, float(np.abs(y).max()))
            if self.sout is not None:
                self.ring.write(y)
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
    "czysty dźwięk z AUX": "clean sound from AUX",
    "●  Zatrzymane": "●  Stopped",
    "Czysty dźwięk z AUX – filtr szumów i pisków": "Clean sound from AUX – hiss & whine filter",
    "Wygląd": "Appearance",
    "Urządzenia": "Devices",
    "Wybór jest zapamiętywany – przy każdym uruchomieniu to samo urządzenie.":
        "Your choice is remembered – the same device every time you start.",
    "Wejście (konsola / AUX)": "Input (console / AUX)",
    "Odsłuch (gdzie ma grać)": "Monitoring (where to play)",
    "Opóźnienie bufora": "Buffer latency",
    "Pokaż wszystkie sterowniki": "Show all drivers",
    "Startuj od razu po uruchomieniu programu": "Start audio as soon as the app opens",
    "▶  Start": "▶  Start",
    "■  Stop": "■  Stop",
    "Odśwież listę": "Refresh list",
    "Odsłuch i nagrywanie": "Monitoring & recording",
    "Głośność działa za filtrem – nie zmienia jego pracy.": "Volume is applied after the filter – it doesn't change how it works.",
    "Głośność odsłuchu": "Monitoring volume",
    "100% = oryginalna głośność, 200% = dwa razy głośniej.": "100% = original volume, 200% = twice as loud.",
    "●  Nagrywaj do WAV": "●  Record to WAV",
    "■  Zatrzymaj nagrywanie": "■  Stop recording",
    "Folder nagrań": "Recordings folder",
    "Filtr szumów": "Noise filter",
    "Wycisz konsolę i naucz program, jak brzmi sam szum.": "Mute the console and teach the app what the noise alone sounds like.",
    "Naucz się szumu": "Learn noise",
    "Usuń profil": "Clear profile",
    "Czas nauki": "Learning time",
    "Łap też zakłócenia (ruszaj myszką podczas nauki)": "Also catch interference (move the mouse while learning)",
    "Filtr włączony (odznacz, żeby porównać)": "Filter on (turn off to compare)",
    "Siła filtra": "Filter strength",
    "Więcej = mocniej usuwa szum, ale może zmienić brzmienie.": "More = removes more noise, but may change the sound.",
    "Maks. wyciszenie szumu": "Max noise reduction",
    "Mniej = naturalniej, więcej = ciszej w przerwach.": "Less = more natural, more = quieter in pauses.",
    "Wycinaj piski": "Remove whine",
    "Usuń dudnienie (poniżej 40 Hz)": "Remove rumble (below 40 Hz)",
    "Dopasuj do zmian głośności": "Follow volume changes",
    "Bramka ciszy (wycisza resztki, gdy nic nie gra)": "Silence gate (mutes leftovers when nothing plays)",
    "Podgląd": "Preview",
    "wejście": "input",
    "szacowany szum": "estimated noise",
    "po filtrze": "filtered",
    "WEJ": "IN",
    "WYJ": "OUT",
    "(bez odsłuchu – tylko przechwytywanie)": "(no monitoring – capture only)",
    "Nie znaleziono zapamiętanego wejścia: {}": "Saved input not found: {}",
    "Wybierz urządzenie wejściowe (konsolę).": "Choose an input device (your console).",
    "Błąd uruchomienia: {}": "Start error: {}",
    "Nie udało się uruchomić audio:\n\n{}\n\nSpróbuj zaznaczyć „Pokaż wszystkie sterowniki” i wybrać to samo urządzenie z innym sterownikiem.":
        "Couldn't start audio:\n\n{}\n\nTry turning on “Show all drivers” and pick the same device with a different driver.",
    "Najpierw kliknij Start.": "Click Start first.",
    "Wycisz dźwięk w konsoli (np. pauza w menu bez muzyki albo głośność gry na 0), tak żeby leciał sam szum i piski.\n\n":
        "Mute the console (e.g. pause in a menu without music, or game volume at 0) so only the hiss and whine are left.\n\n",
    "PODCZAS NAUKI rób to, co zwykle wywołuje szumy: ruszaj myszką, klikaj, przewijaj, pisz na klawiaturze. Program zapamięta te zakłócenia i będzie je wycinał.\n\n":
        "WHILE LEARNING, do what usually causes the noise: move the mouse, click, scroll, type. The app will remember this interference and remove it.\n\n",
    "Po kliknięciu OK program będzie słuchał przez {} s.": "After you click OK the app will listen for {} s.",
    "Profil szumu aktywny  •  wykryte piski: {}": "Noise profile active  •  whines found: {}",
    "  •  szum względem profilu: {} dB": "  •  noise vs profile: {} dB",
    "Zapisany profil jest z innego urządzenia – naucz szumu ponownie.": "The saved profile is from another device – learn the noise again.",
    "Zapamiętany profil szumu – zostanie użyty po starcie.": "Saved noise profile – it will be used after Start.",
    "Brak profilu – filtr działa automatycznie. Dla najlepszego efektu kliknij „Naucz się szumu”.":
        "No profile – the filter runs automatically. For best results click “Learn noise”.",
    "Zapisano: {}": "Saved: {}",
    "Nagrywanie: {}": "Recording: {}",
    "Wejście było całkowicie ciche (cyfrowa cisza) – nie ma czego się uczyć.\nSprawdź, czy wybrane jest dobre urządzenie.":
        "The input was completely silent (digital silence) – nothing to learn.\nCheck that the right device is selected.",
    "●  Działa": "●  Running",
    "opóźnienie": "latency",
    "przerwy": "dropouts",
    "błąd": "error",
    "Urządzenie się rozłączyło – próbuję wznowić…": "Device disconnected – trying to reconnect…",
    "Tryb": "Mode",
    "Systemowy przełącza się razem z Windowsem.": "System follows your Windows setting.",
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
    "Czerwony": "Red", "Pomarańczowy": "Orange", "Żółty": "Yellow", "Zielony": "Green",
    "Turkusowy": "Teal", "Błękitny": "Sky", "Niebieski": "Blue", "Indygo": "Indigo",
    "Fioletowy": "Purple", "Różowy": "Pink", "Domyślny": "Default", "Grafit": "Graphite",
    "Czarno-biały": "Black & white",
    "Niskie": "Low", "Normalne": "Normal", "Bezpieczne": "Safe",
    "Bramka szumów": "Noise gate",
    "Wycina dźwięk tylko w ciszy – nie rusza dźwięku gry. Bez nauki.":
        "Cuts sound only in silence – game sound stays untouched. No learning.",
    "Bramka włączona": "Gate on",
    "Pasek = poziom wejścia, linia = próg. Kliknij albo przeciągnij, żeby ustawić próg.":
        "Bar = input level, line = threshold. Click or drag to set the threshold.",
    "Ustaw próg automatycznie": "Set threshold automatically",
    "(2 s ciszy w konsoli)": "(2 s of silence on the console)",
    "Próg": "Threshold",
    "Poniżej progu = cisza i dźwięk jest wycinany. Ustaw tuż nad szumem.":
        "Below the threshold = silence, the sound is cut. Set it just above the noise.",
    "Wyciszenie": "Reduction",
    "całkowite": "full",
    "Przytrzymanie": "Hold",
    "Zamykanie": "Release",
    "Dłużej = łagodniejsze wyciszanie końcówek dźwięku.": "Longer = softer fade-out of sound tails.",
    "Redukcja szumu (z nauką)": "Noise reduction (learned)",
    "Usuwa stały syk także w trakcie gry. Mocne ustawienia mogą stłumić dźwięk gry.":
        "Removes steady hiss even while the game plays. Strong settings can muffle game sound.",
    "Redukcja szumu włączona": "Noise reduction on",
    "Wycinaj piski (po nauce szumu)": "Remove whine (after learning noise)",
    "Filtry włączone": "Filters on",
    "Mierzę szum… zostaw konsolę w ciszy": "Measuring noise… keep the console silent",
    "Próg ustawiony: {} dB": "Threshold set: {} dB",
    "bramka czeka na Start": "gate waits for Start",
    "bramka wyłączona": "gate off",
    "●  otwarta – gra": "●  open – playing",
    "●  zamknięta – cisza": "●  closed – silence",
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
                 border="#2c313d", text="#e8eaef", muted="#a0a7b4", spec_bg="#0b0d11",
                 grid="#1d212a", grid_text="#646b78", spec_in="#596070",
                 success="#34d399", warning="#fbbf24", danger="#f87171"),
    "light": dict(bg="#f2f3f7", surface="#ffffff", surface2="#eceef3", hover="#e1e4eb",
                  border="#d8dbe3", text="#151922", muted="#5a6170", spec_bg="#f8f9fb",
                  grid="#e6e8ee", grid_text="#8b919c", spec_in="#a3a9b5",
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
    T["accent_line"] = ensure_contrast(acc, T["spec_bg"], 3.0)
    T["danger_fg"] = readable_on(T["danger"])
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


class ThemeImages:
    """Rysowane (antyaliasowane) przelaczniki i uchwyty suwakow, przemalowywane przy zmianie motywu."""

    def __init__(self, scale):
        from PIL import Image, ImageDraw, ImageTk
        self.Image, self.ImageDraw, self.ImageTk = Image, ImageDraw, ImageTk
        s = scale
        self.sw_size = (int(round(52 * s)), int(round(24 * s)))   # przelacznik + odstep od tekstu
        self.sw_track = (int(round(42 * s)), int(round(24 * s)))
        self.tr_size = (int(round(40 * s)), int(round(22 * s)))
        self.sl_size = (int(round(20 * s)), int(round(22 * s)))
        self.s = s
        blank = lambda size: ImageTk.PhotoImage(Image.new("RGBA", size, (0, 0, 0, 0)))
        self.img = {k: blank(self.sw_size) for k in ("off", "off_h", "on", "on_h")}
        self.img.update({"trough": blank(self.tr_size)})
        self.img.update({k: blank(self.sl_size) for k in ("knob", "knob_h")})

    def _canvas(self, size, ss=4):
        im = self.Image.new("RGBA", (size[0] * ss, size[1] * ss), (0, 0, 0, 0))
        return im, self.ImageDraw.Draw(im), ss

    def _done(self, im, size):
        return im.resize(size, self.Image.LANCZOS)

    def _switch(self, track, knob, border=None):
        im, d, ss = self._canvas(self.sw_size)
        tw, th = self.sw_track[0] * ss, self.sw_track[1] * ss
        d.rounded_rectangle((0, 0, tw - 1, th - 1), radius=th // 2, fill=track,
                            outline=border, width=max(1, int(self.s * ss)) if border else 0)
        on = knob[1]
        r = th // 2 - int(4 * self.s * ss)
        cx = tw - th // 2 if on else th // 2
        d.ellipse((cx - r, th // 2 - r, cx + r, th // 2 + r), fill=knob[0])
        return self._done(im, self.sw_size)

    def paint(self, T):
        m = T["mode"] == "dark"
        off_track = T["surface2"]
        off_knob = T["muted"]
        self.img["off"].paste(self._switch(off_track, (off_knob, False), T["border"]))
        self.img["off_h"].paste(self._switch(T["hover"], (T["text"], False), T["muted"]))
        knob = "#ffffff" if contrast("#ffffff", T["accent"]) >= 1.6 else "#111318"
        self.img["on"].paste(self._switch(T["accent"], (knob, True)))
        self.img["on_h"].paste(self._switch(T["accent_hover"], (knob, True)))
        # tor suwaka
        im, d, ss = self._canvas(self.tr_size)
        h = int(6 * self.s * ss)
        cy = self.tr_size[1] * ss // 2
        d.rounded_rectangle((0, cy - h // 2, self.tr_size[0] * ss - 1, cy + h // 2), radius=h // 2,
                            fill=T["surface2"] if m else T["hover"])
        self.img["trough"].paste(self._done(im, self.tr_size))
        # uchwyt suwaka
        for key, col in (("knob", T["accent"]), ("knob_h", T["accent_hover"])):
            im, d, ss = self._canvas(self.sl_size)
            w, hh = self.sl_size[0] * ss, self.sl_size[1] * ss
            r = w // 2 - 1
            ring = int(3 * self.s * ss)
            d.ellipse((w // 2 - r, hh // 2 - r, w // 2 + r, hh // 2 + r), fill=T["surface"])
            d.ellipse((w // 2 - r + ring, hh // 2 - r + ring, w // 2 + r - ring, hh // 2 + r - ring), fill=col)
            self.img[key].paste(self._done(im, self.sl_size))

    def install(self, style):
        i = self.img
        style.element_create("Checkbutton.indicator", "image", i["off"],
                             ("selected", "active", i["on_h"]), ("selected", i["on"]),
                             ("active", i["off_h"]), sticky="w")
        style.element_create("Horizontal.Scale.trough", "image", i["trough"],
                             border=(int(10 * self.s), 0), sticky="ew")
        style.element_create("Horizontal.Scale.slider", "image", i["knob"],
                             ("active", i["knob_h"]), ("pressed", i["knob_h"]), sticky="")


# --------------------------------------------------------------------------- GUI
ICON_DIR = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
F_BODY = ("Segoe UI", 10)
F_SMALL = ("Segoe UI", 9)
F_TITLE = ("Segoe UI Semibold", 17)
F_H = ("Segoe UI Semibold", 12)
F_BTN = ("Segoe UI Semibold", 10)
F_VALUE = ("Segoe UI Semibold", 10)


class App:
    def __init__(self, root):
        self.root = root
        self.cfg = load_config()
        self.engine = Engine()
        self.engine.profile_store = self.cfg.get("noise_profile")
        self.in_list = []   # [(idx, label)]
        self.out_list = []
        self._save_job = None
        self._learning = False
        self._last_health = time.time()
        self._last_sys_check = time.time()
        self._last_level_save = time.time()
        self._gate_measuring = False
        self._glvl = -90.0
        self._want_running = False
        self._meter = [-90.0, -90.0]
        self._spec_cache = None
        self._roles = {}          # widget -> rola koloru (success/warning/...)
        self._settings = None     # okno "Wyglad"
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
        self._build()
        self._load_params_from_cfg()
        self.refresh_devices(select_saved=True)
        self.apply_theme()
        if not self.engine.running:
            self.set_text(self.lbl_status, tr("●  Zatrzymane"), "muted")
        self._update_profile_label()
        self._fit_window()
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        root.after(40, self.tick)
        if self.cfg.get("autostart", True) and self.cfg.get("input"):
            root.after(300, lambda: self.start(auto=True))

    def _fit_window(self):
        root = self.root
        root.update_idletasks()
        rw, rh = root.winfo_reqwidth(), root.winfo_reqheight()
        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        W = min(max(rw, int(1000 * self.scale)), sw - 60)
        H = min(rh + int(10 * self.scale), sh - int(90 * self.scale))
        root.geometry(f"{W}x{H}+{max(0, (sw - W) // 2)}+{max(0, (sh - H) // 2 - int(20 * self.scale))}")
        root.minsize(min(rw, W), min(int(rh * 0.8), H))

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
        st.configure("Card.TFrame", background=T["surface"], bordercolor=T["border"],
                     relief="solid", borderwidth=1)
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

        def btn(name, bg, fg, hover, border=None):
            st.configure(name, background=bg, foreground=fg, bordercolor=border or bg, lightcolor=bg,
                         darkcolor=bg, focuscolor=fg, padding=(16, 9), relief="flat", font=F_BTN,
                         focusthickness=1)
            st.map(name, background=[("disabled", T["surface2"]), ("pressed", hover), ("active", hover)],
                   foreground=[("disabled", T["muted"])],
                   lightcolor=[("active", hover)], darkcolor=[("active", hover)],
                   bordercolor=[("focus", T["accent"])])
        btn("TButton", T["surface2"], T["text"], T["hover"], T["border"])
        btn("Accent.TButton", T["accent"], T["accent_fg"], T["accent_hover"])
        btn("Danger.TButton", T["danger"], T["danger_fg"], _mix(T["danger"], T["bg"], 0.2))
        btn("Small.TButton", T["surface2"], T["text"], T["hover"], T["border"])
        st.configure("Small.TButton", padding=(12, 5), font=F_SMALL)

        st.configure("TCheckbutton", background=T["surface"], foreground=T["text"],
                     indicatorbackground=T["surface2"], indicatorforeground=T["accent_fg"],
                     indicatormargin=(0, 0, 10, 0), focuscolor=T["accent"], padding=(0, 5),
                     upperbordercolor=T["border"], lowerbordercolor=T["border"])
        st.map("TCheckbutton", background=[("active", T["surface"])],
               indicatorbackground=[("selected", T["accent"]), ("active", T["hover"])],
               indicatorforeground=[("selected", T["accent_fg"])])

        st.configure("Hdr.TCheckbutton", background=T["bg"], foreground=T["text"], font=F_BTN)
        st.map("Hdr.TCheckbutton", background=[("active", T["bg"])])
        st.configure("Seg.Toolbutton", background=T["surface2"], foreground=T["text"], padding=(18, 9),
                     bordercolor=T["border"], lightcolor=T["surface2"], darkcolor=T["surface2"],
                     font=F_BTN, relief="flat", anchor="center")
        st.map("Seg.Toolbutton",
               background=[("selected", T["accent"]), ("active", T["hover"])],
               foreground=[("selected", T["accent_fg"])],
               lightcolor=[("selected", T["accent"])], darkcolor=[("selected", T["accent"])])

        st.configure("Horizontal.TScale", background=T["surface"], troughcolor=T["surface"],
                     bordercolor=T["surface"], lightcolor=T["surface"], darkcolor=T["surface"])
        st.map("Horizontal.TScale", background=[("active", T["surface"])])
        st.configure("Horizontal.TProgressbar", background=T["accent"], troughcolor=T["surface2"],
                     bordercolor=T["surface2"], lightcolor=T["accent"], darkcolor=T["accent"], thickness=6)
        st.configure("TCombobox", fieldbackground=T["surface2"], background=T["surface2"],
                     foreground=T["text"], arrowcolor=T["text"], bordercolor=T["border"],
                     lightcolor=T["surface2"], darkcolor=T["surface2"], padding=(8, 6), arrowsize=14)
        st.map("TCombobox",
               fieldbackground=[("readonly", T["surface2"])], foreground=[("readonly", T["text"])],
               selectbackground=[("readonly", T["surface2"])], selectforeground=[("readonly", T["text"])],
               bordercolor=[("focus", T["accent"]), ("hover", T["muted"])],
               background=[("active", T["hover"])])
        for w in (self.root,):
            w.option_add("*TCombobox*Listbox.background", T["surface"])
            w.option_add("*TCombobox*Listbox.foreground", T["text"])
            w.option_add("*TCombobox*Listbox.selectBackground", T["accent"])
            w.option_add("*TCombobox*Listbox.selectForeground", T["accent_fg"])
            w.option_add("*TCombobox*Listbox.font", F_BODY)
        for cb in (self.cb_in, self.cb_out, self.cb_lat, self.cb_learn):
            try:
                pd = cb.tk.call("ttk::combobox::PopdownWindow", cb)
                cb.tk.call(f"{pd}.f.l", "configure", "-background", T["surface"], "-foreground", T["text"],
                           "-selectbackground", T["accent"], "-selectforeground", T["accent_fg"])
            except Exception:
                pass

        self.root.configure(bg=T["bg"])
        if self.icon_lbl is not None:
            self.icon_lbl.configure(bg=T["bg"])
        self.meter.configure(bg=T["surface"])
        self.gmeter.configure(bg=T["surface"])
        self.spec.configure(bg=T["spec_bg"], highlightbackground=T["border"])
        for dot, key in self.legend_dots:
            dot.configure(bg=T["surface"], fg=T[key])
        self.spec.itemconfigure(self.l_in, fill=T["spec_in"])
        self.spec.itemconfigure(self.l_noise, fill=T["danger"])
        self.spec.itemconfigure(self.l_out, fill=T["accent_line"])
        self._spec_cache = None
        self._draw_grid()
        for w in list(self._roles):
            try:
                self.set_text(w)
            except tk.TclError:
                self._roles.pop(w, None)
        style_titlebar(self.root, T)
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

    def _slider(self, parent, row, label, var, frm, to, fmt, cmd, hint=None):
        top = ttk.Frame(parent, style="Inner.TFrame")
        top.grid(row=row, column=0, columnspan=3, sticky="ew", pady=(10, 2))
        ttk.Label(top, text=label, style="Card.TLabel").pack(side="left")
        val = ttk.Label(top, text="", style="Value.TLabel")
        val.pack(side="right")

        def on(_=None):
            val.configure(text=fmt(var.get()))
            cmd()
        ttk.Scale(parent, from_=frm, to=to, variable=var, orient="horizontal", command=on).grid(
            row=row + 1, column=0, columnspan=3, sticky="ew")
        if hint:
            ttk.Label(parent, text=hint, style="Hint.TLabel").grid(row=row + 2, column=0, columnspan=3, sticky="w")
        val.configure(text=fmt(var.get()))
        return lambda: val.configure(text=fmt(var.get()))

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
        self._spec_cache = None
        self.root.title(f"{APP_NAME} - " + tr("czysty dźwięk z AUX"))
        self._build()
        self._load_params_from_cfg()
        self.refresh_devices(select_saved=True)
        self.apply_theme()
        if self.engine.running:
            self.btn_start.configure(text=tr("■  Stop"), style="Danger.TButton")
            if self.engine.recorder is not None:
                self.btn_rec.configure(text=tr("■  Zatrzymaj nagrywanie"), style="Danger.TButton")
        else:
            self.set_text(self.lbl_status, tr("●  Zatrzymane"), "muted")
        self._update_profile_label()
        self.save_now()
        if had_settings:
            self.open_settings()

    def _build(self):
        self.outer = outer = ttk.Frame(self.root, padding=(20, 16, 20, 20))
        outer.pack(fill="both", expand=True)

        # --- naglowek
        hdr = ttk.Frame(outer)
        hdr.pack(fill="x", pady=(0, 16))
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
                        command=self.apply_params).pack(side="right", padx=(0, 16))
        self.lbl_status = ttk.Label(hdr, text="", style="Pill.TLabel", wraplength=int(460 * self.scale))
        self.lbl_status.pack(side="right", padx=(0, 12))

        # --- siatka kart
        body = ttk.Frame(outer)
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=1, uniform="col")
        body.columnconfigure(1, weight=1, uniform="col")
        body.rowconfigure(0, weight=1)
        left = ttk.Frame(body)
        left.grid(row=0, column=0, rowspan=2, sticky="nsew", padx=(0, 8))
        right = ttk.Frame(body)
        right.grid(row=0, column=1, rowspan=2, sticky="nsew", padx=(8, 0))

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
        self.btn_start = ttk.Button(row, text=tr("▶  Start"), style="Accent.TButton", command=self.toggle)
        self.btn_start.pack(side="left")
        ttk.Button(row, text=tr("Odśwież listę"), command=lambda: self.refresh_devices(select_saved=False)).pack(
            side="left", padx=10)

        # --- odsluch i nagrywanie
        p = self._card(left, tr("Odsłuch i nagrywanie"), tr("Głośność działa za filtrem – nie zmienia jego pracy."))
        p.pack(fill="x")
        self.var_strength = tk.DoubleVar(value=1.0)
        self.var_floor = tk.DoubleVar(value=15.0)
        self.var_volume = tk.DoubleVar(value=100.0)
        self._sl = [self._slider(p, 2, tr("Głośność odsłuchu"), self.var_volume, 0.0, 400.0,
                                 lambda v: f"{round(v / 5) * 5:.0f}%", self.apply_params,
                                 tr("100% = oryginalna głośność, 200% = dwa razy głośniej."))]
        pr = ttk.Frame(p, style="Inner.TFrame")
        pr.grid(row=5, column=0, columnspan=3, sticky="w", pady=(8, 0))
        for pct in (50, 100, 150, 200, 300):
            ttk.Button(pr, text=f"{pct}%", style="Small.TButton",
                       command=lambda v=pct: self.set_volume(v)).pack(side="left", padx=(0, 6))
        r = ttk.Frame(p, style="Inner.TFrame")
        r.grid(row=6, column=0, columnspan=3, sticky="ew", pady=(14, 0))
        self.btn_rec = ttk.Button(r, text=tr("●  Nagrywaj do WAV"), command=self.toggle_rec)
        self.btn_rec.pack(side="left")
        ttk.Button(r, text=tr("Folder nagrań"), command=self.open_rec_dir).pack(side="left", padx=10)
        self.lbl_rec = ttk.Label(p, text="", style="Hint.TLabel")
        self.lbl_rec.grid(row=7, column=0, columnspan=3, sticky="w", pady=(8, 0))

        # --- bramka szumow
        p = self._card(right, tr("Bramka szumów"),
                       tr("Wycina dźwięk tylko w ciszy – nie rusza dźwięku gry. Bez nauki."))
        p.pack(fill="x", pady=(0, 16))
        gtop = ttk.Frame(p, style="Inner.TFrame")
        gtop.grid(row=2, column=0, columnspan=3, sticky="ew")
        self.var_gate_on = tk.BooleanVar(value=True)
        ttk.Checkbutton(gtop, text=tr("Bramka włączona"), variable=self.var_gate_on,
                        command=self.apply_params).pack(side="left")
        self.lbl_gate = ttk.Label(gtop, text="", style="Card.TLabel")
        self.lbl_gate.pack(side="right")
        self.gmeter = tk.Canvas(p, height=int(30 * self.scale), highlightthickness=0, bd=0, cursor="sb_h_double_arrow")
        self.gmeter.grid(row=3, column=0, columnspan=3, sticky="ew", pady=(10, 2))
        self.gmeter.bind("<Button-1>", self._gmeter_click)
        self.gmeter.bind("<B1-Motion>", self._gmeter_click)
        ttk.Label(p, text=tr("Pasek = poziom wejścia, linia = próg. Kliknij albo przeciągnij, żeby ustawić próg."),
                  style="Hint.TLabel").grid(row=4, column=0, columnspan=3, sticky="w")
        arow = ttk.Frame(p, style="Inner.TFrame")
        arow.grid(row=5, column=0, columnspan=3, sticky="w", pady=(10, 0))
        self.btn_gauto = ttk.Button(arow, text=tr("Ustaw próg automatycznie"), command=self.gate_auto)
        self.btn_gauto.pack(side="left")
        self.lbl_gauto = ttk.Label(arow, text=tr("(2 s ciszy w konsoli)"), style="Hint.TLabel")
        self.lbl_gauto.pack(side="left", padx=10)
        self.var_gthr = tk.DoubleVar(value=-50.0)
        self.var_grange = tk.DoubleVar(value=40.0)
        self.var_ghold = tk.DoubleVar(value=120.0)
        self.var_grel = tk.DoubleVar(value=250.0)
        self._sl_gthr = self._slider(p, 6, tr("Próg"), self.var_gthr, -90.0, -10.0, lambda v: f"{v:.0f} dB",
                                     self.apply_params, tr("Poniżej progu = cisza i dźwięk jest wycinany. Ustaw tuż nad szumem."))
        self._sl += [
            self._sl_gthr,
            self._slider(p, 9, tr("Wyciszenie"), self.var_grange, 6.0, 80.0,
                         lambda v: tr("całkowite") if v >= 79.5 else f"{v:.0f} dB", self.apply_params),
            self._slider(p, 11, tr("Przytrzymanie"), self.var_ghold, 0.0, 1000.0, lambda v: f"{v:.0f} ms",
                         self.apply_params),
            self._slider(p, 13, tr("Zamykanie"), self.var_grel, 20.0, 2000.0, lambda v: f"{v:.0f} ms",
                         self.apply_params),
        ]

        # --- redukcja szumu (z nauka)
        p = self._card(right, tr("Redukcja szumu (z nauką)"),
                       tr("Usuwa stały syk także w trakcie gry. Mocne ustawienia mogą stłumić dźwięk gry."))
        p.pack(fill="both", expand=True)
        self.var_denoise = tk.BooleanVar(value=False)
        ttk.Checkbutton(p, text=tr("Redukcja szumu włączona"), variable=self.var_denoise,
                        command=self._denoise_toggled).grid(row=2, column=0, columnspan=3, sticky="w")
        self.dn_body = body2 = ttk.Frame(p, style="Inner.TFrame")
        body2.grid(row=3, column=0, columnspan=3, sticky="ew", pady=(6, 0))
        body2.columnconfigure(0, weight=1)
        top = ttk.Frame(body2, style="Inner.TFrame")
        top.grid(row=0, column=0, columnspan=3, sticky="ew", pady=(4, 0))
        brow = ttk.Frame(top, style="Inner.TFrame")
        brow.pack(fill="x")
        self.btn_learn = ttk.Button(brow, text=tr("Naucz się szumu"), style="Accent.TButton", command=self.learn)
        self.btn_learn.pack(side="left")
        ttk.Button(brow, text=tr("Usuń profil"), command=self.clear_profile).pack(side="left", padx=10)
        ttk.Label(brow, text=tr("Czas nauki"), style="Field.TLabel").pack(side="left", padx=(8, 6))
        self.cb_learn = ttk.Combobox(brow, state="readonly", values=LEARN_CHOICES, width=6)
        self.cb_learn.set(self.cfg.get("learn_time", "10 s"))
        self.cb_learn.pack(side="left")
        self.cb_learn.bind("<<ComboboxSelected>>", lambda e: self.schedule_save())
        self.var_bursts = tk.BooleanVar(value=self.cfg.get("learn_bursts", False))
        ttk.Checkbutton(top, text=tr("Łap też zakłócenia (ruszaj myszką podczas nauki)"), variable=self.var_bursts,
                        command=self.schedule_save).pack(anchor="w", pady=(10, 0))
        self.pb_learn = ttk.Progressbar(body2, maximum=100, mode="determinate")
        self.pb_learn.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(12, 6))
        self.lbl_profile = ttk.Label(body2, text="", style="Hint.TLabel", wraplength=440, justify="left")
        self.lbl_profile.grid(row=2, column=0, columnspan=3, sticky="w")
        p.wrap.append(self.lbl_profile)
        self._sl += [
            self._slider(body2, 3, tr("Siła filtra"), self.var_strength, 0.5, 3.0, lambda v: f"{v:.1f}×",
                         self.apply_params),
            self._slider(body2, 6, tr("Maks. wyciszenie szumu"), self.var_floor, 3.0, 40.0, lambda v: f"{v:.0f} dB",
                         self.apply_params),
        ]
        self.var_adapt = tk.BooleanVar(value=True)
        ttk.Checkbutton(body2, text=tr("Dopasuj do zmian głośności"), variable=self.var_adapt,
                        command=self.apply_params).grid(row=9, column=0, columnspan=3, sticky="w", pady=(10, 0))
        chk = ttk.Frame(p, style="Inner.TFrame")
        chk.grid(row=4, column=0, columnspan=3, sticky="w", pady=(12, 0))
        self.var_notch = tk.BooleanVar(value=True)
        self.var_hp = tk.BooleanVar(value=True)
        ttk.Checkbutton(chk, text=tr("Usuń dudnienie (poniżej 40 Hz)"), variable=self.var_hp,
                        command=self.apply_params).pack(anchor="w")
        ttk.Checkbutton(chk, text=tr("Wycinaj piski (po nauce szumu)"), variable=self.var_notch,
                        command=self.apply_params).pack(anchor="w")

        # --- podglad
        p = self._card(left, tr("Podgląd"))
        p.pack(fill="both", expand=True, pady=(16, 0))
        p.rowconfigure(3, weight=1)
        self.meter = tk.Canvas(p, height=int(48 * self.scale), highlightthickness=0, bd=0)
        self.meter.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(10, 0))
        self.spec = tk.Canvas(p, height=int(120 * self.scale), highlightthickness=1, bd=0)
        self.spec.grid(row=3, column=0, columnspan=3, sticky="nsew", pady=(10, 0))
        lg = ttk.Frame(p, style="Inner.TFrame")
        lg.grid(row=4, column=0, columnspan=3, sticky="w", pady=(8, 0))
        self.legend_dots = []
        for key, text in (("spec_in", tr("wejście")), ("danger", tr("szacowany szum")), ("accent_line", tr("po filtrze"))):
            d = tk.Label(lg, text="●", font=F_BODY, bd=0)
            d.pack(side="left")
            self.legend_dots.append((d, key))
            ttk.Label(lg, text=text, style="Hint.TLabel").pack(side="left", padx=(4, 16))
        self.spec.bind("<Configure>", lambda e: (setattr(self, "_spec_cache", None), self._draw_grid()))
        self.l_in = self.spec.create_line(0, 0, 0, 0)
        self.l_noise = self.spec.create_line(0, 0, 0, 0, width=1)
        self.l_out = self.spec.create_line(0, 0, 0, 0, width=2)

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
        self.var_enabled.set(c.get("enabled", True))
        self.var_strength.set(min(3.0, c.get("strength", 1.0)))
        self.var_floor.set(min(40.0, c.get("floor_db", 15.0)))
        self.var_denoise.set(c.get("denoise", False))
        self.var_gate_on.set(c.get("gate_on", True))
        self.var_gthr.set(c.get("gate_thr", -50.0))
        self.var_grange.set(c.get("gate_range", 40.0))
        self.var_ghold.set(c.get("gate_hold", 120.0))
        self.var_grel.set(c.get("gate_release", 250.0))
        self.var_notch.set(c.get("notch", True))
        self.var_hp.set(c.get("highpass", True))
        self.var_adapt.set(c.get("adaptive", True))
        self._denoise_toggled(save=False)
        if "volume_pct" in c:
            vol = c["volume_pct"]
        else:  # przeniesienie starego ustawienia w dB
            vol = 100.0 * 10 ** (c.get("volume_db", 0.0) / 20.0)
        self.var_volume.set(max(0.0, min(400.0, vol)))
        lat = self.cfg.get("latency", "Normalne")
        self.cb_lat.current(list(LATENCY_MODES).index(lat) if lat in LATENCY_MODES else 1)
        for f in self._sl:
            f()
        self.apply_params(save=False)

    def _denoise_toggled(self, save=True):
        if self.var_denoise.get():
            self.dn_body.grid()
        else:
            self.dn_body.grid_remove()
        if save:
            self.apply_params()
            self._grow_if_needed()

    def _grow_if_needed(self):
        r = self.root
        r.update_idletasks()
        need, have = r.winfo_reqheight(), r.winfo_height()
        if need > have:
            h = min(need + int(10 * self.scale), r.winfo_screenheight() - int(90 * self.scale))
            r.geometry(f"{r.winfo_width()}x{h}")

    def _gmeter_x2db(self, x):
        w = max(10, self.gmeter.winfo_width())
        return max(-90.0, min(-10.0, -90.0 + 80.0 * x / w))

    def _gmeter_click(self, e):
        self.var_gthr.set(round(self._gmeter_x2db(e.x)))
        self._sl_gthr()
        self.apply_params()

    def gate_auto(self):
        dn = self.engine.dn
        if not self.engine.running or dn is None:
            messagebox.showinfo(APP_NAME, tr("Najpierw kliknij Start."))
            return
        dn.gate_start_measure(2.0)
        self._gate_measuring = True
        self.btn_gauto.state(["disabled"])
        self.set_text(self.lbl_gauto, tr("Mierzę szum… zostaw konsolę w ciszy"), "warning")

    def _lat_key(self):
        i = self.cb_lat.current()
        keys = list(LATENCY_MODES)
        return keys[i] if 0 <= i < len(keys) else "Normalne"

    def set_volume(self, pct):
        self.var_volume.set(pct)
        self._sl[0]()
        self.apply_params()

    def apply_params(self, save=True):
        e = self.engine
        e.set_param("enabled", bool(self.var_enabled.get()))
        e.set_param("strength", float(self.var_strength.get()))
        e.set_param("floor_db", float(self.var_floor.get()))
        e.set_param("notch", bool(self.var_notch.get()))
        e.set_param("highpass", bool(self.var_hp.get()))
        e.set_param("adaptive", bool(self.var_adapt.get()))
        e.set_param("denoise", bool(self.var_denoise.get()))
        e.set_param("gate_on", bool(self.var_gate_on.get()))
        e.set_param("gate_thr", float(round(self.var_gthr.get())))
        e.set_param("gate_range", float(round(self.var_grange.get())))
        e.set_param("gate_hold", float(round(self.var_ghold.get() / 10) * 10))
        e.set_param("gate_release", float(round(self.var_grel.get() / 10) * 10))
        e.set_param("volume_pct", float(round(self.var_volume.get() / 5) * 5))
        if save:
            self.schedule_save()

    def schedule_save(self):
        if self._save_job:
            self.root.after_cancel(self._save_job)
        self._save_job = self.root.after(600, self.save_now)

    def save_now(self):
        self._save_job = None
        p = self.engine.params
        self.cfg["params"] = {k: p[k] for k in p}
        self.cfg["autostart"] = bool(self.var_auto.get())
        self.cfg["show_all_apis"] = bool(self.var_all.get())
        self.cfg["latency"] = self._lat_key()
        self.cfg["learn_time"] = self.cb_learn.get() or "10 s"
        self.cfg["learn_bursts"] = bool(self.var_bursts.get())
        self.cfg["theme_mode"] = self.theme_mode
        self.cfg["lang"] = self.lang_mode
        self.cfg["accent"] = self.accent
        if self.engine.profile_store:
            self.cfg["noise_profile"] = self.engine.profile_store
        else:
            self.cfg.pop("noise_profile", None)
        save_config(self.cfg)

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
                self.set_text(self.lbl_status, tr("Nie znaleziono zapamiętanego wejścia: {}").format(saved_in["name"]), "warning")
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
        self._sync_profile_from_engine()
        try:
            self.engine.start(i, o)
        except Exception as ex:
            self.engine.stop()
            self._want_running = auto and self._want_running
            self.btn_start.configure(text=tr("▶  Start"), style="Accent.TButton")
            self.set_text(self.lbl_status, tr("Błąd uruchomienia: {}").format(ex), "danger")
            if not auto:
                messagebox.showerror(APP_NAME, tr("Nie udało się uruchomić audio:\n\n{}\n\nSpróbuj zaznaczyć „Pokaż wszystkie sterowniki” i wybrać to samo urządzenie z innym sterownikiem.").format(ex))
            return
        self._want_running = True
        self._remember_devices()
        self.btn_start.configure(text=tr("■  Stop"), style="Danger.TButton")
        self.btn_rec.configure(text=tr("●  Nagrywaj do WAV"), style="TButton")
        self._update_profile_label()

    def stop(self):
        self._want_running = False
        self._sync_profile_from_engine()
        self.engine.stop()
        self.btn_start.configure(text=tr("▶  Start"), style="Accent.TButton")
        self.btn_rec.configure(text=tr("●  Nagrywaj do WAV"), style="TButton")
        self.set_text(self.lbl_status, tr("●  Zatrzymane"), "muted")

    def _sync_profile_from_engine(self):
        dn = self.engine.dn
        if dn is not None and dn.profile is not None:
            self.engine.profile_store = dn.export_profile()

    # ------------------------------------------------------------------ profil szumu
    def learn(self):
        dn = self.engine.dn
        if not self.engine.running or dn is None:
            messagebox.showinfo(APP_NAME, tr("Najpierw kliknij Start."))
            return
        try:
            secs = float(self.cb_learn.get().split()[0])
        except Exception:
            secs = LEARN_SECONDS
        bursts = bool(self.var_bursts.get())
        msg = tr("Wycisz dźwięk w konsoli (np. pauza w menu bez muzyki albo głośność gry na 0), tak żeby leciał sam szum i piski.\n\n")
        if bursts:
            msg += tr("PODCZAS NAUKI rób to, co zwykle wywołuje szumy: ruszaj myszką, klikaj, przewijaj, pisz na klawiaturze. Program zapamięta te zakłócenia i będzie je wycinał.\n\n")
        msg += tr("Po kliknięciu OK program będzie słuchał przez {} s.").format(f"{secs:.0f}")
        if not messagebox.askokcancel(APP_NAME, msg):
            return
        dn.start_learning(secs, bursts)
        self._learning = True
        self.btn_learn.state(["disabled"])

    def clear_profile(self):
        if self.engine.dn is not None:
            self.engine.dn.clear_profile()
        self.engine.profile_store = None
        self.schedule_save()
        self._update_profile_label()

    def _update_profile_label(self):
        dn = self.engine.dn
        ps = self.engine.profile_store
        if dn is not None and dn.profile is not None:
            txt = tr("Profil szumu aktywny  •  wykryte piski: {}").format(self._count_tones(dn.tonal))
            if dn.adaptive and dn.k_ref:
                txt += tr("  •  szum względem profilu: {} dB").format(f"{dn.noise_shift_db():+.1f}")
            self.set_text(self.lbl_profile, txt, "success")
        elif ps and dn is not None and ps.get("sr") != dn.sr:
            self.set_text(self.lbl_profile, tr("Zapisany profil jest z innego urządzenia – naucz szumu ponownie."),
                          "warning")
        elif ps:
            self.set_text(self.lbl_profile, tr("Zapamiętany profil szumu – zostanie użyty po starcie."), "success")
        else:
            self.set_text(self.lbl_profile,
                          tr("Brak profilu – filtr działa automatycznie. Dla najlepszego efektu kliknij „Naucz się szumu”."),
                          "warning")

    @staticmethod
    def _count_tones(mask):
        m = np.asarray(mask, int)
        return int(((m[1:] - m[:-1]) == 1).sum() + (m[0] == 1 if len(m) else 0))

    # ------------------------------------------------------------------ nagrywanie
    def toggle_rec(self):
        if self.engine.recorder is not None:
            rec = self.engine.stop_recording()
            self.btn_rec.configure(text=tr("●  Nagrywaj do WAV"), style="TButton")
            if rec:
                self.set_text(self.lbl_rec, tr("Zapisano: {}").format(os.path.basename(rec.path)), "success")
            return
        if not self.engine.running:
            messagebox.showinfo(APP_NAME, tr("Najpierw kliknij Start."))
            return
        path = self.engine.start_recording()
        self.btn_rec.configure(text=tr("■  Zatrzymaj nagrywanie"), style="Danger.TButton")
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
        dn = e.dn
        pin, pout = e.peak_in, e.peak_out
        e.peak_in = e.peak_out = 0.0
        if not e.running:
            pin = pout = 0.0
        for k, p in enumerate((pin, pout)):
            db = 20 * np.log10(p) if p > 1e-6 else -90.0
            self._meter[k] = max(db, self._meter[k] - 1.5)
        self._draw_meters()

        now = time.time()
        if self.theme_mode == "system" and now - self._last_sys_check > 2:
            self._last_sys_check = now
            if ("light" if system_is_light() else "dark") != self.T["mode"]:
                self.set_theme()

        if e.running and dn is not None:
            if self._learning:
                if dn.learn_left > 0:
                    self.pb_learn["value"] = 100 * (1 - dn.learn_left / max(1, dn.learn_total))
                elif dn.learn_status == "pending":
                    self.root.config(cursor="watch")
                    self.root.update_idletasks()
                    dn.finish_learning()
                    self.root.config(cursor="")
                if dn.learn_left == 0 and dn.learn_status in ("ok", "silent"):
                    self._learning = False
                    self.pb_learn["value"] = 100 if dn.learn_status == "ok" else 0
                    self.btn_learn.state(["!disabled"])
                    if dn.learn_status == "ok":
                        e.profile_store = dn.export_profile()
                        self.save_now()
                    else:
                        messagebox.showwarning(APP_NAME, tr("Wejście było całkowicie ciche (cyfrowa cisza) – nie ma czego się uczyć.\nSprawdź, czy wybrane jest dobre urządzenie."))
            self._draw_spectrum(dn)
            if int(now * 4) % 2 == 0:
                self._update_profile_label()
            st = f"{tr('●  Działa')}  •  {e.sr} Hz  •  {tr('opóźnienie')} ~{e.latency_ms():.0f} ms"
            if e.underruns:
                st += f"  •  {tr('przerwy')}: {e.underruns}"
            if e.recorder is not None:
                st += f"  •  REC {e.recorder.frames / max(1, e.sr):.0f} s"
            role = "success"
            if e.error:
                st += f"  •  {tr('błąd')}: {e.error}"
                role = "danger"
            self.set_text(self.lbl_status, st, role)

        self._draw_gmeter()
        if self._gate_measuring and dn is not None and dn.gate_measure_left == 0:
            self._gate_measuring = False
            self.btn_gauto.state(["!disabled"])
            if dn.gate_auto is not None:
                self.var_gthr.set(round(dn.gate_auto))
                self._sl_gthr()
                self.apply_params()
                self.set_text(self.lbl_gauto, tr("Próg ustawiony: {} dB").format(f"{dn.gate_auto:.0f}"), "success")

        # co 30 s zapamietaj aktualny poziom szumu (gdy wyraznie sie zmienil)
        if e.running and dn is not None and now - self._last_level_save > 30:
            self._last_level_save = now
            ps = e.profile_store
            if dn.profile is not None and ps and abs(ps.get("logk", 0.0) - dn.logk) > 0.06:
                ps["logk"] = float(dn.logk)
                self.schedule_save()

        # auto-wznowienie po odlaczeniu urzadzenia
        if self._want_running and now - self._last_health > 3:
            self._last_health = now
            if not e.healthy():
                self.set_text(self.lbl_status, tr("Urządzenie się rozłączyło – próbuję wznowić…"), "warning")
                self._sync_profile_from_engine()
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
        dn = e.dn
        w, h = max(10, c.winfo_width()), max(10, c.winfo_height())
        lvl = dn.gate_lvl if (e.running and dn is not None) else -90.0
        self._glvl = max(lvl, self._glvl - 2.0)
        c.delete("all")
        y0, y1 = 4 * s, h - 4 * s
        c.create_rectangle(0, y0, w, y1, fill=T["surface2"], outline="")
        frac = (max(-90.0, min(-10.0, self._glvl)) + 90.0) / 80.0
        on = bool(self.var_gate_on.get()) and bool(self.var_enabled.get())
        is_open = (dn is not None and dn.gate_is_open) if on else True
        col = T["success"] if is_open else T["muted"]
        if frac > 0:
            c.create_rectangle(0, y0, w * frac, y1, fill=col, outline="")
        thr = self.var_gthr.get()
        x = (thr + 90.0) / 80.0 * w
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

    def _spec_geom(self, dn):
        key = (dn.sr, self.spec.winfo_width(), self.spec.winfo_height())
        if self._spec_cache and self._spec_cache[0] == key:
            return self._spec_cache[1]
        w, h = key[1], key[2]
        fmax = min(20000.0, dn.sr / 2)
        idx = np.unique(np.round(np.logspace(np.log10(30 / dn.sr * NFFT), np.log10(fmax / dn.sr * NFFT), 300)).astype(int))
        idx = idx[(idx > 0) & (idx < dn.nb)]
        f = dn.freqs[idx]
        xs = (np.log10(f) - np.log10(30)) / (np.log10(fmax) - np.log10(30)) * w
        geom = (idx, xs, w, h, fmax)
        self._spec_cache = (key, geom)
        self._draw_grid(geom)
        return geom

    def _draw_grid(self, geom=None):
        T = self.T
        c = self.spec
        c.delete("grid")
        w, h = c.winfo_width(), c.winfo_height()
        fmax = geom[4] if geom else 20000.0
        for f in (50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000):
            if f > fmax:
                continue
            x = (np.log10(f) - np.log10(30)) / (np.log10(fmax) - np.log10(30)) * w
            c.create_line(x, 0, x, h, fill=T["grid"], tags="grid")
            c.create_text(x + 3, h - 3, text=(f"{f // 1000}k" if f >= 1000 else str(f)), fill=T["grid_text"],
                          anchor="sw", font=("Segoe UI", 8), tags="grid")
        for db in (-20, -40, -60, -80, -100):
            y = -db / 120 * h
            c.create_line(0, y, w, y, fill=T["grid"], tags="grid")
            c.create_text(4, y - 1, text=f"{db} dB", fill=T["grid_text"], anchor="sw", font=("Segoe UI", 8),
                          tags="grid")
        c.tag_lower("grid")

    def _draw_spectrum(self, dn):
        d = dn.disp
        if d is None or self.spec.winfo_width() < 20:
            return
        P, N, G = d
        idx, xs, w, h, _ = self._spec_geom(dn)

        def pts(arr):
            db = 10 * np.log10(arr[idx] / dn.p_ref + 1e-20)
            ys = np.clip(-db / 120 * h, 0, h)
            return np.column_stack([xs, ys]).ravel().tolist()

        self.spec.coords(self.l_in, *pts(P))
        self.spec.coords(self.l_out, *pts(P * G.astype(np.float64) ** 2))
        if N is not None:
            self.spec.coords(self.l_noise, *pts(N))
        else:
            self.spec.coords(self.l_noise, 0, 0, 0, 0)

    def on_close(self):
        self._sync_profile_from_engine()
        self._want_running = False
        self.engine.stop()
        if self._save_job:
            self.root.after_cancel(self._save_job)
        self.save_now()
        self.root.destroy()


class SettingsWindow:
    """Okno 'Wyglad': tryb jasny/ciemny/systemowy + kolor akcentu (tecza, podstawowe, wlasny)."""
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
