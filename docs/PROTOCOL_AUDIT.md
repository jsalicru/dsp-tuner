# Protocol audit: DSP Tuner vs. the vendor app

Checked 2026-12-10 against the vendor's `XiongQiDSPToolDll.dll` (native, disassembled) and
`JBL DSP Software.exe` (.NET, IL), plus the first real-hardware log (DSP 4086, Windows, CH340).

Legend: **Code** = confirmed in the vendor code. **Log** = seen on a real DSP. **Guess** = assumed, not yet proven.

| Step | What the vendor does | DSP Tuner (v0.3.0) | Status |
|---|---|---|---|
| Port setup | 115200 8N1, set once, no DTR/RTS changes | Same; settings applied once | Code + Log |
| Connect | PC sends `28 [00 01]`; DSP echoes it and sends `27 [type, fw]` | Same | Code + Log |
| Link up | For type 2/3 the PC sends `04 [00 01]`; any `04` from the DSP = linked, then PC asks for page 1 | Same. Older firmware that sends `04` by itself also works. If the DSP never answers `04`, the app tries a read-only settings request and logs it | Code (DSP's reply to `04`: Guess) |
| Model check | Type 1 MSDP, 2 DSP 4086, 3 DSP 2544, 4 DSP 4425; types 1 and 3 have 6 channels | Model logged; warning for 6-channel types | Code; Matt's unit is type 2, fw 143 (Log) |
| Status chatter | `54` about every 20 ms, `46` about every second; DLL stores them, no reply | Logged once (repeats counted), never treated as settings | Code + Log |
| Keep-alive | No PC keep-alive; DLL treats ~4 s with no frame as a lost link | Warns "DSP stopped answering" after 4 s of silence | Code |
| Settings download | 4 pages; each ends with `24 [x, page]`; each page asked twice; no writes allowed until done; 8 s re-send | Same; writes are held back (and logged) until the download finishes, so the first connect is read-only | Code |
| Acks | Every command is echoed (same cmd + first 2 data bytes). One command pending at a time; re-send after 1 s (recall 12 s, save/delete/upload/read 8 s, factory reset 15 s, speaker assign 3 s) | Same: one at a time, waits for the echo, re-sends once, logs misses. Slider drags are merged | Code (echo of setting writes: Guess until tested) |
| Mixer pacing | 350 ms between mix commands | Same | Code |
| Channel numbering | Bit mask, CH1 = 0x01 … CH8 = 0x80 | Same | Code |
| Main/channel level | raw = (60 + dB) × 2 | Same | Code |
| EQ | Bands 1–21 on `11` (20 Hz–2 kHz), 1–10 on `10` (2.5–20 kHz); payload [ch, band, freqH, freqL, gainH, gainL, shelfQ, Q, type]; gain raw = dB×10+150 (−15…+10 dB); Q raw = Q×10 (0.1–10), default 3.0 | Same, same frequency tables | Code |
| Crossover | Freq 16-bit big-endian; slope index 0–7 = 6–48 dB/oct | Same | Code |
| Delay | 16-bit raw, max 1200 = 415 cm (163.38 in) | Same | Code (ms display: derived) |
| Phase / mute | [ch, 0, 0/1] | Same | Code |
| Presets | recall `06`, save `07`, delete `08` [00, N]; slot map `45`; names `51` | Same, with the vendor's longer timeouts; after recall the DSP streams 281 frames then acks | Code |
| Disconnect | Just closes the port | Same | Code |

Still unproven until the next hardware test: the DSP's reply to the PC's `04`, that setting writes are echoed,
which page holds the slot list, and what `46` (amp status) means (guess: supply ×0.1 V, temperature °C).
