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
  <a href="../../releases/latest/download/PureAux.zip"><img src="https://img.shields.io/badge/%E2%AC%87%20Pobierz%20%C2%B7%20Download-PureAux.zip-5B6CFF?style=for-the-badge" alt="Pobierz / Download PureAux.zip"></a>
</p>

<p align="center">
  <img src="docs/colors.gif" width="760" alt="PureAux w różnych kolorach akcentu, w trybie ciemnym i jasnym">
</p>

<p align="center">
  🇵🇱 <a href="#-polski"><b>Polski</b></a> &nbsp;·&nbsp; 🇬🇧 <a href="#-english"><b>English</b></a>
</p>

---

## 🇵🇱 Polski

Masz konsolę (PlayStation, Xbox, Switch…) podłączoną do komputera kablem jack / AUX i Windows widzi ją jako mikrofon?
Pewnie słyszysz **syk, pisk i brzęczenie, które rośnie, gdy ruszasz myszką**. To pętla masy i zakłócenia z USB.
**PureAux** przechwytuje dźwięk z tego wejścia, czyści go na żywo i puszcza na słuchawki albo głośniki.

- 🎧 **Raz uczysz, zawsze czysto** – wyciszasz konsolę, klikasz *Naucz się szumu*, program zapamiętuje „odcisk” szumu
- 🖱️ **Łapie zakłócenia od myszki** – podczas nauki ruszasz myszką, a PureAux potem wycina te skoki szumu
- 🔊 **Brzmi tak samo przy każdej głośności** – filtr sam dopasowuje się, gdy zmieniasz głośność konsoli albo Windowsa
- 💾 **Pamięta urządzenie** – przy każdym uruchomieniu to samo wejście i wyjście, startuje od razu
- 🪶 **Lokalnie i prywatnie** – bez kont, bez internetu, bez telemetrii; darmowy i open source

<table>
  <tr>
    <td align="center" valign="top"><img src="docs/screenshot-pl.png" width="520" alt="Główne okno PureAux: urządzenia, filtr szumów, odsłuch i podgląd widma"><br><sub>Główne okno</sub></td>
    <td align="center" valign="top"><img src="docs/appearance-pl.png" width="300" alt="Okno Wygląd: tryb ciemny / jasny / systemowy, kolory tęczy i podstawowe, język"><br><sub>Wygląd – tryb, kolor, język</sub></td>
  </tr>
</table>

### 📥 Instalacja – jedna komenda

Wklej w **cmd** albo **PowerShell** (bez uprawnień administratora):

```cmd
powershell -ExecutionPolicy Bypass -c "irm https://raw.githubusercontent.com/Grayekk/pureaux/main/install.ps1 | iex"
```

Instaluje do `%LOCALAPPDATA%\Programs\PureAux`, dodaje skrót w menu Start i na pulpicie, uruchamia aplikację.
Ponowne uruchomienie tej komendy = aktualizacja (ustawienia i profil szumu zostają).

<details><summary>Odinstalowanie · instalacja ręczna · uruchomienie ze źródeł</summary>

Odinstalowanie (aplikacja, skróty, ustawienia):

```cmd
powershell -ExecutionPolicy Bypass -c "irm https://raw.githubusercontent.com/Grayekk/pureaux/main/uninstall.ps1 | iex"
```

Ręcznie: pobierz z [**Releases**](../../releases/latest) plik **`PureAux.zip`**, wypakuj w stałe miejsce i uruchom
`PureAux.exe`. Plik nie jest podpisany certyfikatem – SmartScreen może pokazać „Nieznany wydawca” →
**Więcej informacji → Uruchom mimo to**.

Ze źródeł (Python 3.10+):

```cmd
pip install -r requirements.txt
python pureaux.py
```

</details>

### 🚀 Jak zacząć

1. **Wejście** – wybierz urządzenie, pod którym jest konsola (np. *Line In* albo *Mikrofon*), i **Odsłuch** – gdzie ma grać.
2. Kliknij **Start**.
3. Wycisz konsolę (pauza w menu bez muzyki), wybierz **czas nauki** (10–30 s) i kliknij **Naucz się szumu**.
   Z włączonym *Łap też zakłócenia* w trakcie nauki **ruszaj myszką, klikaj i przewijaj**.
4. Gotowe – profil zapisuje się na stałe i działa po każdym uruchomieniu.

### ✨ Co potrafi

