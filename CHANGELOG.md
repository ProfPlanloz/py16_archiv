# Changelog

## 3.5.0 — Second Start & PDF Cartridges

- SFX carts start again after the game has changed its own data. A game that rewrites a cache, save or settings file in the installation folder previously blocked every later start with "Different file exists" or "Installed file changed". Such files are now kept as they are. Program files (`.py`, `.p16`, `.pdf`, native libraries, scripts) and the start file must still match the archive. Extract-only carts are unchanged.
- A complete installation is detected when the cart opens: it shows `READY! PRESS Z TO START` and skips the extraction. Missing files are restored. The installation folder name is unchanged, so existing folders are reused.
- New command `p16archiv pdf`: writes the cart straight into a PDF cartridge with cover picture, colors, manual and screenshots, then reads it back and compares the embedded cart. The large generated Python file never has to be opened in an editor or IDE.
- `pip install .` works again: `pyproject.toml` and the tests now use the current package folder `py16archiv`.

## 3.4.1 — Faster AUTO, README, Formatting & CI

- AUTO skips the three full codecs for members of 1 MiB or more when four spread 64 KiB samples shrink by less than 0.5 % with zlib level 1 and none of 16 anchors (64 bytes each, spread over the member) occurs again elsewhere in it. The anchor check keeps long-range repetition, such as the same compressed asset stored twice in a ZIP, on the full path, where LZMA's 8 MiB dictionary can halve such a file; repetition that every anchor misses can still cost a little compression. Smaller members always try every codec. `pack_file` and in-memory AUTO (`build_archive`, Explorer saves) share the decision. On a 27 MB test set with media-like, text and repeated compressed data, packing took 2.5 s instead of 12.9 s of CPU and produced a byte-identical archive.
- Archives, carts, reports and extracted files now get the usual permissions for new files (0666 minus the umask) instead of 0600, which came from the temporary-file helper. Since 3.3.2, extracted files had already followed the umask while other outputs did not. Private keys, the trust store, `settings.json` and decrypted plaintext stay owner-only (0600).
- Added `README.md`: installation, commands, automation conventions and exit codes, desktop tabs, native format, SFX carts, P16A envelope layout, signatures, batch, recovery, ZIP/TAR, safety notes and limits.
- Added the ruff configuration in `pyproject.toml` (line length 120, existing quote style kept, rules `F` and `E9`), fixed the remaining unused imports and variables, and formatted all Python files with `ruff format`. The formatting changes no syntax tree: this was checked for every file, ignoring docstring indentation only.
- Added a GitHub Actions workflow (`.github/workflows/tests.yml`): ruff, and tests on Python 3.10–3.13 with the `security` extra, Tk and Xvfb. It was not run on GitHub; its test job was reproduced locally in a fresh virtual environment, where the Argon2id test ran and passed for the first time in these releases. GUI tests now also skip cleanly when the Tk library itself is missing.
- 164 automated tests (158 previous, 6 new). Python 3.12 with Tk under Xvfb: 162 passed, 2 skipped (Argon2, opt-in FAT volume). Python 3.13 in a fresh virtual environment with the `security` extra (as in CI): 159 passed, 5 skipped (Tk, FAT volume), including the Argon2id test. Python 3.13 without extras: 158 passed, 6 skipped. Python 3.11: all passed except the cryptography-backed tests, whose system package fails to load there. Real py-16 and real FAT/exFAT hardware were not tested; the 3.4.0 Doom cart was confirmed working in the web player.

## 3.4.0 — Compact SFX Carts & Thread-Safe Main Window

