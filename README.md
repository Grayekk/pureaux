<p align="center"><img src="docs/icon.png" width="96" alt="PureAux"></p>

<h1 align="center">PureAux</h1>

<p align="center">
  <b>Czysty dźwięk z konsoli przez AUX – bez szumu, pisków i trzasków od myszki</b><br>
  <i>Clean console sound over AUX – no hiss, whine or mouse buzz</i>
</p>

<p align="center">
  <a href="../../releases/latest"><img src="https://img.shields.io/github/v/release/Grayekk/pureaux?label=release&color=5B6CFF" alt="Release"></a>
  <a href="../../releases"><img src="https://img.shields.io/github/downloads/Grayekk/pureaux/total?color=5B6CFF" alt="Downloads"></a>
  <img src="https://img.shields.io/badge/Windows-10%20%7C%2011-0078D4?logo=windows" alt="Windows 10 | 11">
  <img src="https://img.shields.io/badge/Python-3.13-3776AB?logo=python&logoColor=white" alt="Python 3.13">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-lightgrey" alt="MIT"></a>
</p>

<p align="center">
  <a href="../../releases/latest/download/PureAux-Setup.exe"><img src="https://img.shields.io/badge/%E2%AC%87%20Pobierz%20%C2%B7%20Download-PureAux--Setup.exe-5B6CFF?style=for-the-badge" alt="Pobierz / Download PureAux-Setup.exe"></a>
</p>

<p align="center">
  <img src="docs/screenshot-pl.png" width="760" alt="Główne okno PureAux: urządzenia, odsłuch z wyciszeniem, korektor i kanały, bramka szumów, usuwanie pisku, podgląd przed i po filtrach">
</p>

<p align="center">
  🇵🇱 <a href="#-polski"><b>Polski</b></a> &nbsp;·&nbsp; 🇬🇧 <a href="#-english"><b>English</b></a>
</p>

---

## 🇵🇱 Polski

Masz konsolę (PlayStation, Xbox, Switch…) podłączoną do komputera kablem jack / AUX i Windows widzi ją jako mikrofon?
Pewnie słyszysz **syk, pisk i brzęczenie**. To pętla masy i zakłócenia z USB.
**PureAux** przechwytuje dźwięk z tego wejścia, czyści go na żywo i puszcza na słuchawki albo głośniki.

<p align="center"><img src="docs/demo.gif" width="380" alt="Na żywo: podniesienie progu zamyka bramkę i dźwięk po filtrach spada; włączenie usuwania pisku wycina szpilki w widmie"></p>

- 🚪 **Bramka szumów** – w ciszy wycina szum, a dźwięku gry nie zmienia; próg ustawiasz suwakiem, przeciągnięciem linii na wskaźniku albo *automatycznie*
- 📢 **Usuwanie pisku** – 3 sekundy ciszy i program sam znajduje piski, a potem wycina je wąskimi filtrami
- 👀 **Widać, co robi każde ustawienie** – podgląd *przed / po filtrach* na żywo: w czasie i w częstotliwościach
- 🔇 **Wyciszanie** – przycisk, klawisz **M** albo globalny skrót **Ctrl+Shift+M**, który działa też w grze
- 🎚️ **Korektor i kanały** – bas / środek / sopran, mono albo jeden kanał, gdy dźwięk jest tylko w jednym uchu
- 💾 **Pamięta wszystko** – urządzenia, głośność i filtry wracają po każdym uruchomieniu
- 🪶 **Lokalnie i prywatnie** – bez kont, bez internetu, bez telemetrii; darmowy i open source

### 📥 Instalacja

1. Pobierz **[PureAux-Setup.exe](../../releases/latest/download/PureAux-Setup.exe)**.
2. Uruchom go i kliknij **Zainstaluj** – bez uprawnień administratora, skróty tworzą się same.

Plik nie jest podpisany certyfikatem, więc Windows może pokazać „Nieznany wydawca” → **Więcej informacji → Uruchom mimo to**.

**Aktualizacja:** pobierz i uruchom nowszy instalator (ustawienia zostają).
**Odinstalowanie:** *Ustawienia Windows → Aplikacje → PureAux*.

<details><summary>Inne sposoby: bez instalacji · jedna komenda · ze źródeł</summary>

