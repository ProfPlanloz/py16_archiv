# p16archiv 2.2.0 — Compression & Performance

Creates and unpacks `.p16archiv` files, generates standalone SFX carts for the py-16 fantasy console, and optionally supports Hypercube7D encryption.

## Getting started

Python 3.9 or later with Tkinter (on Linux, install `python3-tk` if necessary). Run from the directory **above** the `p16archiv` package:

```bash
python3 -m p16archiv
```

Alternatively, open `p16archiv/__main__.py` in IDLE and press F5. Optionally install `tkinterdnd2` with pip for drag and drop. Hypercube7D and the existing KDF dependencies remain optional and are not included in this ZIP. The archive GUI does not require py-16. Running the generated carts requires the existing py-16 engine (native launchers are based on the tested v3 cart schema of console v1.2).

## New in 2.2.0: Compression and performance

Two independent compression selectors are available on the main tab. Both default to AUTO in the GUI.

| Archive compression | Description |
|---|---|
| STORE | No compression; writes the original legacy archive format. |
| ZLIB | General-purpose compression, level 6. |
| LZMA | XZ compression, preset 6; may use more time and memory. |
| BZIP2 | Bzip2 compression, level 9. |
| AUTO | Tests all three codecs and STORE independently for each file; retains the smallest binary payload. |

AUTO may take longer than a fixed codec, and small files can have more metadata overhead than in the legacy format. All compression is lossless. The codecs are part of Python's standard library; the desktop installation needs working zlib, bz2 and lzma modules.

SFX compression is independent of desktop archive compression. Choose STORE, ZLIB or AUTO. AUTO compresses the entire embedded JSON payload with zlib and uses STORE if that is smaller or equal. The SFX runtime needs only zlib, which was already used for Canvas and native launcher data. A desktop archive compressed with LZMA or BZIP2 can still be exported as a ZLIB SFX through the Python API. The GUI builds an intermediate legacy archive for SFX export rather than compressing and immediately decompressing it.

- Verification reports original byte count, packed payload bytes before Base64, archive format version and SHA-256. Packed payload size is not the final on-disk archive size, which also includes text metadata and Base64 overhead.
- The original file SHA-256 hashes and global hash are unchanged by compression. SFX installation identity is based on the original JSON payload, not the selected codec, so changing compression or styling does not reinstall identical content.
- Verification no longer retains all decoded files in memory. The SFX extractor reuses already validated records for its post-extraction check, avoiding a second decompression pass. Installed file checks use 64 KiB chunks.
- Full file streaming is not yet implemented. Packing, parsing for extraction and SFX generation still hold data in memory. AUTO can be more CPU-intensive, especially on large files.

### Compatibility and format

STORE is byte-format compatible with v2.1.0; older valid archives remain readable. Other desktop modes write the versioned text format beginning with `# P16ARCHIV v2`. Each file block adds `compression` and `size` (original byte length) and uses `payload` for Base64-encoded packed bytes instead of `contents`. All existing sequence numbers, paths, hash fields and end markers are retained. The codec is `store`, `zlib`, `lzma` or `bzip2`; AUTO is a packing policy, not a stored codec. Older p16archiv releases cannot read v2 archives; use STORE when exchanging files with them. Existing SFX carts remain unchanged.

The v2 reader rejects unknown codecs, truncated streams, trailing compressed data, incorrect sizes and invalid hashes before extracting. V2 limits are 256 MiB uncompressed per file and 512 MiB total original data; LZMA decoding has a 128 MiB memory limit. The embedded SFX JSON payload (including its Base64 overhead) is limited to 512 MiB. Legacy STORE desktop archives retain their previous limits. These limits reduce decompression risks but are not a general resource sandbox.

```python
from p16archiv import build_archive, build_sfx_script, verify_archive

content = build_archive(entries, author="Me", compression="auto")
info = verify_archive(content)
print(info.format_version, info.total_bytes, info.packed_bytes)
script = build_sfx_script(content, "main.py", compression="auto")
```

The `build_archive` API defaults to STORE for backward compatibility. `build_sfx_script` defaults to AUTO. Both accept case-insensitive compression names. Encryption remains a separate layer and its file format is unchanged.

## Added in 2.1.0: Archive verification and data safety