- New SFX payload format: raw file bytes in manifest order (`MANIFEST = [[path, size, sha256], ...]`), compressed once (zlib level 9) and Base64-encoded once. Previously each file was Base64 inside JSON and the whole JSON was Base64-encoded again. The payload digest now covers the canonical manifest and the payload. Installation identity is unchanged: it is still derived from the digest of the former JSON payload, computed piece by piece at build time, so existing installations are reused (checked in 12 extract-only/Python/native and store/zlib/auto combinations, and by upgrading installations made with 3.3.1 and 3.3.2 carts). Test project carts became 24 % (STORE) to 31 % (zlib) smaller. The runtime is about 2.5 KB larger, so carts with only a few KB of content grow slightly.
- SFX extraction runs as a job spread over frames (at most `FRAME_BUDGET` = 10 ms of work per frame, at least one step) and shows `EXTRACTING... N%`. The whole payload is still decoded and verified before anything is written. For a 16 MB test payload the longest frame went from 172 ms (everything in one frame) to 11 ms. Starting a game now checks the installed files against the manifest without decoding the payload. Carts built by older versions are unchanged.
- Main window: worker threads no longer call Tk (previously `root.after()` from the worker thread for every progress callback). A new GUI-independent `UiQueue` hands calls and coalesced values (progress, status) to the main thread, polled every 40 ms; a value never jumps over a later posted dialog. In a 12 MiB pack, 454 progress callbacks resulted in 5 widget updates. The window cannot be closed while a main-tab operation is running (consistent with the other tabs), which previously killed the worker mid-write. The other tabs already used queues and are unchanged.
- CLI: `execute()` is split into one handler per command group (`HANDLERS`); the three copies of the password prompt became `read_password()`. Output and exit codes were compared with 3.3.2 over 28 commands, including error cases: identical apart from the new SFX size.
- `requires-python` is now `>=3.10`. Python 3.9 is end-of-life and lacks `sys.stdlib_module_names`, so the standard-library collision check for Python carts silently did nothing there; the fallback was removed.
- 158 automated tests (146 previous, 12 new). Python 3.12 with Tk 8.6 under Xvfb: 156 passed, 2 skipped (Argon2, opt-in FAT volume). Python 3.13 without Tk: 152 passed, 6 skipped. Python 3.11: all passed except the cryptography-backed tests, whose system package lacked the cffi backend there. GUI tests run the real main window under Xvfb and record any Tk call made outside the main thread. Real py-16, web player, Hypercube7D, Windows/macOS rename primitives and real FAT/exFAT hardware were not tested.

## 3.3.2 — Portability & Robustness

- No-clobber publication no longer requires hard links. It now prefers an atomic rename that refuses existing targets (Linux `renameat2(RENAME_NOREPLACE)`, macOS `renamex_np(RENAME_EXCL)`, Windows `os.rename`), then a hard link, and only where neither exists (some FUSE/exFAT/NTFS drivers) an exclusively created placeholder that is replaced. Existing files are never replaced in any branch; in the last branch the new name briefly exists as an empty file. Published directory entries are fsynced on POSIX (best effort). Packing, extraction, conversion and signing now work on FAT/exFAT-like volumes, tested with a FUSE file system that rejects hard links and rename flags like such drivers (`tests/fatlike_fs.py`). Set `P16ARCHIV_FATLIKE_DIR` to run `tests/test_fileio.py` against a real USB stick.
- `pack_file` writes straight into the hidden temporary file beside the output, with fixed-length hash placeholders filled in at the end, verifies it, and publishes it by renaming. No source snapshot, no body copy and no final copy. STORE and fixed codecs read each source once; AUTO compresses with all three codecs in one read, drops candidates as soon as they exceed the STORE size, and re-reads a member only when STORE wins (rejecting changes between reads). Archives are byte-identical to 3.3.1 in all modes. With 13.5 MB of test data, data written while packing went from 67.7 to 18.0 MB (STORE) and from 45 to 8.4 MB (fixed codecs); extraction writes half as much. AUTO candidates are staged beside the output instead of in the system temporary folder, which is often RAM-backed. Peak traced allocations stay at about 0.3 MiB for STORE; AUTO keeps three compressors alive (about +9 MiB).
- `extract_file` stages verified members in a hidden folder on the destination volume (inside the destination, or in its nearest existing parent) and publishes them by renaming instead of copying from the system temporary folder. If a destination subfolder is on another volume, it falls back to a verified copy. A failed or cancelled extraction still creates nothing in the destination. A symbolic-link destination is rejected before staging.
- Python SFX carts start again after the cart and its installation folder have been moved together. The launcher files contain absolute paths; they are reserved names and are now regenerated when the existing file is recognizably our own launcher. Other files at those names are still refused.
- Starter adaptation no longer rewrites the whole starter with `ast.unparse`. Only the `py16.run` call target is replaced (by a capture function supplied by the launcher) and, for `__main__` guards, the guard condition. Comments, layout and all line numbers are preserved, so game tracebacks point at the original lines; multi-line spans keep their line count. Validation of supported boot patterns is unchanged. Affects newly built carts only.
- Smaller fixes: desktop extraction compares existing files by size and in 64 KiB chunks instead of reading them whole; the version is defined once in `p16archiv/_version.py` (pyproject, `__version__` and the default SFX title follow it); `settings.json` from other releases of the same schema version loads with defaults for missing settings and keeps unknown ones; the stray `rename --content-only` option was removed; `collect` moved to `p16archiv/sources.py`, so batch jobs no longer import the CLI (`cli.collect` remains available).
- 143 automated tests passed and 3 were skipped (Tkinter, Argon2, and the opt-in FAT volume test, which passed separately on the FUSE volume). 27 new tests; the new behaviour tests fail against 3.3.1. Real py-16, web player, Hypercube7D, Windows/macOS rename primitives and real FAT/exFAT hardware were not tested.