Bez instalacji: pobierz [**`PureAux.zip`**](../../releases/latest/download/PureAux.zip), wypakuj w stałe miejsce i uruchom `PureAux.exe`.

Jedna komenda w **cmd** albo **PowerShell** (instalacja i aktualizacja):

```cmd
powershell -ExecutionPolicy Bypass -c "irm https://raw.githubusercontent.com/Grayekk/pureaux/main/install.ps1 | iex"
```

Odinstalowanie komendą (aplikacja, skróty, ustawienia):

```cmd
powershell -ExecutionPolicy Bypass -c "irm https://raw.githubusercontent.com/Grayekk/pureaux/main/uninstall.ps1 | iex"
```

Ze źródeł (Python 3.10+):

```cmd
pip install -r requirements.txt
python pureaux.py
```

</details>

### 🚀 Jak zacząć

1. **Wejście** – wybierz urządzenie, pod którym jest konsola (np. *Line In* albo *Mikrofon*), i **Odsłuch** – gdzie ma grać.
2. Kliknij **Start** (później startuje sam).
3. Zatrzymaj grę tak, żeby było cicho (np. pauza w menu bez muzyki), i kliknij **Wykryj pisk**.
4. W tej samej ciszy kliknij **Ustaw próg automatycznie** w karcie *Bramka szumów* – albo przeciągnij linię progu na pasku bramki
   tuż nad pasek szumu. Gdy z konsoli nic nie leci, bramka jest *zamknięta* i szum znika.
5. Gotowe – wszystko zapisuje się samo.

### ✨ Co potrafi

| | |
|---|---|
| 🚪 **Bramka szumów** | przepuszcza dźwięk tylko powyżej progu: otwiera się w 2 ms, ma histerezę 6 dB; próg, wyciszenie (do całkowitego), przytrzymanie, zamykanie |
| 📈 **Próg podąża za szumem** | opcjonalnie: bramka sama śledzi poziom szumu, więc po zmianie głośności konsoli nie trzeba jej ustawiać od nowa |
| 📢 **Usuwanie pisku** | wykrywa do 6 stałych tonów (np. 360 Hz i jego wielokrotności) i wycina je filtrami notch o szerokości ok. 40 Hz – reszta dźwięku zostaje |
| 🌙 **Tryb nocny** | kompresor: ciche dźwięki głośniej, wybuchy ciszej |
| 〰️ **Usuń dudnienie** | filtr poniżej 40 Hz na buczenie i prąd stały |
| 🎚️ **Korektor** | bas (120 Hz), środek (1 kHz), sopran (6 kHz), ±12 dB |
| 🎧 **Kanały** | stereo, mono, tylko lewy, tylko prawy, zamiana stron |
| 🔊 **Głośność w %** | 0–400% z przyciskami 50–300%, wyciszanie (**M** w oknie, **Ctrl+Shift+M** wszędzie), ogranicznik przed przesterowaniem |
| 📊 **Wskaźniki L/P** | poziom na żywo z linią progu i stanem bramki (otwarta / zamknięta) |
| 👀 **Podgląd przed / po** | *W czasie*: ostatnie 6 s – szara linia to wejście, kolorowa to to, co słyszysz, przerywana to próg. *Częstotliwości*: widmo z zaznaczonymi wyciętymi piskami. Zmieniasz ustawienie → podgląd sam przełącza się na widok, w którym widać efekt |
| ⏺️ **Nagrywanie** | zapis dźwięku do WAV jednym kliknięciem |
| 🎨 **Wygląd** | tryb ciemny / jasny / systemowy, 10 kolorów tęczy, kolory podstawowe albo dowolny własny |
| 🌍 **Język** | polski / angielski / jak w systemie, bez restartu |
| 🔌 **Odporność** | gdy urządzenie się rozłączy, PureAux sam podłącza je z powrotem |

> [!TIP]
> **Szum dalej przebija?** Najpewniej usunie go sprzęt: **izolator pętli masy na jack 3,5 mm** (ok. 20–40 zł)
> wpięty między kabel a komputer. Za darmo: przepnij myszkę do innego portu USB (najlepiej z tyłu komputera)
> albo podłącz konsolę i komputer do tej samej listwy.

### ❓ Pytania

<details><summary>Nic nie słychać</summary>