| | |
|---|---|
| 🧠 **Redukcja szumu** | filtr Wienera z estymatorem *decision-directed* – usuwa syk bez „metalicznego”, migoczącego szumu |
| 🖱️ **Zakłócenia od myszki / USB** | nauka zapamiętuje też chwilowe skoki szumu; w testach zakłócenia od myszki są ściszane o ok. 47 dB |
| 🤫 **Bramka ciszy** | gdy z konsoli nic nie gra, wycisza resztki; otwiera się natychmiast, więc nie ucina dźwięku gry |
| 📢 **Wycinanie pisków** | sam znajduje piski (tony) w szumie i wycina je na stałe |
| 〰️ **Dudnienie** | filtr poniżej 40 Hz na buczenie i prąd stały |
| 📈 **Zmiany głośności** | śledzi poziom szumu na bieżąco, więc filtr brzmi tak samo po zmianie głośności |
| 🔊 **Głośność w %** | 0–400% z szybkimi przyciskami 50 / 100 / 150 / 200 / 300%, ogranicznik przed przesterowaniem |
| ⏺️ **Nagrywanie** | zapis czystego dźwięku do WAV jednym kliknięciem |
| 📊 **Podgląd** | wskaźniki poziomu i widmo na żywo: wejście, szacowany szum, dźwięk po filtrze |
| 🎨 **Wygląd** | tryb ciemny / jasny / systemowy, 10 kolorów tęczy, kolory podstawowe albo dowolny własny |
| 🌍 **Język** | polski / angielski / jak w systemie, bez restartu |
| 🔌 **Odporność** | gdy urządzenie się rozłączy, PureAux sam próbuje je podłączyć z powrotem |

> [!TIP]
> **Szum dalej przebija?** Najpewniej usunie go sprzęt: **izolator pętli masy na jack 3,5 mm** (ok. 20–40 zł)
> wpięty między kabel a komputer. Za darmo: przepnij myszkę do innego portu USB (najlepiej z tyłu komputera)
> albo podłącz konsolę i komputer do tej samej listwy.

### ❓ Pytania

<details><summary>Dźwięk jest opóźniony</summary>

Ustaw **Opóźnienie bufora → Niskie**. Filtr dodaje ok. 16 ms, reszta to bufor i sterownik (razem zwykle 40–100 ms).
</details>

<details><summary>Trzeszczy albo przerywa</summary>

Ustaw **Opóźnienie bufora → Bezpieczne**.
</details>

<details><summary>Muzyka brzmi „pod wodą”</summary>

Zmniejsz **Siłę filtra** albo **Maks. wyciszenie szumu** (np. 15–20 dB).
</details>

<details><summary>Gdzie są ustawienia i nagrania?</summary>

Ustawienia i profil szumu: `%APPDATA%\PureAux\config.json`. Nagrania: `Dokumenty\PureAux - nagrania`.
</details>

---

## 🇬🇧 English

Is your console (PlayStation, Xbox, Switch…) plugged into your PC with a jack / AUX cable and Windows sees it as a microphone?
Then you probably hear **hiss, whine and a buzz that gets louder when you move the mouse** – a ground loop plus USB interference.
**PureAux** captures that input, cleans it in real time and plays it on your headphones or speakers.

- 🎧 **Learn once, clean forever** – mute the console, click *Learn noise*, the app remembers the noise fingerprint
- 🖱️ **Catches mouse interference** – move the mouse while it learns and PureAux removes those noise bursts later
- 🔊 **Sounds the same at any volume** – the filter follows volume changes on the console or in Windows
- 💾 **Remembers your device** – same input and output every time, starts right away
- 🪶 **Local and private** – no accounts, no internet, no telemetry; free and open source

<table>
  <tr>
    <td align="center" valign="top"><img src="docs/screenshot-en.png" width="520" alt="PureAux main window in light mode: devices, noise filter, monitoring and live spectrum"><br><sub>Main window</sub></td>
    <td align="center" valign="top"><img src="docs/appearance-en.png" width="300" alt="Appearance window: dark / light / system mode, rainbow and basic accent colors, language"><br><sub>Appearance – mode, color, language</sub></td>
  </tr>
</table>

### 📥 Install – one command

Paste into **cmd** or **PowerShell** (no admin rights needed):

```cmd
powershell -ExecutionPolicy Bypass -c "irm https://raw.githubusercontent.com/Grayekk/pureaux/main/install.ps1 | iex"
```

