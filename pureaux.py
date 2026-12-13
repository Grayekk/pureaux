# -*- coding: utf-8 -*-
"""
PureAux - odsluch dzwieku z konsoli (wejscie mikrofon / line-in / AUX) z filtrami.

Tor dzwieku (wszystko w dziedzinie czasu, bez dodatkowego opoznienia):
  1. Usuwanie pisku  - waskie filtry notch na czestotliwosciach wykrytych w ciszy.
  2. Usun dudnienie  - filtr gornoprzepustowy 40 Hz (opcjonalnie).
  3. Bramka szumow   - przepuszcza dzwiek tylko, gdy jego szczyt jest powyzej progu;
                       w ciszy wycisza szum. Dzwieku gry nie zmienia.
  4. Tryb nocny      - kompresor: ciche glosniej, wybuchy ciszej (opcjonalnie).
  5. Glosnosc + wycisz + limiter.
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
APP_VERSION = "1.3.0"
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
        return (not self.gate_on) or self.g > 0.5

    # ---- przetwarzanie (watek audio)
    def process(self, x):
        n = len(x)
        if self._cap is not None and self._cap_left > 0:
            self._cap.append(x.copy())
            self._cap_left -= n
        y = x
        nt = self._notch
        if self.notch_on and nt is not None:
            y, nt[1] = sosfilt(nt[0], y, axis=0, zi=nt[1])
        if self.highpass:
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

        # bramka: szybkie otwarcie (2 ms), przytrzymanie, plynne zamkniecie, histereza 6 dB
        thr = self.gate_thr
        if db > thr or (self.open and db > thr - 6.0):
            self.open = True
            self.hold = self.gate_hold / 1000.0 * self.sr
        else:
            self.hold -= n
            if self.hold <= 0:
                self.open = False
        if self.gate_on:
            floor = 0.0 if self.gate_range >= GATE_FULL - 0.5 else 10 ** (-self.gate_range / 20.0)
            tgt = 1.0 if self.open else floor
            k = self._att if tgt > self.g else 1 - np.exp(-1 / (max(5.0, self.gate_release) / 1000.0 * self.sr))
            ramp = tgt + (self.g - tgt) * np.power(1.0 - k, np.arange(1, n + 1, dtype=np.float32))
            self.g = float(ramp[-1])
            y = y * ramp[:, None].astype(np.float32)
        else:
            self.g = 1.0

        # tryb nocny: kompresor (prog -28 dB, 4:1, kolano 12 dB, +8 dB wyrownania)
        if self.night:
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
DEFAULT_PARAMS = dict(gate_on=True, gate_thr=-45.0, gate_hold=150.0, gate_release=80.0, gate_range=GATE_FULL,
                      notch_on=True, notches=[], night=False, highpass=False, volume_pct=100.0)
CHAIN_KEYS = ("gate_on", "gate_thr", "gate_hold", "gate_release", "gate_range", "notch_on", "night", "highpass")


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
            self.hist.append((float(np.abs(x).max()), float(np.abs(y).max())))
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
                 border="#2c313d", text="#e8eaef", muted="#a0a7b4", track="#262b36",
                 success="#34d399", warning="#fbbf24", danger="#f87171"),
    "light": dict(bg="#f2f3f7", surface="#ffffff", surface2="#eceef3", hover="#e1e4eb",
                  border="#d8dbe3", text="#151922", muted="#5a6170", track="#e4e7ee",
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
    T["accent_text2"] = ensure_contrast(acc, T["surface2"], 3.0)
    T["viz_fill"] = _mix(T["surface2"], acc, 0.30)
    T["viz_in"] = _mix(T["surface2"], T["muted"], 0.75)
    T["grid"] = _mix(T["surface2"], T["muted"], 0.18)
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
        self.sw_size = (int(round(46 * s)), int(round(26 * s)))
        self.sw_track = (int(round(46 * s)), int(round(26 * s)))
        self.tr_size = (int(round(40 * s)), int(round(22 * s)))
        self.sl_size = (int(round(22 * s)), int(round(22 * s)))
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
        self.img["off"].paste(self._switch(T["track"], T["muted"], False, T["border"]))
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
        for key, col in (("knob", "#ffffff"), ("knob_h", "#ffffff"), ("knob_d", T["border"])):
            im, d, ss = self._canvas(self.sl_size)
            w, hh = self.sl_size[0] * ss, self.sl_size[1] * ss
            r = w // 2 - 1
            ring = col if key != "knob_h" else T["accent_hover"]
            d.ellipse((w // 2 - r, hh // 2 - r, w // 2 + r, hh // 2 + r),
                      fill=T["accent"] if key != "knob_d" else T["border"])
            inner = int((5 if key == "knob_h" else 4) * self.s * ss)
            d.ellipse((w // 2 - r + inner, hh // 2 - r + inner, w // 2 + r - inner, hh // 2 + r - inner), fill=col)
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
        self._meter = [0.0, 0.0]
        self._gate_measuring = False
        self._whine_measuring = False
        self._drag_thr = False
        self._adv_open = False
        self._note_until = 0.0
        self._roles = {}          # widget -> rola koloru (success/warning/...)
        self._settings = None
        self.lang_mode = self.cfg.get("lang", "auto")
        set_lang(self.lang_mode)
        self.theme_mode = self.cfg.get("theme_mode", "dark")
        self.accent = self.cfg.get("accent", ACCENTS_BASIC[0][1])
        self.latency_key = self.cfg.get("latency", "Normalne")
        if self.latency_key not in LATENCY_MODES:
            self.latency_key = "Normalne"
        self.var_all = tk.BooleanVar(value=self.cfg.get("show_all_apis", False))
        self.var_auto = tk.BooleanVar(value=self.cfg.get("autostart", True))
        self.T = build_theme(self.theme_mode, self.accent)

        root.title(APP_NAME)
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
            root.iconphoto(True, tk.PhotoImage(file=os.path.join(ICON_DIR, "ikona.png")))
        except Exception:
            pass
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
        W = int(470 * s)
        H = self.area.inner.winfo_reqheight() + self.hdr.winfo_reqheight() + int(40 * s)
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
        title = int(40 * s)     # pasek tytulu i ramka okna
        H = min(H, bottom - top - title - int(16 * s))
        y = top + max(0, (bottom - top - title - H) // 2)
        root.geometry(f"{W}x{H}+{max(0, (sw - W) // 2)}+{y}")
        root.minsize(int(400 * s), int(420 * s))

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
        st.configure("Logo.TFrame", background=T["accent_soft"])
        st.configure("TLabel", background=T["bg"], foreground=T["text"])
        st.configure("Card.TLabel", background=T["surface"], foreground=T["text"])
        st.configure("Field.TLabel", background=T["surface"], foreground=T["muted"], font=F_SMALL)
        st.configure("Hint.TLabel", background=T["surface"], foreground=T["muted"], font=F_SMALL)
        st.configure("Foot.TLabel", background=T["bg"], foreground=T["muted"], font=F_SMALL)
        st.configure("RowTitle.TLabel", background=T["surface"], foreground=T["text"], font=F_H)
        st.configure("Value.TLabel", background=T["surface"], foreground=T["text"], font=F_VALUE)
        st.configure("Title.TLabel", background=T["bg"], foreground=T["text"], font=F_TITLE)
        st.configure("Sub.TLabel", background=T["bg"], foreground=T["muted"], font=F_SMALL)
        st.configure("Logo.TLabel", background=T["accent_soft"])
        st.configure("Icon.TLabel", background=T["surface"])
        st.configure("Chip.TLabel", background=T["accent_soft"], foreground=T["chip_text"], font=F_PILL,
                     padding=(10, 4))
        st.configure("TSeparator", background=T["border"])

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
        btn("Head.TButton", T["surface"], T["text"], T["hover"], T["border"], pad=(12, 7))
        btn("Mute.TButton", T["surface2"], T["text"], T["hover"], T["border"], pad=(9, 9))
        btn("MuteOn.TButton", T["danger"], T["danger_fg"], _mix(T["danger"], T["bg"], 0.2), pad=(9, 9))
        btn("Link.TButton", T["surface"], T["accent_text"], T["surface2"], T["surface"], pad=(2, 4))
        st.configure("Link.TButton", anchor="w", font=F_BTN)

        st.configure("TCheckbutton", background=T["surface"], foreground=T["text"], focuscolor=T["accent"],
                     padding=(2, 2), indicatormargin=(0, 0, 0, 0))
        st.map("TCheckbutton", background=[("active", T["surface"])])
        st.configure("Set.TCheckbutton", indicatormargin=(0, 0, 10, 0), padding=(0, 5))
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
        st.configure("Vertical.TScrollbar", background=T["surface2"], troughcolor=T["bg"], bordercolor=T["bg"],
                     lightcolor=T["surface2"], darkcolor=T["surface2"], arrowcolor=T["muted"], gripcount=0)
        st.map("Vertical.TScrollbar", background=[("active", T["hover"])])
        st.configure("TCombobox", fieldbackground=T["surface2"], background=T["surface2"],
                     foreground=T["text"], arrowcolor=T["text"], bordercolor=T["border"],
                     lightcolor=T["surface2"], darkcolor=T["surface2"], padding=(10, 8), arrowsize=14)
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
        for cb in self._combos():
            try:
                pd = cb.tk.call("ttk::combobox::PopdownWindow", cb)
                cb.tk.call(f"{pd}.f.l", "configure", "-background", T["surface"], "-foreground", T["text"],
                           "-selectbackground", T["accent"], "-selectforeground", T["accent_fg"])
            except Exception:
                pass

        r.configure(bg=T["bg"])
        self.area.canvas.configure(bg=T["bg"])
        self.meter.configure(bg=T["surface2"])
        self.lvl_card.configure(bg=T["surface2"], highlightbackground=T["border"])
        self.viz_bar.configure(bg=T["surface2"])
        self.viz.configure(bg=T["surface2"])
        for d, l, key in self.legend:
            d.configure(bg=T["surface2"], fg=T["accent_text2"] if key == "out" else T["muted"])
            l.configure(bg=T["surface2"], fg=T["muted"])
        st.configure("SegS.Toolbutton", background=T["track"], foreground=T["muted"], padding=(10, 4),
                     bordercolor=T["track"], lightcolor=T["track"], darkcolor=T["track"], font=F_PILL,
                     relief="flat", anchor="center")
        st.map("SegS.Toolbutton", background=[("selected", T["surface"]), ("active", T["hover"])],
               foreground=[("selected", T["text"])],
               lightcolor=[("selected", T["surface"])], darkcolor=[("selected", T["surface"])],
               bordercolor=[("selected", T["border"])])
        self._style_pill()
        for w in list(self._roles):
            try:
                self.set_text(w)
            except tk.TclError:
                self._roles.pop(w, None)
        style_titlebar(r, T)
        if self._settings is not None:
            self._settings.refresh()

    def _combos(self):
        out = [self.cb_in, self.cb_out]
        if self._settings is not None:
            out.append(self._settings.cb_lat)
        return out

    # ------------------------------------------------------------------ budowa
    def _card(self, parent, pady=(0, 12)):
        c = ttk.Frame(parent, style="Card.TFrame", padding=(18, 16))
        c.pack(fill="x", pady=pady)
        c.columnconfigure(0, weight=1)
        return c

    def _slider(self, parent, row, label, var, frm, to, fmt, cmd):
        top = ttk.Frame(parent, style="Inner.TFrame")
        top.grid(row=row, column=0, columnspan=3, sticky="ew", pady=(10, 0))
        ttk.Label(top, text=label, style="Card.TLabel").pack(side="left")
        val = ttk.Label(top, text="", style="Value.TLabel")
        val.pack(side="right")
        sc = ttk.Scale(parent, from_=frm, to=to, variable=var, orient="horizontal",
                       command=lambda _=None: (val.configure(text=fmt(var.get())), cmd()))
        sc.grid(row=row + 1, column=0, columnspan=3, sticky="ew")
        refresh = lambda: val.configure(text=fmt(var.get()))
        refresh()
        self._refreshers.append(refresh)
        return sc, refresh

    def _switch_row(self, parent, row, icon, title, sub, var, cmd, pady=(0, 0)):
        f = ttk.Frame(parent, style="Inner.TFrame")
        f.grid(row=row, column=0, columnspan=3, sticky="ew", pady=pady)
        f.columnconfigure(1, weight=1)
        ic = ttk.Label(f, image=self.img(icon), style="Logo.TLabel", padding=6)
        ic.grid(row=0, column=0, rowspan=2, sticky="w", padx=(0, 12))
        t = ttk.Label(f, text=title, style="RowTitle.TLabel")
        t.grid(row=0, column=1, sticky="sw")
        s = ttk.Label(f, text=sub, style="Hint.TLabel")
        s.grid(row=1, column=1, sticky="nw")
        cb = ttk.Checkbutton(f, variable=var, command=cmd, takefocus=True)
        cb.grid(row=0, column=2, rowspan=2, sticky="e")

        def flip(_e):
            var.set(not var.get())
            cmd()
        for w in (ic, t, s):
            w.bind("<Button-1>", flip)
            w.configure(cursor="hand2")
        return f

    def _sep(self, parent, row):
        ttk.Separator(parent, orient="horizontal").grid(row=row, column=0, columnspan=3, sticky="ew", pady=16)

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
        self.outer = outer = ttk.Frame(self.root, padding=(16, 14, 6, 0))
        outer.pack(fill="both", expand=True)

        # --- naglowek
        self.hdr = hdr = ttk.Frame(outer, padding=(0, 0, 10, 12))
        hdr.pack(fill="x")
        logo = ttk.Frame(hdr, style="Logo.TFrame", padding=8)
        logo.pack(side="left", padx=(0, 12))
        ttk.Label(logo, image=self.img("logo_big"), style="Logo.TLabel").pack()
        ttk.Button(hdr, text=tr("Ustawienia"), style="Head.TButton", command=self.open_settings).pack(side="right")
        self.pill = tk.Canvas(hdr, width=10, height=int(28 * s), highlightthickness=0, bd=0)
        self.pill.pack(side="right", padx=(10, 10))
        tt = ttk.Frame(hdr)
        tt.pack(side="left", fill="x", expand=True)
        ttk.Label(tt, text=APP_NAME, style="Title.TLabel").pack(anchor="w")
        self.lbl_sub = ttk.Label(tt, text=tr("Czysty dźwięk z AUX"), style="Sub.TLabel")
        self.lbl_sub.pack(anchor="w")

        self.area = ScrollArea(outer)
        self.area.pack(fill="both", expand=True)
        body = ttk.Frame(self.area.inner, padding=(0, 0, 10, 0))
        body.pack(fill="both", expand=True)

        # --- wskazniki poziomu z progiem bramki
        self.lvl_card = tk.Frame(body, bd=0, highlightthickness=1)
        self.lvl_card.pack(fill="x", pady=(0, 12))
        self.meter = tk.Canvas(self.lvl_card, height=int(86 * s), highlightthickness=0, bd=0, cursor="sb_h_double_arrow")
        self.meter.pack(fill="x", padx=14, pady=(12, 4))
        vb = tk.Frame(self.lvl_card, bd=0)
        vb.pack(fill="x", padx=14, pady=(4, 6))
        self.viz_bar = vb
        self.var_view = tk.StringVar(value="time")
        for val, text in (("time", tr("W czasie")), ("freq", tr("Częstotliwości"))):
            ttk.Radiobutton(vb, text=text, value=val, variable=self.var_view, style="SegS.Toolbutton",
                            command=lambda: setattr(self, "_viz_cache", None)).pack(side="left", padx=(0, 4))
        self.legend = []
        for key, text in (("out", tr("po filtrach")), ("in", tr("przed"))):
            l = tk.Label(vb, text=text, font=F_TINY, bd=0)
            l.pack(side="right", padx=(4, 0))
            d = tk.Label(vb, text="●", font=F_SMALL, bd=0)
            d.pack(side="right", padx=(10, 0))
            self.legend.append((d, l, key))
        self.viz = tk.Canvas(self.lvl_card, height=int(128 * s), highlightthickness=0, bd=0)
        self.viz.pack(fill="x", padx=14, pady=(0, 12))
        self._viz_cache = None
        self._spec_db = None
        self.meter.bind("<Button-1>", self._meter_press)
        self.meter.bind("<B1-Motion>", self._meter_drag)
        self.meter.bind("<ButtonRelease-1>", lambda e: setattr(self, "_drag_thr", False))

        # --- urzadzenia i glosnosc
        p = self._card(body)
        ttk.Label(p, text=tr("Wejście (konsola / AUX)"), image=self.img("input"), compound="left",
                  style="Field.TLabel").grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 6))
        self.cb_in = ttk.Combobox(p, state="readonly")
        self.cb_in.grid(row=1, column=0, columnspan=3, sticky="ew")
        ttk.Label(p, text=tr("Odsłuch na"), image=self.img("output"), compound="left",
                  style="Field.TLabel").grid(row=2, column=0, columnspan=3, sticky="w", pady=(14, 6))
        self.cb_out = ttk.Combobox(p, state="readonly")
        self.cb_out.grid(row=3, column=0, columnspan=3, sticky="ew")
        for cb in (self.cb_in, self.cb_out):
            cb.bind("<<ComboboxSelected>>", lambda e: self._devices_changed())
        vh = ttk.Frame(p, style="Inner.TFrame")
        vh.grid(row=4, column=0, columnspan=3, sticky="ew", pady=(16, 6))
        ttk.Label(vh, text=tr("Głośność"), style="Field.TLabel").pack(side="left")
        self.lbl_vol = ttk.Label(vh, text="100%", style="Value.TLabel")
        self.lbl_vol.pack(side="right")
        vr = ttk.Frame(p, style="Inner.TFrame")
        vr.grid(row=5, column=0, columnspan=3, sticky="ew")
        self.btn_mute = ttk.Button(vr, image=self.img("vol"), style="Mute.TButton", command=self.toggle_mute)
        self.btn_mute.pack(side="left", padx=(0, 12))
        self.var_volume = tk.DoubleVar(value=100.0)
        ttk.Scale(vr, from_=0.0, to=400.0, variable=self.var_volume, orient="horizontal",
                  command=lambda _=None: (self._set_view("time"), self._on_volume())).pack(side="left", fill="x", expand=True)
        self.lbl_mute_tip = ttk.Label(p, text="", style="Hint.TLabel")
        self.lbl_mute_tip.grid(row=6, column=0, columnspan=3, sticky="w", pady=(4, 0))

        # --- filtry
        p = self._card(body)
        self.var_gate_on = tk.BooleanVar(value=True)
        self._switch_row(p, 0, "gate", tr("Bramka szumów"), tr("Wycisza szum, gdy w grze jest cicho"),
                         self.var_gate_on, self._cmd("time"))
        self.var_gthr = tk.DoubleVar(value=-45.0)
        self.var_ghold = tk.DoubleVar(value=150.0)
        self.var_grel = tk.DoubleVar(value=80.0)
        self.var_grange = tk.DoubleVar(value=GATE_FULL)
        self.sc_thr, self._ref_thr = self._slider(p, 1, tr("Próg"), self.var_gthr, THR_MIN, THR_MAX,
                                                  lambda v: f"{round(v):.0f} dB", self._cmd("time"))
        ar = ttk.Frame(p, style="Inner.TFrame")
        ar.grid(row=3, column=0, columnspan=3, sticky="ew", pady=(10, 0))
        self.btn_gauto = ttk.Button(ar, text=tr("Ustaw automatycznie"), command=self.gate_auto)
        self.btn_gauto.pack(side="left")
        self.btn_adv = ttk.Button(ar, text="", style="Link.TButton", command=self._toggle_adv)
        self.btn_adv.pack(side="right")
        self.lbl_gate_msg = ttk.Label(p, text=tr("Za wysoki próg ucina ciche dźwięki gry – wtedy przesuń w lewo."),
                                      style="Hint.TLabel", wraplength=int(380 * s), justify="left")
        self.lbl_gate_msg.grid(row=4, column=0, columnspan=3, sticky="w", pady=(8, 0))
        self.adv = ttk.Frame(p, style="Inner.TFrame")
        self.adv.grid(row=5, column=0, columnspan=3, sticky="ew")
        self.adv.columnconfigure(0, weight=1)
        self.sc_hold, _ = self._slider(self.adv, 0, tr("Przytrzymanie"), self.var_ghold, 0.0, 1000.0,
                                       lambda v: f"{round(v / 10) * 10:.0f} ms", self._cmd("time"))
        self.sc_rel, _ = self._slider(self.adv, 2, tr("Zamykanie"), self.var_grel, 10.0, 1000.0,
                                      lambda v: f"{round(v / 10) * 10:.0f} ms", self._cmd("time"))
        self.sc_range, _ = self._slider(self.adv, 4, tr("Wyciszenie"), self.var_grange, 6.0, GATE_FULL,
                                        lambda v: tr("całkowite") if v >= GATE_FULL - 0.5 else f"−{v:.0f} dB",
                                        self._cmd("time"))
        self._show_adv(self._adv_open)

        self._sep(p, 6)
        self.var_notch = tk.BooleanVar(value=True)
        self._switch_row(p, 7, "whine", tr("Usuwanie pisku"), tr("Wycina stałe tony z nagrywarki"),
                         self.var_notch, self._cmd("freq"))
        self.chips = ttk.Frame(p, style="Inner.TFrame")
        self.chips.grid(row=8, column=0, columnspan=3, sticky="w", pady=(12, 0))
        wr = ttk.Frame(p, style="Inner.TFrame")
        wr.grid(row=9, column=0, columnspan=3, sticky="w", pady=(12, 0))
        self.btn_whine = ttk.Button(wr, text=tr("Wykryj pisk"), command=self.detect_whine)
        self.btn_whine.pack(side="left")
        self.btn_wclear = ttk.Button(wr, text=tr("Wyczyść"), command=self.clear_whine)
        self.btn_wclear.pack(side="left", padx=(10, 0))
        self.lbl_whine = ttk.Label(p, text="", style="Hint.TLabel", wraplength=int(380 * s), justify="left")
        self.lbl_whine.grid(row=10, column=0, columnspan=3, sticky="w", pady=(8, 0))

        self._sep(p, 11)
        self.var_night = tk.BooleanVar(value=False)
        self._switch_row(p, 12, "moon", tr("Tryb nocny"), tr("Ciche głośniej, wybuchy ciszej"),
                         self.var_night, self._cmd("time"))
        self._sep(p, 13)
        self.var_hp = tk.BooleanVar(value=False)
        self._switch_row(p, 14, "rumble", tr("Usuń dudnienie"), tr("Wycina buczenie poniżej 40 Hz"),
                         self.var_hp, self._cmd("freq"))

        # --- start / nagrywanie
        f = ttk.Frame(body)
        f.pack(fill="x", pady=(0, 4))
        self.btn_start = ttk.Button(f, text="", style="Accent.TButton", command=self.toggle)
        self.btn_start.pack(side="left")
        self.btn_rec = ttk.Button(f, text="", command=self.toggle_rec)
        self.btn_rec.pack(side="left", padx=(10, 0))
        ttk.Button(f, text=tr("Folder nagrań"), command=self.open_rec_dir).pack(side="left", padx=(10, 0))
        self.lbl_info = ttk.Label(body, text="", style="Foot.TLabel")
        self.lbl_info.pack(anchor="w", pady=(8, 0))
        ttk.Label(body, text=tr("M – wycisz / włącz dźwięk"), style="Foot.TLabel").pack(anchor="w", pady=(2, 16))
        self._sync_buttons()

    # ------------------------------------------------------------------ okno ustawien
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
        self.var_gate_on.set(c.get("gate_on", True))
        # od 1.2 prog liczony jest ze szczytu sygnalu (jak w Odsluchu Xbox) - stare progi RMS nie pasuja
        self.var_gthr.set(max(THR_MIN, min(THR_MAX, c.get("gate_thr", -45.0) if ver >= 2 else -45.0)))
        self.var_ghold.set(c.get("gate_hold", 150.0) if ver >= 2 else 150.0)
        self.var_grel.set(c.get("gate_release", 80.0) if ver >= 2 else 80.0)
        self.var_grange.set(c.get("gate_range", GATE_FULL) if ver >= 2 else GATE_FULL)
        self.var_notch.set(c.get("notch_on", True))
        self.var_night.set(c.get("night", False))
        self.var_hp.set(c.get("highpass", False) if ver >= 2 else False)
        self.engine.set_param("notches", [float(f) for f in c.get("notches", [])][:6])
        vol = c.get("volume_pct", 100.0)
        if vol < 5:                 # 0% zapisane przez przypadek = "nic nie gra" - wracamy do 100%
            vol = 100.0
        self.var_volume.set(max(0.0, min(400.0, vol)))
        for f in self._refreshers:
            f()
        self._render_chips()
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
        e.set_param("gate_on", bool(self.var_gate_on.get()))
        e.set_param("gate_thr", float(round(self.var_gthr.get())))
        e.set_param("gate_hold", float(round(self.var_ghold.get() / 10) * 10))
        e.set_param("gate_release", float(round(self.var_grel.get() / 10) * 10))
        e.set_param("gate_range", float(round(self.var_grange.get())))
        e.set_param("notch_on", bool(self.var_notch.get()))
        e.set_param("night", bool(self.var_night.get()))
        e.set_param("highpass", bool(self.var_hp.get()))
        on = bool(self.var_gate_on.get())
        for w in (self.sc_thr, self.sc_hold, self.sc_rel, self.sc_range, self.btn_gauto):
            w.state(["!disabled"] if on else ["disabled"])
        if save:
            self.schedule_save()

    def _on_volume(self, save=True):
        v = float(round(self.var_volume.get() / 5) * 5)
        self.engine.set_param("volume_pct", v)
        self.lbl_vol.configure(text=f"{v:.0f}%")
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

    def _toggle_adv(self):
        self._adv_open = not self._adv_open
        self._show_adv(self._adv_open)

    def _show_adv(self, show):
        if show:
            self.adv.grid()
        else:
            self.adv.grid_remove()
        self.btn_adv.configure(text=("▾  " + tr("Mniej ustawień")) if show else ("▸  " + tr("Więcej ustawień")))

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
        self.cfg["latency"] = self.latency_key
        self.cfg["theme_mode"] = self.theme_mode
        self.cfg["lang"] = self.lang_mode
        self.cfg["accent"] = self.accent
        for k in ("learn_time", "learn_bursts"):
            self.cfg.pop(k, None)
        save_config(self.cfg)

    # ------------------------------------------------------------------ bramka
    def _meter_geom(self):
        s = self.scale
        w = max(40, self.meter.winfo_width())
        return 22 * s, w - 4 * s

    def _x2db(self, x):
        x0, x1 = self._meter_geom()
        db = METER_MIN + (x - x0) / max(1, x1 - x0) * (0 - METER_MIN)
        return float(round(max(THR_MIN, min(THR_MAX, db))))

    def _meter_press(self, e):
        self._drag_thr = True
        self._meter_drag(e)

    def _meter_drag(self, e):
        if not self.var_gate_on.get():
            return
        self._set_view("time")
        self.var_gthr.set(self._x2db(e.x))
        self._ref_thr()
        self.apply_params()

    def gate_auto(self):
        ch = self.engine.chain
        if not self.engine.running or ch is None:
            self.set_text(self.lbl_gate_msg, tr("Najpierw musi działać dźwięk z konsoli (Start)."), "warning")
            return
        ch.start_measure(2.0)
        self._gate_measuring = True
        self.btn_gauto.state(["disabled"])
        self.set_text(self.lbl_gate_msg, tr("Mierzę… zachowaj ciszę w grze"), "warning")

    # ------------------------------------------------------------------ pisk
    def _render_chips(self):
        for w in self.chips.winfo_children():
            w.destroy()
        freqs = self.engine.params["notches"]
        if not freqs:
            ttk.Label(self.chips, text=tr("Brak wyciętych częstotliwości"), style="Hint.TLabel").grid(row=0, column=0)
            self.btn_wclear.state(["disabled"])
            if not self._whine_measuring:
                self.set_text(self.lbl_whine, tr("Wycisz grę (np. pauza w menu bez muzyki) i kliknij „Wykryj pisk”."),
                              "muted")
        else:
            for i, f in enumerate(freqs):
                ttk.Label(self.chips, text=fmt_hz(f), style="Chip.TLabel").grid(
                    row=i // 4, column=i % 4, padx=(0, 6), pady=(0, 6), sticky="w")
            self.btn_wclear.state(["!disabled"])
            if not self._whine_measuring and self.lbl_whine.cget("text") == tr(
                    "Wycisz grę (np. pauza w menu bez muzyki) i kliknij „Wykryj pisk”."):
                self.set_text(self.lbl_whine, "", "muted")

    def detect_whine(self):
        ch = self.engine.chain
        if not self.engine.running or ch is None:
            self.set_text(self.lbl_whine, tr("Najpierw musi działać dźwięk z konsoli (Start)."), "warning")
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
                self.note(tr("Nie znaleziono zapamiętanego wejścia: {}").format(saved_in["name"]), "warning")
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
        self._update_sub()

    def _update_sub(self):
        name = self.cb_in.get().split("   [")[0] if self.cb_in.get() else tr("Brak wejścia")
        self.lbl_sub.configure(text=name if len(name) <= 26 else name[:25].rstrip() + "…")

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
        self.engine.latency_blocks = LATENCY_MODES.get(self.latency_key, 3.0)
        self._remember_devices()
        self._update_sub()
        if self.engine.running:
            self.start()

    def set_latency(self, key):
        self.latency_key = key
        self._devices_changed()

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
        self.engine.latency_blocks = LATENCY_MODES.get(self.latency_key, 3.0)
        try:
            self.engine.start(i, o)
        except Exception as ex:
            self.engine.stop()
            self._want_running = auto and self._want_running
            self._sync_buttons()
            self._set_status(error=True)
            self.note(tr("Błąd uruchomienia: {}").format(ex), "danger")
            if not auto:
                messagebox.showerror(APP_NAME, tr("Nie udało się uruchomić audio:\n\n{}\n\nW Ustawieniach zaznacz „Pokaż wszystkie sterowniki” i wybierz to samo urządzenie z innym sterownikiem.").format(ex))
            return
        self._want_running = True
        self._gate_measuring = self._whine_measuring = False
        self.btn_gauto.state(["!disabled"] if self.var_gate_on.get() else ["disabled"])
        self.btn_whine.state(["!disabled"])
        self.btn_whine.configure(text=tr("Wykryj pisk"))
        self._remember_devices()
        self._sync_buttons()
        self._set_status()

    def stop(self):
        self._want_running = False
        self.engine.stop()
        self._sync_buttons()
        self._set_status()
        self.set_text(self.lbl_info, "", "muted")

    def _sync_buttons(self):
        e = self.engine
        if e.running:
            self.btn_start.configure(text="■  " + tr("Stop"), style="Danger.TButton")
        else:
            self.btn_start.configure(text="▶  " + tr("Start"), style="Accent.TButton")
        if e.recorder is not None:
            self.btn_rec.configure(text="■  " + tr("Zatrzymaj nagrywanie"), style="Danger.TButton")
        else:
            self.btn_rec.configure(text="●  " + tr("Nagrywaj"), style="TButton")
        m = e.muted
        self.btn_mute.configure(image=self.img("mute_on" if m else "vol"), style="MuteOn.TButton" if m else "Mute.TButton")
        self.set_text(self.lbl_mute_tip, tr("Włącz dźwięk (M)") if m else tr("Wycisz (M)"), "danger" if m else "muted")

    # ------------------------------------------------------------------ status
    def _set_status(self, error=False):
        e = self.engine
        if error or (e.running and e.error):
            self._pill = ("● " + tr("Błąd"), "danger")
        elif not e.running:
            self._pill = ("● " + tr("Zatrzymane"), "muted")
        elif e.muted or e.params["volume_pct"] <= 0:
            self._pill = ("● " + tr("Wyciszony"), "warning")
        else:
            self._pill = ("● " + tr("Na żywo"), "success")
        self._style_pill()

    def _style_pill(self):
        T = self.T
        text, role = getattr(self, "_pill", ("", "muted"))
        col = T[role]
        c, s = self.pill, self.scale
        import tkinter.font as tkfont
        tw = tkfont.Font(font=F_PILL).measure(text.upper())
        h = int(28 * s)
        w = tw + int(28 * s)
        c.configure(width=w, height=h, bg=T["bg"])
        c.delete("all")
        r = h / 2
        pts = [r, 0, w - r, 0, w, 0, w, r, w, h - r, w, h, w - r, h, r, h, 0, h, 0, h - r, 0, r, 0, 0]
        c.create_polygon(pts, smooth=True, fill=_mix(T["bg"], col, 0.16), outline=_mix(T["bg"], col, 0.5))
        c.create_text(w / 2, h / 2, text=text.upper(), fill=col, font=F_PILL)

    def note(self, text, role):
        """Komunikat w linii pod przyciskami - widoczny przez 6 s, potem wraca informacja o pracy."""
        self._note_until = time.time() + 6
        self.set_text(self.lbl_info, text, role)

    # ------------------------------------------------------------------ nagrywanie
    def toggle_rec(self):
        if self.engine.recorder is not None:
            rec = self.engine.stop_recording()
            self._sync_buttons()
            if rec:
                self.note(tr("Zapisano: {}").format(os.path.basename(rec.path)), "success")
            return
        if not self.engine.running:
            self.note(tr("Najpierw musi działać dźwięk z konsoli (Start)."), "warning")
            return
        self.engine.start_recording()
        self._sync_buttons()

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
        if ch is not None:
            pk = ch.peak_ch.copy()
            ch.peak_ch[:] = 0
        else:
            pk = np.zeros(2)
        for k in range(2):
            db = 20 * np.log10(pk[k]) if pk[k] > 1e-7 else -140.0
            lvl = max(0.0, min(1.0, (db - METER_MIN) / -METER_MIN))
            self._meter[k] = max(lvl, self._meter[k] - 0.02)
        self._draw_meter()
        self._draw_viz()

        now = time.time()
        if self.theme_mode == "system" and now - self._last_sys_check > 2:
            self._last_sys_check = now
            if ("light" if system_is_light() else "dark") != self.T["mode"]:
                self.set_theme()

        if ch is not None:
            if self._gate_measuring:
                thr = ch.measure_result()
                if thr is not None:
                    self._gate_measuring = False
                    self.btn_gauto.state(["!disabled"])
                    self.var_gthr.set(thr)
                    self._ref_thr()
                    self.apply_params()
                    self.set_text(self.lbl_gate_msg, tr("Próg ustawiony na {} dB").format(f"{thr:.0f}"), "success")
            if self._whine_measuring:
                data = ch.capture_result()
                if data is not None:
                    self._finish_whine(data)
            info = f"{e.sr} Hz  •  {tr('opóźnienie')} ~{e.latency_ms():.0f} ms"
            if e.underruns:
                info += f"  •  {tr('przerwy')}: {e.underruns}"
            role = "muted"
            if e.recorder is not None:
                info += f"  •  REC {e.recorder.frames / max(1, e.sr):.0f} s"
                role = "danger"
            if e.error:
                info += f"  •  {tr('błąd')}: {e.error}"
                role = "danger"
            if now >= self._note_until:
                self.set_text(self.lbl_info, info, role)
            if int(now * 2) % 2 == 0:
                self._set_status()

        # auto-wznowienie po odlaczeniu urzadzenia
        if self._want_running and now - self._last_health > 3:
            self._last_health = now
            if not e.healthy():
                self.note(tr("Urządzenie się rozłączyło – wznawiam…"), "warning")
                e.stop()
                self.refresh_devices(select_saved=True)
                self.start(auto=True)
                self._want_running = True

    def _draw_meter(self):
        T, c, s = self.T, self.meter, self.scale
        w = max(40, c.winfo_width())
        c.delete("all")
        x0, x1 = self._meter_geom()
        e = self.engine
        ch = e.chain if e.running else None
        gate_on = bool(self.var_gate_on.get())
        is_open = ch.gate_is_open if ch is not None else True
        bar = T["success"] if (is_open or not gate_on) else T["meter_off"]
        bh = 8 * s
        for k, name in enumerate(("L", "P" if LANG == "pl" else "R")):
            y = 6 * s + k * 18 * s
            c.create_text(0, y + bh / 2, text=name, fill=T["muted"], anchor="w", font=F_PILL)
            c.create_rectangle(x0, y, x1, y + bh, fill=T["track"], outline="")
            lvl = self._meter[k]
            if lvl > 0:
                c.create_rectangle(x0, y, x0 + (x1 - x0) * lvl, y + bh, fill=bar, outline="")
        # skala
        ys = 6 * s + 2 * 18 * s + 2 * s
        for db in (-80, -60, -40, -20, 0):
            x = x0 + (db - METER_MIN) / -METER_MIN * (x1 - x0)
            c.create_text(x, ys, text=(f"{db} dB" if db == 0 else str(db)), fill=T["muted"], font=F_TINY,
                          anchor="ne" if db == 0 else ("nw" if db == -80 else "n"))
        # prog bramki
        if gate_on:
            thr = self.var_gthr.get()
            x = x0 + (thr - METER_MIN) / -METER_MIN * (x1 - x0)
            top, bot = 1 * s, 6 * s + 18 * s + bh + 3 * s
            col = T["text"]
            c.create_line(x, top + 4 * s, x, bot, fill=col, width=max(2, int(2 * s)))
            c.create_polygon(x - 5 * s, top, x + 5 * s, top, x, top + 6 * s, fill=col, outline="")
        # stan bramki
        yb = ys + 16 * s
        if not e.running:
            txt, col = tr("Odsłuch zatrzymany"), T["muted"]
        elif not gate_on:
            txt, col = tr("Bramka wyłączona"), T["muted"]
        elif is_open:
            txt, col = "●  " + tr("Bramka: otwarta – gra"), T["success"]
        else:
            txt, col = "●  " + tr("Bramka: zamknięta – cisza"), T["muted"]
        c.create_text(0, yb, text=txt, fill=col, anchor="nw", font=F_PILL)
        if gate_on:
            c.create_text(w, yb, text=tr("Przeciągnij linię, aby ustawić próg"), fill=T["muted"], anchor="ne",
                          font=F_TINY)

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
            c.create_text(w - 2, Y(db) - 1, text=f"{db}", fill=T["muted"], font=F_TINY, anchor="se")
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
                c.create_line(*[v for xy in zip(xs, yo) for v in xy], fill=T["accent_text2"], width=max(2, int(2 * s)))
        if self.var_gate_on.get():
            y = Y(self.var_gthr.get())
            c.create_line(0, y, w, y, fill=T["text"], dash=(6, 4), width=max(1, int(s)))
            c.create_text(4, y - 2, text=tr("próg {} dB").format(f"{self.var_gthr.get():.0f}"), fill=T["text"],
                          font=F_TINY, anchor="sw")
        c.create_text(4, bot, text=tr("ostatnie 6 s"), fill=T["muted"], font=F_TINY, anchor="sw")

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
        for f in (100, 1000, 10000):
            if f < fmax:
                x = (np.log(f) - np.log(30.0)) / (np.log(fmax) - np.log(30.0)) * w
                c.create_line(x, top, x, bot, fill=T["grid"])
                c.create_text(x + 3, h - 1, text=("1 kHz" if f == 1000 else ("10 kHz" if f == 10000 else "100 Hz")),
                              fill=T["muted"], font=F_TINY, anchor="sw")
        yi, yo = Y(self._spec_db[0]), Y(self._spec_db[1])
        poly = [xs[0], bot] + [v for xy in zip(xs, yo) for v in xy] + [xs[-1], bot]
        c.create_polygon(poly, fill=T["viz_fill"], outline="")
        c.create_line(*[v for xy in zip(xs, yi) for v in xy], fill=T["viz_in"], width=max(1, int(1.2 * s)))
        c.create_line(*[v for xy in zip(xs, yo) for v in xy], fill=T["accent_text2"], width=max(2, int(1.6 * s)))
        if self.var_notch.get():
            for f in e.params["notches"]:
                if 30 < f < fmax:
                    x = (np.log(f) - np.log(30.0)) / (np.log(fmax) - np.log(30.0)) * w
                    c.create_polygon(x - 4 * s, bot + 1, x + 4 * s, bot + 1, x, bot - 5 * s, fill=T["accent_text2"],
                                     outline="")
        if self.var_hp.get():
            x = (np.log(40.0) - np.log(30.0)) / (np.log(fmax) - np.log(30.0)) * w
            c.create_rectangle(0, top, x, bot, fill=T["grid"], outline="", stipple="gray50")

    def on_close(self):
        self._want_running = False
        self.engine.stop()
        if self._save_job:
            self.root.after_cancel(self._save_job)
        self.save_now()
        self.root.destroy()


class SettingsWindow:
    """Okno 'Ustawienia': wyglad (tryb, akcent), jezyk i opcje dzwieku."""
    def __init__(self, app):
        self.app = app
        self.SW = int(30 * app.scale)    # srednica probki koloru
        self.GAP = int(10 * app.scale)
        self.win = w = tk.Toplevel(app.root)
        w.title(f"{tr('Ustawienia')} – {APP_NAME}")
        w.transient(app.root)
        w.resizable(False, False)
        w.protocol("WM_DELETE_WINDOW", self.close)
        self.hover = None

        card = ttk.Frame(w, style="Card.TFrame", padding=(22, 20))
        card.pack(fill="both", expand=True, padx=16, pady=16)
        card.columnconfigure(0, weight=1)

        ttk.Label(card, text=tr("Wygląd"), style="RowTitle.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(card, text=tr("Tryb"), style="Field.TLabel").grid(row=1, column=0, sticky="w", pady=(10, 4))
        seg = ttk.Frame(card, style="Inner.TFrame")
        seg.grid(row=2, column=0, sticky="w")
        self.var_mode = tk.StringVar(value=app.theme_mode)
        for val, text in THEME_MODES:
            ttk.Radiobutton(seg, text=tr(text), value=val, variable=self.var_mode, style="Seg.Toolbutton",
                            command=lambda: app.set_theme(mode=self.var_mode.get()), width=10).pack(
                side="left", padx=(0, 6))

        ttk.Label(card, text=tr("Kolor akcentu"), style="Field.TLabel").grid(row=3, column=0, sticky="w", pady=(16, 0))
        self.lbl_sel = ttk.Label(card, text="", style="Hint.TLabel")
        self.lbl_sel.grid(row=4, column=0, sticky="w", pady=(0, 6))
        self.c_rain = self._swatches(card, 5, ACCENTS_RAINBOW)
        basic = ttk.Frame(card, style="Inner.TFrame")
        basic.grid(row=6, column=0, sticky="w", pady=(8, 0))
        self.c_basic = self._swatches(basic, None, ACCENTS_BASIC)
        self.c_basic.pack(side="left")
        ttk.Button(basic, text=tr("Własny kolor…"), command=self.pick_custom).pack(side="left", padx=(12, 0))

        ttk.Label(card, text=tr("Język"), style="Field.TLabel").grid(row=7, column=0, sticky="w", pady=(16, 4))
        lseg = ttk.Frame(card, style="Inner.TFrame")
        lseg.grid(row=8, column=0, sticky="w")
        self.var_lang = tk.StringVar(value=app.lang_mode)
        for val, text in (("pl", "Polski"), ("en", "English"), ("auto", tr("Jak w systemie"))):
            ttk.Radiobutton(lseg, text=text, value=val, variable=self.var_lang, style="Seg.Toolbutton", width=10,
                            command=lambda: app.root.after(10, lambda: app.set_language(self.var_lang.get()))).pack(
                side="left", padx=(0, 6))

        ttk.Separator(card, orient="horizontal").grid(row=9, column=0, sticky="ew", pady=18)
        ttk.Label(card, text=tr("Dźwięk"), style="RowTitle.TLabel").grid(row=10, column=0, sticky="w")
        ttk.Label(card, text=tr("Opóźnienie bufora"), style="Field.TLabel").grid(row=11, column=0, sticky="w",
                                                                                 pady=(10, 4))
        keys = list(LATENCY_MODES)
        self.cb_lat = ttk.Combobox(card, state="readonly", values=[tr(k) for k in keys], width=16)
        self.cb_lat.current(keys.index(app.latency_key))
        self.cb_lat.grid(row=12, column=0, sticky="w")
        self.cb_lat.bind("<<ComboboxSelected>>", lambda e: app.set_latency(keys[self.cb_lat.current()]))
        ttk.Checkbutton(card, text=tr("Pokaż wszystkie sterowniki"), variable=app.var_all, style="Set.TCheckbutton",
                        command=lambda: (app.refresh_devices(select_saved=False), app.schedule_save())).grid(
            row=13, column=0, sticky="w", pady=(12, 0))
        ttk.Checkbutton(card, text=tr("Startuj od razu po uruchomieniu programu"), variable=app.var_auto,
                        style="Set.TCheckbutton", command=app.schedule_save).grid(row=14, column=0, sticky="w")

        bottom = ttk.Frame(card, style="Inner.TFrame")
        bottom.grid(row=15, column=0, sticky="e", pady=(20, 0))
        ttk.Button(bottom, text=tr("Gotowe"), style="Accent.TButton", command=self.close).pack(side="right")

        app._settings = self
        self.refresh()
        app.apply_theme()
        w.update_idletasks()
        x = app.root.winfo_rootx() + app.root.winfo_width() + 8
        if x + w.winfo_reqwidth() > w.winfo_screenwidth():
            x = max(0, app.root.winfo_rootx() - w.winfo_reqwidth() - 8)
        y = app.root.winfo_rooty()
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
                                  font=("Segoe UI Semibold", 11))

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
