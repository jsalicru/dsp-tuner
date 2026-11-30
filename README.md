# DSP Tuner

A replacement tuning app for the **JBL 8-channel car DSP** (the one sold with "JBL DSP Software" v2.8.2, built by Haoke/XiongQi). It runs natively on macOS and Windows and adds automatic tuning with a measurement mic.

## Why the old app needed airplane mode

The old app doesn't use the internet. Its driver (`XiongQiDSPToolDll.dll`) tries `COM1`, `COM2`, … one after another until a DSP answers. Bluetooth serial ports, including the ones Parallels passes through from a Mac, can hang when they're opened, so the app stalls before it reaches the DSP. Airplane mode turns Bluetooth off, and the DSP is then the only port left. DSP Tuner finds the DSP by the USB ID of its CH340 adapter and skips Bluetooth ports.

## What it does

- **Outputs:** level, mute, 180° phase, delay (ms), high-pass and low-pass (6–48 dB/oct), and a speaker role for each of the 8 outputs.
- **EQ:** all 31 bands per output (frequency, gain and Q), with a response plot.
- **Input mixer:** routes the 6 inputs to the 8 outputs.
- **Auto-tune:** works in five steps.
  1. Sets safe crossovers from the speaker roles. Tweeters always get at least a 2 kHz high-pass before any sound is played.
  2. Plays a sweep through each speaker on its own and records it with your mic.
  3. Works out time alignment, level matching, polarity at each crossover, and up to 31 EQ bands per output. The EQ never boosts more than you allow and doesn't chase deep acoustic dips.
  4. Shows a before/after prediction at your listening position. **Nothing changes on the DSP until you press Apply.** Your old settings are restored as soon as measuring is done.
  5. You pick a sound target (Flat, Balanced, Bass lover, Vocal, Bright) and set bass boost and treble tilt.
- **Presets:** save and load your whole tune as a `.json` file (File menu).
- **Simulator:** choose "Simulator (virtual car)" in the DSP list to try everything without hardware.
- **USB log:** every message to and from the DSP is logged (Log tab). If something doesn't respond on the real unit, save the log and share it.

## Run it on a Mac

1. Install Python 3.11 or newer from python.org.
2. Double-click `packaging/run_mac.command`. The first run installs what it needs.
   (Or, in Terminal: `python3 -m venv .venv && .venv/bin/pip install -r requirements.txt && .venv/bin/python -m dsptuner`.)

macOS (Big Sur and later) has a built-in driver for the DSP's CH340 USB chip. The DSP shows up as `/dev/cu.usbserial-…` or `/dev/cu.wchusbserial…`. You don't need Parallels or the `usb drive.EXE` installer.

To build a double-clickable `DSP Tuner.app`, run `packaging/build_mac.sh`.

## Run it on Windows

Install the CH340 driver (the `usb drive.EXE` that came with the DSP), install Python, then run `pip install -r requirements.txt` and `python -m dsptuner`. To build a `.exe`, run `packaging\build_windows.bat` on Windows (a Parallels VM works). If this folder is pushed to GitHub, `.github/workflows/build.yml` builds both the Mac app and the Windows app automatically.

## First test with the real DSP

With the car on and USB connected, run:

```
python -m dsptuner.cli probe
```

This connects, reads every setting back, prints them, and saves `dsp-usb-log.txt`. If the values match what the old app shows, the protocol is confirmed for your unit.

## Measuring

- **iPhone as the mic:** with macOS Ventura or later and an iPhone XR or newer signed in to the same Apple ID, your iPhone shows up as an input device ("…iPhone Microphone"). Pick it and the app switches to *Wireless mic* mode automatically. In that mode every speaker is timed against a reference speaker inside the same recording, so wireless lag can't throw off the time alignment. In Control Center, set the iPhone's Mic Mode to **Standard** or **Wide Spectrum**, not Voice Isolation. Accuracy: roughly ±2 dB from 60 Hz to 10 kHz, which is plenty for time alignment, levels, polarity and midrange EQ. The app leaves deep bass and the top octave alone in this mode because phone mics aren't calibrated there. For the best result, use a calibrated USB mic.
- **Mic:** a USB measurement mic (miniDSP UMIK-1 or similar) gives the best results. Load its calibration file in the Auto-tune tab.
- **Getting the sweep into the DSP:** the easiest way is to pair the Mac with the DSP's **Bluetooth input** and pick it as the output device. A cable from the headphone jack into the DSP's low-level input also works. Latency stays fixed for the whole session, so time alignment comes out right either way.
- **Two audio devices:** if you get an audio error when the mic and the output are different devices, create an Aggregate Device in Audio MIDI Setup that combines them, and pick it for both.
- **Setup:** put the mic where your head is in the driver's seat, pointing at the roof. Engine off, doors closed, head unit volume low.

## How the protocol was worked out

Everything about the protocol came from reading the vendor files. The vendor code was never run. See `dsptuner/protocol.py` for the frame format and the full command table.

| Item | Confidence |
|---|---|
| Frame format, checksum, 115200 baud, connect/handshake, command numbers | High (read directly from the DLL) |
| Encoding of volume, levels, EQ (freq/gain/Q), crossover frequencies and slopes, delay | High (from the vendor UI code) |
| Filter-type codes (Butterworth/Linkwitz/Bessel), speaker-assign codes | Unconfirmed, so the app leaves them as the DSP reports them |
| How the DSP answers each setter | Unconfirmed until the first hardware test (the USB log will show it) |

## Tests

```
pip install pytest && pytest -q
```

The tests cover the frame encoding against the vendor format, the parser, a full handshake and state sync with the simulated DSP, EQ fitting, sweep deconvolution and timing, and a complete auto-tune of the virtual car.
