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

- 🚪 **Bramka szumów** – wycina szum i trzaski tylko w ciszy, dźwięku gry nie rusza; próg ustawiasz suwakiem, przeciągnięciem na mierniku albo jednym kliknięciem *automatycznie*
- 🎛️ **Wszystko do dostosowania** – próg, wyciszenie, przytrzymanie i zamykanie bramki; każdy filtr włączasz osobno
- 🧠 **Redukcja szumu z nauką (opcjonalna)** – gdy chcesz usuwać syk także w trakcie gry; łapie też zakłócenia od myszki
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
3. Wycisz konsolę na chwilę i kliknij **Ustaw próg automatycznie** w karcie *Bramka szumów* – albo przeciągnij linię
   progu na mierniku tuż nad pasek szumu. Gdy z konsoli nic nie leci, bramka jest *zamknięta* i szum znika.
4. *(Opcjonalnie)* Syk przeszkadza też w trakcie gry? Włącz **Redukcję szumu**, wycisz konsolę i kliknij
   **Naucz się szumu**. Zacznij od łagodnych ustawień – mocne mogą stłumić dźwięk gry.
5. Gotowe – wszystkie ustawienia zapisują się same i wracają po każdym uruchomieniu.

### ✨ Co potrafi

| | |
|---|---|
| 🚪 **Bramka szumów** | wycina dźwięk tylko w ciszy; próg, wyciszenie (do całkowitego), przytrzymanie, zamykanie; miernik na żywo z linią progu; *patrzy do przodu*, więc nie ucina początków dźwięku gry |
| 🧠 **Redukcja szumu** *(opcjonalna)* | filtr Wienera z estymatorem *decision-directed* – usuwa syk także w trakcie gry, bez „metalicznego” szumu |
| 🖱️ **Zakłócenia od myszki / USB** | nauka zapamiętuje też chwilowe skoki szumu; w testach zakłócenia od myszki są ściszane o ok. 47 dB |
| 📢 **Wycinanie pisków** | po nauce szumu sam znajduje piski (tony) i wycina je na stałe |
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

<details><summary>Dźwięk gry jest stłumiony / brzmi „pod wodą”</summary>

Wyłącz **Redukcję szumu** i zostaw samą **Bramkę szumów** – ona nie rusza dźwięku, gdy gra gra.
Jeśli chcesz redukcję, zmniejsz **Siłę filtra** i **Maks. wyciszenie szumu**.
</details>

<details><summary>Bramka ucina ciche dźwięki gry</summary>

Obniż **Próg** (przeciągnij linię w lewo) albo wydłuż **Przytrzymanie** i **Zamykanie**.
</details>

<details><summary>Gdzie są ustawienia i nagrania?</summary>

Ustawienia i profil szumu: `%APPDATA%\PureAux\config.json`. Nagrania: `Dokumenty\PureAux - nagrania`.
</details>

---

## 🇬🇧 English

Is your console (PlayStation, Xbox, Switch…) plugged into your PC with a jack / AUX cable and Windows sees it as a microphone?
Then you probably hear **hiss, whine and a buzz that gets louder when you move the mouse** – a ground loop plus USB interference.
**PureAux** captures that input, cleans it in real time and plays it on your headphones or speakers.

- 🚪 **Noise gate** – cuts hiss and clicks only in silence and leaves game sound alone; set the threshold with a slider, by dragging on the meter or *automatically* in one click
- 🎛️ **Fully adjustable** – gate threshold, reduction, hold and release; every filter can be turned on separately
- 🧠 **Learned noise reduction (optional)** – when you want hiss removed even while the game plays; also catches mouse interference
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
3. Mute the console for a moment and click **Set threshold automatically** in the *Noise gate* card – or drag the
   threshold line on the meter just above the noise bar. When nothing plays, the gate is *closed* and the noise is gone.
4. *(Optional)* Hiss bothers you during gameplay too? Turn on **Noise reduction**, mute the console and click
   **Learn noise**. Start gentle – strong settings can muffle game sound.
5. Done – all settings are saved automatically and come back every time you start the app.

### ✨ What it does

| | |
|---|---|
| 🚪 **Noise gate** | cuts sound only in silence; threshold, reduction (up to full), hold, release; live meter with threshold line; *looks ahead*, so game sound onsets aren't cut |
| 🧠 **Noise reduction** *(optional)* | Wiener filter with a *decision-directed* estimator – removes hiss even during gameplay, without “metallic” artifacts |
| 🖱️ **Mouse / USB interference** | learning also captures short noise bursts; in tests mouse interference is reduced by about 47 dB |
| 📢 **Whine removal** | after learning the noise, finds tonal whine and notches it out |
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

<details><summary>Game sound is muffled / sounds “underwater”</summary>

Turn off **Noise reduction** and keep just the **Noise gate** – it doesn't touch the sound while the game plays.
If you want reduction, lower **Filter strength** and **Max noise reduction**.
</details>

<details><summary>The gate cuts quiet game sounds</summary>

Lower the **Threshold** (drag the line left) or increase **Hold** and **Release**.
</details>

<details><summary>Where are the settings and recordings?</summary>

Settings and noise profile: `%APPDATA%\PureAux\config.json`. Recordings: `Documents\PureAux - nagrania`.
</details>

---

## 🛠️ Jak to działa · How it works

Bramka szumów z wyprzedzeniem (RMS 5 ms, histereza, przytrzymanie) · STFT (1024 / 256, sqrt-Hann) → filtr Wienera z estymatorem a-priori SNR *decision-directed* (Ephraim–Malah) →
profil szumu z nauki (średnia + 99. percentyl skoków) skalowany śledzeniem minimum (*minimum statistics*) →
wycinanie tonów → ogranicznik. Napisane w Pythonie: `numpy`, `scipy`, `sounddevice`, `tkinter`.

STFT (1024 / 256, sqrt-Hann) → Wiener filter with a decision-directed a-priori SNR estimator (Ephraim–Malah) →
learned noise profile (mean + 99th percentile of bursts) scaled by minimum-statistics tracking →
tonal notches → look-ahead noise gate (5 ms RMS, hysteresis, hold) → limiter. Written in Python: `numpy`, `scipy`, `sounddevice`, `tkinter`.

## 📄 Licencja · License

[MIT](LICENSE) © 2026 Grayekk
