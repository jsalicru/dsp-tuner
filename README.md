# DSP Tuner

A replacement tuning app for the **JBL 8-channel car DSP** (the one sold with "JBL DSP Software" v2.8.2, built by Haoke/XiongQi). It runs natively on **macOS, Windows and Linux**, doesn't need airplane mode, and adds **automatic tuning** with a measurement mic or **your phone**.

![Tune page](docs/screenshot-tune.png)

## Download

Get the latest build from the **[Releases page](../../releases/tag/latest)**.

| | File | Install |
|---|---|---|
| **Mac** (Apple Silicon) | `DSP-Tuner-Mac-Installer.pkg` | Double-click it, then press **Continue** and **Install**. DSP Tuner goes into Applications. (`DSP-Tuner-Mac.dmg` is the same app as a drag-to-Applications disk image.) |
| **Windows** 10/11 (64-bit) | `DSP-Tuner-Setup.exe` | Run it and follow the wizard. It adds a Start menu entry, an optional desktop icon, and an uninstaller in Apps & Features. |
| **Linux** (64-bit Intel/AMD: Ubuntu 22.04+, Fedora, Mint, …) | `DSP-Tuner-Linux-x86_64.AppImage` | One file, nothing to install. Make it executable (right-click → Properties → Allow executing, or `chmod +x DSP-Tuner-Linux-x86_64.AppImage`) and double-click it. |

**First launch warnings.** The apps aren't signed with a paid Apple or Microsoft certificate, so each system warns you once.

- **Mac:** if macOS says the installer or the app can't be opened, go to System Settings → Privacy & Security, scroll down, and click **Open Anyway** next to the message about DSP Tuner. On macOS 14 and older you can instead right-click the file and choose **Open**.
- **Windows:** if SmartScreen says "Windows protected your PC", click **More info**, then **Run anyway**.

**USB driver.** The DSP talks over a CH340 USB-serial chip.

- **Mac:** nothing to install. macOS (Big Sur and later) has the driver built in, and the DSP shows up as `/dev/cu.usbserial-…` or `/dev/cu.wchusbserial…`. You don't need Parallels.
- **Linux:** the driver is built into the kernel, but you may need these one-time fixes:
  - Give your user access to serial ports, then log out and back in: `sudo usermod -aG dialout $USER` (on Arch: `uucp` instead of `dialout`).
  - On Ubuntu and Mint, the braille-display service **brltty** grabs CH340 adapters, so the DSP disappears right after you plug it in. If you don't use a braille display, remove it: `sudo apt remove brltty`.
  - If the AppImage won't start on Ubuntu 22.04 or newer, install FUSE 2: `sudo apt install libfuse2` (24.04: `libfuse2t64`).
- **Windows:** install the CH340 driver once. It's the `usb drive.EXE` that came with the DSP software, or "CH341SER" from the chip maker, WCH.

## Why the old app needed airplane mode

The old app doesn't use the internet at all. Its driver (`XiongQiDSPToolDll.dll`) looks for the DSP by trying `COM1`, `COM2`, … one after another until something answers. Bluetooth serial ports, including the ones Parallels passes through from a Mac, can hang when they're opened, so the app stalls before it ever reaches the DSP. Airplane mode turns Bluetooth off, and the DSP is then the only port left.

DSP Tuner finds the DSP by the USB ID of its CH340 adapter and skips Bluetooth ports, so Bluetooth can stay on.

## Features