## 3.3.1 — Safety & Performance Fixes

- Hypercube7D backend discovery no longer imports generic top-level `cipher` / `exceptions` modules from `sys.path`. Previously any `cipher.py` and `exceptions.py` in the current working folder were executed on package import (even for `--version`) and would have received encryption passwords. Only the installed `hypercube7d` package is loaded automatically; a loose copy is used only from an absolute folder named in `P16ARCHIV_HYPERCUBE7D_DIR`, and modules already imported from elsewhere are rejected. The error message names the option.
- SFX carts now publish every extracted file atomically (hidden `.<name>.p16part` sibling, flush, best-effort `fsync`, `os.replace`) and remove leftovers of their own interrupted runs. An interruption no longer leaves a cut-off file that blocked every later run with "Different file exists". Files cut off by older carts (a strict prefix of the expected bytes, including empty files) are completed; any other difference is still refused and never overwritten. The launcher files of Python carts use the same writer. Temporary names never collide with archive members. Installation identity, payload format and design are unchanged except for the default version title.
- Collision-free member naming (`_deduplicate`) is now linear: a shared case-folded registry replaces rebuilding the full name set for every file. Results are identical to 3.3.0 (checked against the previous algorithm). 16,000 names went from about 14 s to 0.01 s; packing 22,000 files with 2,000 colliding names went from 27.9 s to 1.3 s including verification. Affects the main Save action, starter refresh/detection, `build_archive` and `pack_file(deduplicate=True)`.
- CLI `encrypt` now defaults to the authenticated `aes-256-gcm` envelope. Hypercube7D must be selected explicitly with `--algorithm hypercube7d` and prints a legacy note on stderr. `decrypt` still detects both formats automatically. The default requires the optional `cryptography` backend (`pip install .[security]`).
- The GUI dispatch test is skipped when Tkinter is not installed.
- 117 automated tests passed and 2 were skipped (106 previous tests, 13 new; Tkinter and Argon2 were not installed in the test environment). The new tests fail against 3.3.0. SFX extraction was tested with the simulated py16 engine; real py-16, web player, Hypercube7D and FAT/exFAT were not tested.

## 3.3.0 — Batch Operations & Settings