Installs to `%LOCALAPPDATA%\Programs\PureAux`, adds Start menu and desktop shortcuts and launches the app.
Run the same command again to update (your settings and noise profile are kept).

<details><summary>Uninstall · manual install · run from source</summary>

Uninstall (app, shortcuts, settings):

```cmd
powershell -ExecutionPolicy Bypass -c "irm https://raw.githubusercontent.com/Grayekk/pureaux/main/uninstall.ps1 | iex"
```

Manual: download **`PureAux.zip`** from [**Releases**](../../releases/latest), extract it somewhere permanent and run
`PureAux.exe`. The file isn't code-signed – SmartScreen may say “Unknown publisher” → **More info → Run anyway**.

From source (Python 3.10+):

```cmd
pip install -r requirements.txt
python pureaux.py
```

</details>

### 🚀 Getting started

1. Pick the **Input** your console is on (e.g. *Line In* or *Microphone*) and the **Monitoring** output.
2. Click **Start**.
3. Mute the console (pause in a menu without music), choose a **learning time** (10–30 s) and click **Learn noise**.
   With *Also catch interference* on, **move the mouse, click and scroll** while it learns.
4. Done – the profile is saved and used every time you start the app.

### ✨ What it does

| | |
|---|---|
| 🧠 **Noise reduction** | Wiener filter with a *decision-directed* estimator – removes hiss without “metallic”, twinkling artifacts |
| 🖱️ **Mouse / USB interference** | learning also captures short noise bursts; in tests mouse interference is reduced by about 47 dB |
| 🤫 **Silence gate** | mutes leftovers when nothing is playing; opens instantly so game sound isn't cut |
| 📢 **Whine removal** | finds tonal whine in the noise and notches it out |
| 〰️ **Rumble** | high-pass below 40 Hz for hum and DC |
| 📈 **Volume changes** | tracks the noise level live, so the filter sounds the same after a volume change |
| 🔊 **Volume in %** | 0–400% with 50 / 100 / 150 / 200 / 300% quick buttons and a limiter against clipping |
| ⏺️ **Recording** | one-click recording of the clean sound to WAV |
| 📊 **Preview** | level meters and live spectrum: input, estimated noise, filtered sound |
| 🎨 **Appearance** | dark / light / system mode, 10 rainbow colors, basic colors or any custom color |
| 🌍 **Language** | Polish / English / system, no restart |
| 🔌 **Resilience** | if the device disconnects, PureAux reconnects by itself |

> [!TIP]
> **Still hearing the buzz?** Hardware fixes it best: a **3.5 mm ground loop isolator** between the cable and the PC.
> For free: move the mouse to another USB port (ideally on the back of the PC) or plug the console and PC into the same power strip.

### ❓ FAQ

<details><summary>The sound is delayed</summary>

Set **Buffer latency → Low**. The filter adds about 16 ms; the rest is the buffer and driver (usually 40–100 ms in total).
</details>

<details><summary>Crackling or dropouts</summary>

Set **Buffer latency → Safe**.
</details>

<details><summary>Music sounds “underwater”</summary>

Lower **Filter strength** or **Max noise reduction** (e.g. 15–20 dB).
</details>

<details><summary>Where are the settings and recordings?</summary>

Settings and noise profile: `%APPDATA%\PureAux\config.json`. Recordings: `Documents\PureAux - nagrania`.
</details>

---

## 🛠️ Jak to działa · How it works

STFT (1024 / 256, sqrt-Hann) → filtr Wienera z estymatorem a-priori SNR *decision-directed* (Ephraim–Malah) →
profil szumu z nauki (średnia + 99. percentyl skoków) skalowany śledzeniem minimum (*minimum statistics*) →
wycinanie tonów → bramka ciszy → ogranicznik. Napisane w Pythonie: `numpy`, `scipy`, `sounddevice`, `tkinter`.

STFT (1024 / 256, sqrt-Hann) → Wiener filter with a decision-directed a-priori SNR estimator (Ephraim–Malah) →
learned noise profile (mean + 99th percentile of bursts) scaled by minimum-statistics tracking →
tonal notches → silence gate → limiter. Written in Python: `numpy`, `scipy`, `sounddevice`, `tkinter`.

## 📄 Licencja · License

[MIT](LICENSE) © 2026 Grayekk