- **Outputs:** level, mute, 180° phase, delay (ms, with the matching distance in cm and inches), high-pass and low-pass (6–48 dB/oct), and a speaker role for each of the 8 outputs.
- **31-band EQ** per output (frequency, gain and Q), with a live response plot.
- **Input mixer:** route the 6 analog and 2 digital inputs to the 8 outputs.
- **Auto-tune** with a mic. It sets time alignment, levels, polarity at each crossover, safe crossovers, and up to 31 EQ bands per output (details below).
- **Presets tab:** the DSP's 8 memory slots, read automatically when you connect. Load a slot, save the current tune to a slot (with a name up to 10 letters), rename or delete a slot. Saved slots live in the DSP and work without the computer.
- **Import / export files:** keep a whole tune as a `.json` file on your computer (Presets tab or File menu), to back it up or share it.
- **Simulator:** pick "Simulator (virtual car, no hardware)" in the device list to try everything without the DSP.
- **USB log:** every message to and from the DSP is logged on the Log tab. **Save log and show file** (Log tab, Presets tab, or File menu) saves it to `Documents/DSP Tuner logs` and opens the folder with the file selected, ready to attach to a message.

![Presets tab](docs/screenshot-presets.png)

## Auto-tune

![Auto-tune](docs/screenshot-autotune.png)

1. **Safe crossovers.** Crossovers are set from the speaker roles first. Tweeters always get at least a 2 kHz high-pass before any sound is played.
2. **Measure.** A sweep plays through each speaker on its own while the mic records it.
3. **Compute.** The app works out time alignment, level matching, polarity at each crossover, and an EQ for each output. The EQ never boosts more than you allow, and it doesn't chase deep acoustic dips that EQ can't fix.
4. **Review.** You see a before/after prediction at the listening position and a plan for each channel. **Nothing changes on the DSP until you press Apply.** Your old settings come back as soon as measuring is done.
5. **Choose a sound.** Pick a target (Flat, Balanced, Bass lover, Vocal, Bright) and set the bass boost and treble tilt.

### Microphone options

| Mic | How | Accuracy |
|---|---|---|
| **USB measurement mic** (miniDSP UMIK-1 or similar) | Pick it as the input and load its calibration file. | Best. Calibrated across the full range. |
| **Phone over Wi-Fi** (iPhone or Android), Mac, Windows and Linux | Pick "Phone over Wi-Fi" as the input and scan the QR code (see below). | About ±2 dB from 60 Hz to 10 kHz. |
| **iPhone as a Continuity mic**, Mac only | macOS Ventura or later, iPhone XR or newer, same Apple ID. The iPhone shows up as an input ("…iPhone Microphone"). | Same as above. |

With a phone, the app leaves deep bass and the top octave alone, because phone mics aren't calibrated there. Phone accuracy is plenty for time alignment, levels, polarity and midrange EQ.

### Using your phone as the mic (iPhone or Android)

<img src="docs/screenshot-phone-page.png" width="260" align="right" alt="Phone mic page">

1. Put the phone and the computer on the **same Wi-Fi**. If there's no Wi-Fi in the car, try joining the computer to the phone's hotspot.
2. In the Auto-tune tab, set **Input** to **Phone over Wi-Fi (iPhone or Android)**. A QR code appears.
3. Scan it with the phone's camera. It opens a page in Safari or Chrome.
4. The phone warns that the connection isn't private. That's expected, because the app uses its own certificate on your local network. On an iPhone, tap **Show Details → visit this website**. On Android, tap **Advanced → Proceed**. You only do this once.
5. Tap **Start microphone** and allow the mic. The computer shows the phone as connected, with its sound level.
6. Put the phone where your head is in the driver's seat, with its bottom mic pointing at the roof. Keep the page open with the screen on.
7. On an iPhone, open Control Center and set **Mic Mode** to **Standard** or **Wide Spectrum**, not Voice Isolation.

On Windows, the first time you pick the phone mic, Windows Firewall asks whether DSP Tuner may use the network. Allow it on **private networks**. On Linux with a firewall turned on (for example `ufw`), allow the port shown in the address, usually 8765: `sudo ufw allow 8765/tcp`.