Sprawdź, czy nie jest włączone wyciszenie (czerwony przycisk *Wyciszone*, klawisz **M** / **Ctrl+Shift+M**) i czy wybrane jest dobre wejście.
Jeśli wskaźnik się rusza, a dźwięku nie ma, wybierz inne urządzenie w **Odsłuch**.
</details>

<details><summary>Bramka ucina ciche dźwięki gry</summary>

Przesuń **Próg** w lewo (przeciągnij linię na pasku bramki) albo wydłuż **Przytrzymanie** i **Zamykanie**.
</details>

<details><summary>Słychać tylko w jednym uchu</summary>

**Brzmienie i kanały → Kanały → Mono (oba uszy)**. Często wtyczka jack nie jest wciśnięta do końca albo kabel jest mono.
</details>

<details><summary>Dźwięk jest opóźniony / trzeszczy</summary>

**Urządzenia → Opóźnienie bufora**: *Niskie* = mniejsze opóźnienie, *Bezpieczne* = brak trzasków na słabszym sprzęcie.
Filtry same nie dodają opóźnienia.
</details>

<details><summary>Gdzie są ustawienia i nagrania?</summary>

Ustawienia: `%APPDATA%\PureAux\config.json`. Nagrania: `Dokumenty\PureAux - nagrania`.
</details>

---

## 🇬🇧 English

Is your console (PlayStation, Xbox, Switch…) plugged into your PC with a jack / AUX cable and Windows sees it as a microphone?
Then you probably hear **hiss, whine and buzzing** – a ground loop plus USB interference.
**PureAux** captures that input, cleans it in real time and plays it on your headphones or speakers.

<p align="center"><img src="docs/screenshot-en.png" width="620" alt="PureAux main window in light mode with English interface"></p>

- 🚪 **Noise gate** – cuts hiss in silence and leaves game sound untouched; set the threshold with a slider, by dragging the line on the meter or *automatically*
- 📢 **Whine removal** – 3 seconds of silence and the app finds the whine by itself, then notches it out
- 👀 **See what every setting does** – live *before / after filters* preview, over time and by frequency
- 🔇 **Mute** – a button, the **M** key or the global **Ctrl+Shift+M** shortcut that works in games too
- 🎚️ **Equalizer and channels** – bass / mid / treble, mono or a single channel when you hear the console in one ear only
- 💾 **Remembers everything** – devices, volume and filters come back every time you start
- 🪶 **Local and private** – no accounts, no internet, no telemetry; free and open source

### 📥 Install

1. Download **[PureAux-Setup.exe](../../releases/latest/download/PureAux-Setup.exe)**.
2. Run it and click **Install** – no admin rights needed, shortcuts are created for you.

The file isn't code-signed, so Windows may say “Unknown publisher” → **More info → Run anyway**.

**Update:** download and run the newer installer (your settings are kept).
**Uninstall:** *Windows Settings → Apps → PureAux*.

<details><summary>Other ways: portable · one command · from source</summary>

Portable: download [**`PureAux.zip`**](../../releases/latest/download/PureAux.zip), extract it somewhere permanent and run `PureAux.exe`.

One command in **cmd** or **PowerShell** (install and update):

```cmd
powershell -ExecutionPolicy Bypass -c "irm https://raw.githubusercontent.com/Grayekk/pureaux/main/install.ps1 | iex"
```

Uninstall with a command (app, shortcuts, settings):

```cmd
powershell -ExecutionPolicy Bypass -c "irm https://raw.githubusercontent.com/Grayekk/pureaux/main/uninstall.ps1 | iex"
```

From source (Python 3.10+):

```cmd
pip install -r requirements.txt
python pureaux.py
```

</details>

### 🚀 Getting started

1. Pick the **Input** your console is on (e.g. *Line In* or *Microphone*) and the **Monitoring** output.
2. Click **Start** (after that it starts by itself).
3. Make the game silent (e.g. pause in a menu without music) and click **Detect whine**.
4. In the same silence click **Set threshold automatically** in the *Noise gate* card – or drag the threshold line on the gate bar
   just above the noise bar. When nothing plays, the gate is *closed* and the noise is gone.
5. Done – everything is saved automatically.

### ✨ What it does