- Added `batch.py` and the public `Job`, `run_jobs`, `load_plan`, `save_plan` APIs: independent sequential verification, packing, extraction, conversion, recompression and detached signing jobs. Conservative collision preflight, no-clobber destinations, per-job outcomes, optional stop-on-error, cooperative cancellation and JSON reports. Extraction uses new per-job directories and may leave previously completed files after a failure or cancellation; no global rollback. Native packing/verification/extraction use the existing streaming APIs.
- Added six CLI commands (`batch-pack`, `batch-extract`, `batch-convert`, `batch-recompress`, `batch-sign`, `batch-run`), bringing the total to 34. Existing batch verification remains compatible. Added versioned `.p16batch` plans (absolute paths, max 1,000 jobs / 2 MiB) without credentials, private key locations or executable commands. Loading a plan does not run it.
- Added the eighth main GUI tab, Batch & Settings, with queue reordering/removal, run confirmation, progress, cancellation, per-job diagnostics and JSON report export. Added a View menu for access to all tabs on narrow screens. Signing uses one separately selected encrypted private key and password, never saved in a plan or history.
- Added local versioned `settings.json` with persistent compression/cache/stop defaults, recent Explorer archives (20), batch history (100), clear/disable controls, JSON history export and explicit reset of corrupt settings. Settings writes are atomic; concurrent writers are unsupported. CLI jobs do not automatically persist GUI history.
- All 106 automated tests passed (93 previous, 13 new). Tkinter/Xvfb tested queue verification, ZIP conversion, extraction, settings reload, history and recent Explorer archive tracking. All 47 Doom archive member paths and bytes were retained in ZIP conversion and extraction. Ed25519 batch signing tested using the installed cryptography backend.
- Limitations: jobs run sequentially, not in parallel or as dependent build steps; only native streaming operations support mid-job cooperative cancellation, and external-format/crypto jobs can finish before cancellation takes effect. No overwrites; FAT/exFAT hard-link restriction remains. Existing memory limits, external metadata loss, and one-shot AEAD remain. Real py-16, web player, Hypercube7D and FAT/exFAT not retested. SFX/design behavior unchanged except default version title. README and changelog remain English.

## 3.2.0 — Advanced Streaming & Recovery

- Added disk-staged `pack_file` for native V1 STORE and V2 compressed archives. Chunked hashing, compression, Base64 encoding, per-file AUTO selection, full staged verification and atomic publication. Main native Save and CLI native `pack` now use it. Legacy in-memory API, format, SFX and external archive behavior remain compatible. Temporary disk space, codec dictionaries, existing V2 limits and structural limits still apply.
- Added `recover_file`, `recover` and `repair` (28 CLI commands total). Recovery independently checks recognizable complete blocks, safe paths, decoded sizes and SHA-256; skips damaged or conflicting blocks and resynchronizes after corrupt metadata or missing delimiters. Repairs always create a new archive with fresh metadata and hashes, never overwrite the source or existing output. Original global integrity and completeness are not established. Only native unencrypted archives; size and candidate limits apply even to legacy STORE.
- Added Recovery & Streaming GUI tab with scan, repair, cancellable pack of the current file list, progress, source-read throughput/ETA, per-block result tree and JSON report export. The normal strict parser is not weakened. No recovered code is executed.
- 93 automated tests passed (83 existing, 10 new). Tkinter/Xvfb recovery, strict verification and byte comparison of all 47 Doom files against supplied ZIP passed after deleting the global end marker. A 16 MiB STORE tracemalloc test measured 144.003 MiB peak for legacy text building and 0.248 MiB for streaming packing including validation and publication; these are Python allocations, not RSS.
- Limitations: recovery cannot reconstruct missing bytes or authenticate original files; unrecognizable blocks may be absent from reports, original metadata is not restored, first valid path wins conflicts. Source-read ETA is not a total build ETA. No streaming Explorer, external archives, SFX or AEAD; hard-link no-clobber restriction remains. Actual py-16, web player, Hypercube7D and FAT/exFAT were not retested. SFX behavior unchanged apart from default version title. English documentation updated.

## 3.1.0 — Crypto & Security Manager