**How it stays accurate over Wi-Fi.** Wi-Fi lag changes from moment to moment, so every measurement plays two sweeps in one recording: first through a reference speaker, then through the speaker being measured. Timing is taken between the two sweeps inside the same recording, so the lag cancels out. Each audio packet carries its sample position from the phone's audio clock, so the recording is rebuilt exactly even if packets arrive late or out of order.

![Phone mic in the app](docs/screenshot-phone-mic.png)

### Getting the sweep into the DSP

The easiest way is to pair the computer with the DSP's **Bluetooth input** and pick it as the **Output** in the Auto-tune tab. A cable from the computer's headphone jack into the DSP's low-level input also works. Either way the latency stays fixed during a session, so time alignment comes out right.

If the mic and the output are different audio devices on a Mac and you get an audio error, create an Aggregate Device in Audio MIDI Setup that combines them, and pick it for both. The phone mic doesn't need this.

The Auto-tune tab walks you through it in three numbered steps: microphone, playback, and sound. A progress bar shows each speaker as it's measured. Limits such as maximum boost are under **Show advanced options**.

### Before you measure

Engine off, doors closed, car quiet, and head unit volume **low**. Start low and raise the sweep level only if the mic level is too quiet.

## First test with the real DSP

![Welcome screen](docs/screenshot-welcome.png)

With the car on and USB connected, open DSP Tuner. The welcome screen says **DSP found** when it sees the USB adapter. Press **Connect**. All settings are read back from the DSP. If the values match what the old app shows, the protocol is confirmed for your unit. If something doesn't respond, save the USB log on the Log tab and share it.

From source, you can also run:

```
python -m dsptuner.cli probe
```

This connects, reads every setting back, prints them, and saves `dsp-usb-log.txt`.

## How the protocol was worked out

Everything about the protocol came from reading the vendor files. The vendor code was never run. See [`dsptuner/protocol.py`](dsptuner/protocol.py) for the frame format and the full command table.

| Item | Confidence |
|---|---|
| Frame format, checksum, 115200 baud, connect/handshake, command numbers | High (read directly from the DLL) |
| Encoding of volume, levels, EQ (freq/gain/Q), crossover frequencies and slopes, delay | High (from the vendor UI code) |
| Filter-type codes (Butterworth/Linkwitz/Bessel), speaker-assign codes | Unconfirmed, so the app leaves them as the DSP reports them |
| Preset slots: recall/save/delete commands, slot map bits, slot names | High (read directly from the DLL and the vendor app's code) |
| Settings arrive in 4 pages; the app asks for each page as the vendor DLL does | High (from the DLL's receive handler) |
| Which page carries the slot list, and whether the DSP sends a recalled slot's settings by itself | Unconfirmed. The app reads everything again after a recall to be safe |
| How the DSP answers each setter | Unconfirmed until the first hardware test (the USB log will show it) |

## Run from source

Requires Python 3.9 or newer.

```
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt      # Windows: .venv\Scripts\pip
.venv/bin/python -m dsptuner
```

On a Mac you can also double-click `packaging/run_mac.command`.

## Builds and releases

Every push to `main` runs [GitHub Actions](.github/workflows/build.yml), which does four things:

1. Runs the tests.
2. Builds the Mac, Windows and Linux apps with PyInstaller.
3. Opens each built app once to check it starts.
4. Packages them as `DSP-Tuner-Mac.dmg`, `DSP-Tuner-Setup.exe` (Inno Setup) and `DSP-Tuner-Linux-x86_64.AppImage`, and publishes them to the [latest release](../../releases/tag/latest).

To build locally, run `packaging/build_mac.sh` on a Mac or `packaging\build_windows.bat` on Windows.

## Tests

```
pip install pytest && python -m pytest -q
```

The tests cover:

- frame encoding against the vendor format and the parser
- a full handshake and state sync with the simulated DSP
- EQ fitting
- sweep deconvolution and timing
- the phone-mic link (HTTPS upload, out-of-order packets, and reference timing through a simulated phone with network lag)
- a complete auto-tune of the virtual car
