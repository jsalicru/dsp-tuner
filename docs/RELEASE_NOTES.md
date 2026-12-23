## DSP Tuner (latest build)

**Install**
- **Mac:** open `DSP-Tuner-Mac-Installer.pkg` and press Continue, then Install. If macOS says it can't be opened, go to System Settings → Privacy & Security and click **Open Anyway**. (`DSP-Tuner-Mac.dmg` is the same app as a drag-to-Applications disk image.)
- **Linux (x86-64):** download `DSP-Tuner-Linux-x86_64.AppImage`, make it executable (`chmod +x`), and run it. See the README for serial-port permissions.
- **Windows:** run `DSP-Tuner-Setup.exe`. If SmartScreen appears, click **More info → Run anyway**. Install the CH340 USB driver (`usb drive.EXE` from the DSP's software) once.

**What's in this build**
- **Version 0.4.0: safer, more accurate auto-tune.** No sweep plays until the DSP has confirmed the protective crossovers and mutes. With a phone mic, EQ and level matching stay inside the range a phone hears well (45 Hz to 12 kHz). Apply reports whether the DSP confirmed every setting, and the app won't disconnect halfway through a measurement or a send. A settings download that stalls is asked for again.
- Car profiles, speaker locations, linked pairs, sub level, supply voltage and amplifier temperature.
- **Version 0.3.0: connects to the real DSP 4086.** Follows the DSP's handshake (it reports model and firmware, the app confirms the link), sends changes one at a time and waits for the DSP to confirm each one like the original app, changes nothing until all settings are read, and warns if the DSP goes quiet. See docs/PROTOCOL_AUDIT.md.
- **Version 0.2.0: connection fix for Windows.** The app no longer re-programs the USB port many times a second while waiting for the DSP (this could swallow the DSP's reply on Windows' CH340 driver). If the DSP still doesn't answer, it retries with other USB line settings, then saves a log automatically and shows where it is.
- Full control of the JBL 8-channel DSP: levels, mute, phase, delay, crossovers, 31-band EQ per output, input mixer, presets.
- **Presets tab:** the DSP's 8 memory slots appear as soon as you connect. Load, save (with a name), rename and delete slots, like the old app. Import and export tunes as files.
- **Save log and show file** button: saves the USB log to Documents/DSP Tuner logs and shows it in Finder/Explorer, ready to send.
- Reads all 4 parts of the DSP's settings on connect (earlier builds only read the first part).
- Finds the DSP by its USB ID, so **no airplane mode** is needed.
- **Auto-tune:** time alignment, levels, polarity, crossovers and EQ from sweep measurements, with a before/after preview. Nothing changes until you press Apply.
- **Phone as the mic over Wi-Fi (iPhone or Android, on Mac, Windows and Linux):** pick "Phone over Wi-Fi" in the Auto-tune tab and scan the QR code.
- iPhone as a Continuity mic on the Mac, or a USB measurement mic with its calibration file.
- Simulator to try everything without the DSP, and a USB log for troubleshooting.

**Tested on hardware:** connecting, reading and changing settings, and loading presets were checked on a DSP 4086 (firmware 143) against the JBL software. **Auto-tune has only been run on the simulator so far.** If anything doesn't respond, save the USB log (Log tab).

See the [README](https://github.com/jsalicru/dsp-tuner#readme) for full instructions.