- Added optional AES-256-GCM and ChaCha20-Poly1305 encryption for arbitrary files in the new authenticated P16A v1 envelope (`.p16enc`), with Argon2id/scrypt, fresh salt and nonce, authenticated header, size and KDF limits, and atomic output. The 128 MiB plaintext cap and one-shot AEAD are intentional; this is not streaming encryption. Legacy Hypercube7D remains compatible and the default for the existing CLI encrypt command.
- Added the Security Manager tab with a cipher selector, automatic envelope detection, header inspection, encrypted Ed25519 key pair generation, detached signing, explicit public key verification and trusted publisher key management. No output overwrite in the new panel; long operations use worker threads.
- Added a local public key registry with independently confirmed SHA-256 fingerprints, labels, explicit removal and verification by fingerprint. Added `crypto-info`, `key-fingerprint`, `trust-add`, `trust-list`, `trust-remove` (26 CLI commands total), and `verify-signature --fingerprint` with optional `--trust-store`. Existing `.p16sig` files and explicit public-key verification remain supported.
- Added the optional `security` dependency extra. Original archive formats, SFX runtime, launcher and Canvas design behavior remain unchanged apart from the default version title. English README includes envelope layout, usage and security limitations.
- 83 automated tests passed (75 previous, 8 new), with real installed cryptography and Argon2id backends. Both ciphers, both KDFs, incorrect passwords, altered headers/ciphertext, size limits, no-clobber, trust import/removal, wrong public keys and CLI workflows tested. Tkinter/Xvfb panel integration checked AES encryption/decryption of the Doom archive (byte-identical), key generation, signing, trust import, verification and removal with automated dialog responses.
- Limitations: no streaming AEAD, cancellation, automatic SFX trust enforcement, encrypted Explorer opening, key rotation or remote revocation. The registry is local and relies on OS protection, not a CA; concurrent writers are unsupported. Hard-link no-clobber restriction remains. Actual Hypercube7D, py-16, web player and FAT/exFAT were not retested. No independent security audit.

## 3.0.0 — P16 Archive Studio: Infrastructure Foundation

- Added bounded-chunk native verification and staged extraction (`verify_file`, `extract_file`, `Cancelled`). Integrated into CLI verify/extract and the main desktop Verify/Unpack actions. Existing V1/V2 formats and APIs remain available; the streaming parser imposes a 100,000-member and 1 MiB metadata-line limit, retaining V2 payload limits.
- Added the Studio Tools tab with background batch verification, per-archive results, progress and elapsed time, cooperative cancellation, graphical archive comparison, JSON report export, and reusable `.p16profile` build settings. No source lists, passwords or design assets in profiles.
- Added `batch-verify`, `keygen`, `sign` and `verify-signature` CLI commands (21 total). Optional `cryptography` dependency for encrypted Ed25519 private PEM keys and detached P16-specific signatures over a domain-separated SHA-256 digest. Verification requires an independently trusted public key; signatures cover exact file bytes, not logical archive contents. Signing does not replace archive validation or encryption.
- Shared CLI/GUI comparison and verification logic. Native extraction stages selected files before destination preflight and publishes atomically per file; existing no-clobber and path rules remain.
- 75 automated tests passed (65 previous, 10 new). Tkinter/Xvfb Studio tab, mixed batch verification, comparison and profile application tested. All 47 Doom files extracted byte-identically against the supplied ZIP. CLI key generation, signing and verification tested with the installed cryptography backend; wrong keys and tampering rejected in tests. A 16 MiB STORE verification benchmark using Python tracemalloc measured approximately 80.0 MiB peak traced allocations for the previous read-all path versus 0.243 MiB for the streaming path (not process RSS).
- Limitations: this is the Studio foundation release. Native packing, external-format readers, Explorer and SFX still use in-memory paths; native staging requires disk space. Cancellation is cooperative and not available in all operations. Hard-link no-clobber limitation persists; no new encryption algorithms, recovery, batch conversion, persistent global preferences or signature GUI yet. Actual console, web player, Hypercube7D and FAT/exFAT were not tested. No SFX design changes except default version title.

## 2.5.0 — Multi-Format Support