- **Verify Archive** on the main tab checks the file count, ordering, complete end markers, Base64 data, all per-file SHA-256 hashes, global data hash and paths. Nothing is extracted or executed.
- The desktop extractor and SFX builder use the same validation. An invalid archive is rejected before any files are written. Correctly created older archives remain readable; intentionally incomplete archives or malformed archives previously accepted silently do not.
- During desktop extraction, identical existing files are reused. A different file or unsafe destination path aborts the operation before extraction starts. Choose another destination or back up your own files first. Characters and names that are invalid on Windows, as well as case-insensitive path collisions, are rejected even on Linux to keep archives portable.
- Desktop export, encryption and decryption first write a temporary file in the destination directory and publish it only on success. Existing output files are preserved on failure. Input and output must not be the same file (including hard-link aliases). Newly extracted files are published atomically without overwriting; the destination file system must support hard links (e.g. ext4/NTFS, not FAT/exFAT). If unsupported, the operation fails safely. A later I/O error may leave already published files in the destination; this is not a global transaction and does not protect against concurrent malicious changes to the destination directory.
- The Hypercube7D format and default KDF parameters are unchanged. KDF headers are bounded before key derivation: Argon2id up to 256 MiB, time cost up to 10, parallelism up to 16, and time cost multiplied by KiB up to 1,048,576; scrypt nominal memory up to 256 MiB, p up to 8, and memory × p up to 512 MiB. Nonstandard older files outside these limits are rejected. The actual cipher library is not included or practically tested; tests simulate write and authentication failures.
- The global hash is computed incrementally while packing, without an additional copy of all raw data. The archive text and decoded files for extraction are still held in memory. Full streaming, CLI and the archive explorer are future work. SHA-256 cannot protect against an attacker who replaces both the files and hashes.
- The SFX design, Canvas import and modular launcher remain functionally unchanged. Newly generated SFX carts use the common archive validation; older exported carts are not retroactively modified.

Python API:

```python
from p16archiv import verify_archive, extract_archive
info = verify_archive(content)
print(info.file_count, info.total_bytes, info.data_hash)
result = extract_archive(content, "output")
print(result.extracted, result.reused)
```

Invalid archives and destination conflicts now raise exceptions instead of returning partial results with warnings. `ExtractResult` retains its existing fields for API compatibility; `reused` counts identical existing files.

## Publishing a modular game or application as an SFX PDF

1. Select `Add Folder` and choose the **entire** project folder. All file paths below it are preserved. When dragging and dropping a folder, its name is also included as before.
2. Click `Detect`. Python starters are inspected statically using the AST, without executing project code. A single candidate is selected automatically; choose one yourself if there are several. The start-file field contains the relative archive path, not an absolute path.
3. Leave `Exclude Python caches in game SFX` enabled. This option applies only to SFX carts with a Python starter. Ordinary archives, extract-only SFX carts and native cart SFX retain all files.
4. Optionally customize the manual on the `PDF Manual (SFX-Cart)` tab.
5. Optionally open `Edit SFX design` or the `SFX Design Editor` tab to customize the appearance (see below).
6. Choose the SFX compression mode and click `Save as SFX-Cart (.py)`. Open the resulting Python cart in py-16 as usual. F5 saves `.p16` and `.pdf`; F7 opens the PDF editor.
7. Open the PDF or native SFX cart in the console. Z/A extracts; another Z/A starts the game or application. An empty start-file name means extract only.

### Supported starters

```python
import py16
from doom16.game import init, update, draw
py16.run(update, draw, init)
```

Other module and function names, `import py16 as ...`, `from py16 import run as ...`, a conventional `if __name__ == "__main__":` block, and `update=`, `draw=` and `init=` are supported. `init` may be omitted. Standalone `.py` games using the same boot convention also work. A package starter can use relative imports; enclosing regular packages are taken into account.

`.p16` and `.pdf` are offered as native cart candidates based on their extension and loaded using `py16.run_cart()`. The engine checks whether the native files are actually valid. An arbitrary PDF without a cart attachment is not a playable cart.

### What happens at startup

- The SFX verifies its embedded data and extracts to `extracted_p16_<name>_<id>` next to the SFX cart (fallback: current working directory). The ID is derived from the contents and start file; a different project version gets a different folder.
- Identical files are reused; different files are not overwritten. Errors prevent startup. For a clean attempt, back up your own data and rename or remove the relevant installation folder.
- All expected files are hashed again before launch.
- For a Python project, `_p16archiv_launcher.py` and `_p16archiv_launcher.p16` are generated. The native cart takes over the project's callbacks instead of starting another main loop. The original starter remains unchanged. The runtime sets the working directory and project-specific import paths during callbacks and restores the original values afterwards. Local modules are isolated per launcher.
- No second process or Pygame window is required. The generated native cart uses an absolute installation path; if the directory is moved, use the original SFX again.

## SFX Design Editor (added in 2.0.2)

The `Edit SFX design` button on the main tab opens the editor. It styles the screen **inside the fantasy console**, not the PDF cover. PDF styling remains the responsibility of the py-16 PDF editor.

