# Changelog

## 2.2.0 — Compression & Performance

- Added independent archive and SFX compression selectors. Desktop: STORE, ZLIB, LZMA, BZIP2 and AUTO (smallest per-file binary payload). SFX: STORE, ZLIB and AUTO (whole embedded payload).
- Added a versioned v2 text archive format with explicit codecs and uncompressed sizes. STORE preserves the legacy format; both formats are readable in 2.2.0. Older readers cannot read v2 archives.
- Added bounded decompression and checks for incomplete streams, trailing data, size mismatches and invalid hashes. Original SHA-256 hashes and SFX installation identity remain unchanged across compression modes.
- Verification retains only one decoded file at a time; SFX extraction reuses validated records and hashes installed files in chunks. Full streaming is still pending.
- Added packed payload size and format version to the verification result and GUI. Added optional `compression` keyword arguments to the public builders.
- Translated the entire README and changelog into English. Design and Canvas features remain unchanged apart from the default version label; no engine or web-player changes.
- 34 automated tests passed (28 previous, 6 new). The new tests cover all codecs, byte-exact round trips, legacy compatibility, malformed compressed data, bounded decoding, SFX extraction and stable installation identity.
- GUI exports tested under Xvfb for all five archive modes and three SFX modes, with verification and control-state restoration (synchronous test harness). All 47 original Doom files were verified and extracted byte-for-byte in every desktop mode; the compressed SFX retained 24 non-cache files and passed simulated init/update/draw.
- Doom benchmark (same inputs): desktop STORE 304,234 bytes vs AUTO 131,415 bytes; full SFX `.p16` STORE 417,722 bytes vs AUTO 270,465 bytes.
- The real console, web player and Hypercube7D backend were not tested in this release.

## 2.1.0

- Shared strict parser for desktop, Verify and SFX; validates file count, ordering, end markers, per-file and global hashes, Base64 and paths.
- New Verify Archive GUI button and `verify_archive` / `ArchiveInfo` API.
- Desktop extraction: preflight validation, no overwriting different files, reuse of identical files, atomic publication per file.
- Atomic export and cryptographic outputs; protection against identical input and output, KDF resource limits and header checks. No new encryption format.
- Incremental hash computation during packing; archive remains in the previous text format.
- 28 automated tests passed (16 existing, 12 new); all 47 files in the original Doom archive compared byte for byte with the extracted ZIP. GUI verification button tested under Xvfb with valid and invalid archives.
- No new graphical py-16/web-player test; Hypercube7D backend unavailable, error cases tested with a simulated cipher. Hard links required for atomic desktop extraction.
- Design/Canvas and game loader functionally unchanged.

## 2.0.3

- Import and remove `.p16canvas` backgrounds with live preview, optional index-0 transparency and a hideable title row.
- Validation of complete 256×224 V1/V2 Canvas files; all 256 palette indices are preserved.
- Lossless compressed embedding into SFX; 16 sprite blocks per frame, one-time upload to the SFX sprite sheet.
- Archive data, installation identity and modular game loader remain unchanged.
- 16 automated tests passed; Tkinter import, preview, transparency and reset tested under Xvfb. Real console/web player not retested.

## 2.0.2

- New SFX Design Editor with nine independently adjustable palette colors, title, five color presets and live preview of five states.
- Visible Z/A action area on the extraction and startup screen.
- New optional `design` API argument; no changes to archive format, game loader or installation path.
- 13 automated tests passed (10 previous, 3 new); Tkinter editor and GUI export tested under Xvfb. Preview colors and font are approximate; real console and web player not tested graphically.

## 2.0.1

- Modular Game Cartridge System: static detection of conventional Python starters, automatic native launcher cart, no second `py16.run()` call.
- New start-file combobox and Detect function, folder selection, optional exclusion of Python caches.
- SFX: separate content-based installation directories, explicit launch confirmation, strict integrity checks, no overwriting different files, symlink protection, multiline status display.
- `.p16`/`.pdf` forwarding and extract-only mode remain available.
- Public API and archive format retained; fixed module startup in `__main__.py`.
- Added tests and documentation.
- Desktop archive parser and Hypercube7D unchanged; further security, compression and web-player work deferred to later releases.

### Verification of 2.0.1

- 10 automated tests with a simulated engine passed.
- Original Doom fixture from `test.p16`: all 24 non-cache files compared byte for byte with the provided `extracted_p16.zip`; 23 cache files omitted. Loaded 23 package modules, successfully simulated init, three update/draw cycles, restart and repeated extraction/launch.
- Tkinter window opened under Xvfb; folder import, automatic Doom starter detection, locking/unlocking and clearing tested.
- No real graphical py-16 or web-player test; Hypercube7D backend unavailable.
