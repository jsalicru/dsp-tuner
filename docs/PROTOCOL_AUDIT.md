# Protocol audit: DSP Tuner vs. the vendor app

Checked 2026-12-10 against the vendor's `XiongQiDSPToolDll.dll` (native, disassembled) and
`JBL DSP Software.exe` (.NET, IL), then against a live DSP 4086 (type 2, firmware 143) on
2026-12-10 and 2026-12-11. The live readings were compared with JBL DSP Software 2.8.2.

Legend: **Code** = confirmed in the vendor code. **Log** = seen on a real DSP. **Guess** = assumed, not yet proven.

| Step | What the vendor does | DSP Tuner (v0.3.0) | Status |
|---|---|---|---|
| Port setup | 115200 8N1, set once, no DTR/RTS changes | Same; settings applied once | Code + Log |
| Connect | PC sends `28 [00 01]`; DSP echoes it and sends `27 [type, fw]` | Same | Code + Log |
| Link up | For type 2/3 the PC sends `04 [00 01]`; any `04` from the DSP = linked, then PC asks for page 1 | Same. Older firmware that sends `04` by itself also works. If the DSP never answers `04`, the app tries a read-only settings request and logs it | Code + Log |
| Model check | Type 1 MSDP, 2 DSP 4086, 3 DSP 2544, 4 DSP 4425; types 1 and 3 have 6 channels | Model logged; warning for 6-channel types | Code; Tested unit is type 2, fw 143 (Log) |
| Status chatter | `54` about every 20 ms, `46` about every second; DLL stores them, no reply | Logged once (repeats counted). `54` is not a setting. `46` is supply voltage and temperature (below) | Code + Log |
| Keep-alive | No PC keep-alive; DLL treats ~4 s with no frame as a lost link | Warns "DSP stopped answering" after 4 s of silence | Code |
| Settings download | 4 pages; each ends with `24 [x, page]`; each page asked twice; no writes allowed until done; 8 s re-send | Same; writes are held back (and logged) until the download finishes, so the first connect is read-only | Code + Log |
| Acks | Every command is echoed (same cmd + first 2 data bytes). One command pending at a time; re-send after 1 s (recall 12 s, save/delete/upload/read 8 s, factory reset 15 s, speaker assign 3 s) | Same: one at a time, waits for the echo, re-sends once, logs misses. Slider drags are merged | Code + Log |
| Mixer pacing | 350 ms between mix commands | Same | Code |
| Channel numbering | Bit mask, CH1 = 0x01 … CH8 = 0x80 | Same | Code |
| Main/channel level | raw = (60 + dB) × 2 | Same. Sub level (`02`) uses this scale too | Code + Log |
| EQ | Bands 1–21 on `11` (20 Hz–2 kHz), 1–10 on `10` (2.5–20 kHz); payload [ch, band, freqH, freqL, gainH, gainL, shelfQ, Q, type]; gain raw = dB×10+150 (−15…+10 dB); Q raw = Q×10 (0.1–10), default 3.0 | Same, same frequency tables. Type and shelf Q are stored; what they name is still open | Code + Log |
| Crossover | Freq 16-bit big-endian; slope index 0–7 = 6–48 dB/oct | Same. Mode byte `13` is stored and not shown; the curve uses frequency and slope | Code + Log |
| Delay | 16-bit raw, max 1200 = 415 cm (163.38 in) | Same | Code + Log (ms display: derived) |
| Phase / mute | [ch, 0, 0/1] | Same | Code |
| Amp status `46` | Byte 0 is supply in tenths of a volt, byte 2 is signed Celsius. The middle byte is unused here | Shown in the header. A live reading of 11.8 V and 23°C matched the JBL app | Code + Log |
| Remote times `47` / `48` | 16-bit seconds, 0–300. The JBL dialog labels them Turn on time and Turn off time | Amp page. They round-trip. The product has a 12 V remote output; timing that jack is still open | Code + Log |
| Presets | recall `06`, save `07`, delete `08` [00, N]; slot map `45`; names `51` | Same, with the vendor's longer timeouts; after recall the DSP streams its settings and then acks. This amp's software uses 8 slots; the protocol addresses 10 | Code + Log |
| Disconnect | Just closes the port | Same | Code |

Still open: which download page carries the slot list; the names of EQ type and shelf Q (every band on this car is type 1, shelf Q 7); what crossover mode `13` means (this car stores 3, and the JBL screen never shows it); speaker-assign codes; which byte follows the input switch (Low / Hi / Hi2).