- Custom title (1–60 printable ASCII characters), background, title bar, title text, normal status, success, error, destination folder text, action area and action text.
- Five presets: Classic, DOOM, Terminal, Ocean and Light. `Reset` restores all settings. Presets retain a custom title.
- Select a color role and click one of the 16 preview swatches or enter any py-16 palette index from 0 to 255.
- Live preview of five states: Ready to extract, Extracting, Ready to start, Completed and Error. The first 16 RGB preview colors and font are approximate; higher indices appear gray in the desktop editor but are passed unchanged to the actual console palette.
- The design is embedded directly into the Python script during SFX export. No extra files or GUI dependencies are needed in the cart. The design is retained for the current editor session; previously exported carts keep their settings. The visible action areas are still activated using Z/A, not the mouse.
- Installed project contents, native launcher, hashes and installation folder remain identical when only the design changes.

### Canvas background (added in 2.0.3)

- Select `Import .p16canvas` in the SFX Design Editor. The image appears behind the existing interface in the live preview. `Remove` removes it; `Reset` also resets Canvas settings. Color presets retain the image.
- `Index 0 transparent` (default): pixels 00 show the selected background color. Disable it for black 00 pixels. Index 07 remains an ordinary image pixel. `Show title bar and title` can hide the title row; status, destination folder and action area remain visible.
- Supports complete 256×224 V2 files (224 rows of 512 hexadecimal characters each) and older V1 files (256 hexadecimal characters per row). Comments and blank lines are allowed. Incomplete, mixed-version or invalid rows are rejected with an error message.
- The 57,344 palette indices are compressed losslessly and embedded directly in the SFX code. The original file is not required. To install the original as a project resource as well, add it separately using Add Files.
- At runtime the pixels are uploaded once into the SFX cart's own sprite sheet and subsequently rendered with 16 sprite blocks per frame. No additional Python libraries are needed. Rendering assumes the usual py-16 sprite transparency for index 0. The native project loader remains unchanged. The real engine and web player have not been retested graphically.
- As before, palette indices from 16 onwards appear gray in the preview; all original indices are preserved in the cart. The Canvas file does not contain an RGB palette.

Python API: `from p16archiv.canvas import load_p16canvas`; `design={"canvas": load_p16canvas("image.p16canvas"), "canvas_transparent": True, "show_header": False}`.

A canonical test file is available at `examples/sfx_background.p16canvas`.

API example:

```python
script = build_sfx_script(content, "main.py", design={
    "title": "MY GAME", "background": 0, "header": 2,
    "title_color": 10, "button": 8, "button_text": 7,
})
```

Unspecified color fields use defaults. Invalid values are rejected before export.

## Python API

```python
from p16archiv import build_archive, build_sfx_script

content = build_archive(entries, author="Me")  # (source file, relative archive path)
script = build_sfx_script(content, "main.py", exclude_cache=True)
```

The existing three positional arguments to `build_sfx_script` remain valid. `exclude_cache` and `compression` are optional keyword arguments. `p16archiv.launcher.discover_entries(entries)` returns `(archive path, mode)` pairs (`python` or `native`). `build_sfx_script` strictly validates the source archive (file count, end marker, per-file hashes, global hash and paths) when creating an SFX. Since 2.1.0, the desktop extractor, Verify and SFX builder share the same strict parser; since 2.2.0 it reads both legacy and compressed formats. Existing older SFX carts are not automatically repaired; regenerate them from the original files.

## Limitations and security

- The loader expects exactly one conventional `py16.run(update, draw[, init])` call at module level or in a standard main guard. Nested boot functions, dynamically resolved engine calls, additional run options, and arbitrary Python applications with their own event loops are not generally supported. Unrecognized starters are reported when creating the SFX. Projects that shadow engine or standard-library modules are rejected.
- There is no Python sandbox: launching executes trusted project code. SHA-256 provides integrity checking, not publisher authentication. Extra files in the installation folder are not covered by the hashes; module isolation is not a security boundary. Projects with background threads that need relative paths or dynamic local imports outside callbacks are not covered.
- Opening the generated native launcher directly does not repeat the SFX installation check. Use the SFX for verified installation and launch.
- Console v1.2 and the web player are not included in this ZIP. The generic loader has been tested with a simulated engine; the earlier Doom-specific variant was confirmed by the user on the real console and in the web player. The generic loader and the new compressed SFX still need separate testing there. Web-player audio and UX are outside this release.

## Tests

```bash
python3 -m unittest discover -s tests -v
```

The tests require neither Pygame nor an installed py-16 engine. They test actual SFX extraction and the generated launcher with a simulated engine. They do not replace graphical testing on the console.