| | |
|---|---|
| 🚪 **Noise gate** | lets sound through only above the threshold: opens in 2 ms, 6 dB hysteresis; threshold, reduction (up to full), hold, release |
| 📈 **Threshold follows the noise** | optional: the gate tracks the noise level, so you don't have to set it again after changing the console volume |
| 📢 **Whine removal** | finds up to 6 steady tones (e.g. 360 Hz and its multiples) and removes them with ~40 Hz wide notch filters – the rest of the sound stays |
| 🌙 **Night mode** | compressor: quiet sounds louder, explosions softer |
| 〰️ **Remove rumble** | high-pass below 40 Hz for hum and DC |
| 🎚️ **Equalizer** | bass (120 Hz), mid (1 kHz), treble (6 kHz), ±12 dB |
| 🎧 **Channels** | stereo, mono, left only, right only, swap sides |
| 🔊 **Volume in %** | 0–400% with 50–300% buttons, mute (**M** in the window, **Ctrl+Shift+M** anywhere), limiter against clipping |
| 📊 **L/R meters** | live level with the threshold line and gate state (open / closed) |
| 👀 **Before / after preview** | *Over time*: last 6 s – gray is the input, colored is what you hear, dashed is the threshold. *Frequencies*: spectrum with removed whine marked. Change a setting → the preview switches to the view that shows its effect |
| ⏺️ **Recording** | one-click recording to WAV |
| 🎨 **Appearance** | dark / light / system mode, 10 rainbow colors, basic colors or any custom color |
| 🌍 **Language** | Polish / English / system, no restart |
| 🔌 **Resilience** | if the device disconnects, PureAux reconnects by itself |

> [!TIP]
> **Still hearing the buzz?** Hardware fixes it best: a **3.5 mm ground loop isolator** between the cable and the PC.
> For free: move the mouse to another USB port (ideally on the back of the PC) or plug the console and PC into the same power strip.

### ❓ FAQ

<details><summary>I can't hear anything</summary>

Check that mute is off (red *Muted* button, **M** / **Ctrl+Shift+M**) and that the right input is selected.
If the meter moves but there's no sound, pick another device under **Monitoring**.
</details>

<details><summary>The gate cuts quiet game sounds</summary>

Move the **Threshold** left (drag the line on the gate bar) or increase **Hold** and **Release**.
</details>

<details><summary>I hear it in one ear only</summary>

**Tone & channels → Channels → Mono (both ears)**. Often the jack plug isn't pushed all the way in or the cable is mono.
</details>

<details><summary>The sound is delayed / crackles</summary>

**Devices → Buffer latency**: *Low* = less delay, *Safe* = no crackling on slower PCs. The filters add no delay of their own.
</details>

<details><summary>Where are the settings and recordings?</summary>

Settings: `%APPDATA%\PureAux\config.json`. Recordings: `Documents\PureAux - nagrania`.
</details>

---

## 🛠️ Jak to działa · How it works

Wszystko w dziedzinie czasu, bez dodatkowego opóźnienia: filtry notch (`scipy.signal.iirnotch`, Q = max(30, f/40)) na
tonach wykrytych z uśrednionego widma (FFT 16384, wyróżnienie > 12 dB ponad medianę tła) → opcjonalny górnoprzepustowy 40 Hz →
bramka szczytowa (atak 2 ms, histereza 6 dB, przytrzymanie, wykładnicze zamykanie; opcjonalnie próg = najniższy szczyt szumu z okien 0,5 s + zapas) →
korektor (filtry RBJ: półka 120 Hz, szczyt 1 kHz, półka 6 kHz) → opcjonalny kompresor → głośność / wyciszenie → ogranicznik.

Everything runs in the time domain with no added delay: notch filters (`scipy.signal.iirnotch`, Q = max(30, f/40)) on
tones found in the averaged spectrum (16384-point FFT, prominence > 12 dB over the median background) → optional 40 Hz high-pass →
peak noise gate (2 ms attack, 6 dB hysteresis, hold, exponential release; optional threshold = lowest noise peak of 0.5 s windows + margin) →
equalizer (RBJ biquads: 120 Hz shelf, 1 kHz peak, 6 kHz shelf) → optional compressor → volume / mute → limiter.
Written in Python: `numpy`, `scipy`, `sounddevice`, `tkinter`.

## 📄 Licencja · License

[MIT](LICENSE) © 2026 Grayekk