- Added standard-library ZIP and TAR import/export (plain TAR, gzip, bzip2, XZ and common aliases) through the shared ArchiveDocument API, Explorer and CLI. Native archive format and SFX loader are unchanged except for the default design version title.
- Added `convert`, external-format `pack`, `list`, `info`, `verify`, `extract`, editing, `recompress`, `diff --content-only`, and SFX creation via `--from-archive`. Output format follows the suffix. ZIP AUTO uses DEFLATE; TAR compression follows the extension.
- Explorer opens and saves external formats with format-aware statistics, unknown packed sizes for compressed TAR, and explicit metadata-loss confirmation. Existing source fingerprints, output validation and no-clobber publication are retained.
- External readers validate portable paths, duplicate names, file/directory collisions, regular-file types and size limits. ZIP uses CRC-32; TAR checks headers/end blocks and compressed stream validity. External SHA-256 hashes are calculated, not authenticated. No code execution. Exports are re-read and compared against original file hashes before publication.
- 65 automated tests passed (54 previous, 11 new). Real Doom integration: all 47 regular file paths and bytes survived all five external-format conversions, native round trips and extraction. Tkinter/Xvfb tested ZIP open/search/preview, selective extract, rename, Save As TAR.XZ, verify and reopen.
- Limitations: external interchange retains regular file paths and bytes only; empty directories, metadata, times and permissions are not preserved. No encrypted ZIP, 7z or RAR backend. In-memory size limits and the existing hard-link requirement remain. Actual py-16 console, web player and Hypercube7D backend were not tested.

## 2.4.0 — CLI & Automation

- Added a headless argparse CLI with 16 subcommands: GUI, pack, list, info, verify, extract, recompress, add, remove, rename, metadata, SFX, detect, diff, encrypt and decrypt. No arguments still launches the desktop GUI; help and archive operations do not require Tkinter or py-16.
- Added JSON output, documented exit codes, exact member selection, case-insensitive search, all existing compression modes and optional cache exclusion. Diff compares member paths, hashes and metadata independently of compression and member order.
- Reused the strict archive parser, Explorer working copy and no-clobber extraction. Output replacement requires explicit `--force`; collisions, unsafe names, symlink inputs and source/output aliases are rejected. Crypto functions accept a new optional `overwrite` keyword while retaining the existing API default.
- Added CLI SFX generation from files/folders or existing archives, static starter detection, existing presets, Canvas backgrounds and manual text options. SFX output remains Python source; native PDF/P16 export still uses the console. No new design or launcher changes apart from the default version title.
- Added `pyproject.toml` for local installation with `pip install .` and the `p16archiv` console entry point. Updated the English README with command examples, automation conventions and limitations.
- 54 automated tests passed (45 previous and 9 new). Local package installation and console entry point tested. CLI Doom integration: all 47 original files recovered byte-for-byte, STORE recompression logically identical, 24 non-cache SFX files preserved and simulated engine init/update/draw passed.
- Limitations: no full streaming, direct PDF output or new archive formats yet; no-clobber publication still requires hard links. Actual Hypercube7D backend, real console, web player and graphical GUI were not retested (GUI dispatch and crypto command routing were tested with mocks).

## 2.3.0 — Archive Explorer

- Added a dedicated Archive Explorer tab for verified browsing of legacy and compressed `.p16archiv` archives. Includes a hierarchical tree, case-insensitive path search, original and packed payload sizes, codec, compression savings and per-file SHA-256.
- Added bounded, read-only UTF-8 text and hexadecimal/ASCII previews; no archive code is executed.
- Added selective extraction, recursive folder import, batch file import, file rename/move, removal and metadata editing. Folder selection honors the active search filter. Extraction retains the existing no-clobber policy.
- Added Save, Save As and Recompress with all five desktop modes. Edits stay in memory until saved; the original date is preserved. Source-change detection, strict validation before publication, path/collision checks and unsaved-change confirmation protect the working copy.
- Added the GUI-independent `ArchiveDocument` and `Metadata` APIs, plus member compression and packed-size information on `FileRecord`. The original archive builder and Explorer share the serializer and extraction logic.
- Opening, adding, verifying, saving and extracting are performed in worker threads. Archive format, modular launcher, SFX runtime, Canvas and design behavior are unchanged (except the default version title).
- 45 automated tests passed (34 previous and 11 new). A Tkinter/Xvfb integration check exercised opening, filtering, preview, selected extraction, rename, remove, add, metadata, source verification, Save As and close using the original 47-member Doom archive. All original payloads were byte-identical to the supplied ZIP. The real console, web player and Hypercube7D backend were not retested.
- Limitations: in-memory working copy; no direct encrypted/PDF/ZIP opening, content editor, graphical media preview, cancellation, or empty-directory entries. No-clobber publication still requires hard links.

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
