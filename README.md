# py16archiv

Archive and self-extracting cartridge tools for the py-16 fantasy console.

- A native, text-based `.p16archiv` format with per-file and whole-archive SHA-256 checks, optional per-member compression and a strict parser
- ZIP and TAR import/export
- Self-extracting Python carts (SFX) that install and start games on the console
- Authenticated file encryption, detached Ed25519 signatures and a local trusted-key store
- Batch jobs, build profiles, damaged-archive recovery
- A Tkinter desktop app and a headless CLI that share the same code

Nothing is ever executed while packing, verifying or detecting start files: Python starters are only parsed.

## Installation

Python 3.10 or newer.

```sh
pip install .                 # core: archives, ZIP/TAR, SFX carts, recovery
pip install ".[security]"     # AES-256-GCM / ChaCha20-Poly1305, Argon2id, Ed25519 signatures
pip install ".[dnd]"          # drag and drop in the desktop app (tkinterdnd2)
```

The desktop app needs Tkinter (on Debian/Ubuntu: `sudo apt install python3-tk`). The default encryption (`encrypt`) and signatures need the `cryptography` package from the `security` extra.

The legacy Hypercube7D cipher is optional. It is loaded from an installed `hypercube7d` package, or from a loose copy (`cipher.py`, `exceptions.py`) in a folder you name explicitly with an absolute path:

```sh
export P16ARCHIV_HYPERCUBE7D_DIR=/opt/hypercube7d
```

Files with those names in the current folder are never imported.

## Quick start

```sh
p16archiv                                   # desktop app (same as: python -m py16archiv)
p16archiv pack mygame/ -o mygame.p16archiv  # folder contents become archive paths
p16archiv verify mygame.p16archiv
p16archiv list mygame.p16archiv --search data/
p16archiv extract mygame.p16archiv -o out/
p16archiv sfx mygame/ -o mygame_cart.py --detect
p16archiv convert mygame.p16archiv -o mygame.zip
```

Existing outputs are only replaced with `--force`. Extraction never replaces a different file; identical files are reused.

## Commands

| Area | Commands |
| --- | --- |
| Archives | `pack`, `list`, `info`, `verify`, `extract`, `diff` |
| Editing | `convert`, `recompress`, `add`, `remove`, `rename`, `metadata` |
| SFX carts | `detect`, `sfx`, `pdf` |
| Encryption | `encrypt`, `decrypt`, `crypto-info` |
| Signatures | `keygen`, `sign`, `verify-signature`, `key-fingerprint`, `trust-add`, `trust-list`, `trust-remove` |
| Batch | `batch-verify`, `batch-pack`, `batch-extract`, `batch-convert`, `batch-recompress`, `batch-sign`, `batch-run` |
| Recovery | `recover`, `repair` |
| Desktop | `gui` (also the default without arguments) |

`p16archiv <command> -h` lists every option. Common ones:

- `-m/--method {auto,store,zlib,lzma,bzip2}`: compression for native archives (default `auto`). For ZIP, `auto` means DEFLATE; TAR compression follows the file suffix.
- `--author`, `--note`, `--link` (repeatable): archive metadata.
- `--exclude-cache`: leave out `__pycache__`, `.pyc` and `.pyo`.
- `--member PATH` (repeatable, `extract`): exact archive paths to extract.
- The output suffix selects the format: `.p16archiv`, `.zip`, `.tar`, `.tar.gz`/`.tgz`, `.tar.bz2`/`.tbz2`, `.tar.xz`/`.txz`.

### Automation

- `--json` prints machine-readable results on stdout.
- Errors go to stderr as `Error: …`, with control characters escaped.
- `--password-stdin` reads one password line from stdin. Without it, the password is asked for with a hidden prompt, never echoed.

| Exit code | Meaning |
| --- | --- |
| 0 | Success |
| 1 | `diff` found differences |
| 2 | Error, invalid input or failed verification (also: a failed batch job, `recover` found nothing, usage errors) |
| 130 | Interrupted or cancelled |

## Desktop app

| Tab | Purpose |
| --- | --- |
| Archive & Unpack | Collect files and folders, pack, verify, unpack, legacy Hypercube7D encryption, SFX export |
| PDF Manual (SFX-Cart) | Manual text embedded in SFX carts |
| SFX Design Editor | Presets, title, palette colors, `.p16canvas` background, live preview |
| Archive Explorer | Browse, search and preview native, ZIP and TAR archives; extract, rename, add, remove, edit metadata, Save As |
| Studio Tools | Batch verification, archive comparison, `.p16profile` build profiles |
| Security Manager | AES/ChaCha encryption, key pairs, signing, verification, trusted keys |
| Recovery & Streaming | Scan and repair damaged archives, cancellable streaming pack |
| Batch & Settings | Job queue, `.p16batch` plans, reports, preferences and history |

Long operations run in background threads. Workers never touch Tk directly; they hand progress and results to the main thread.

## Native archive format

UTF-8 text. STORE archives (format version 1) look like this:

```text
###### head ######
author = "Ada"
creation date = "2026-12-11"
links = ["https://example.com"]
directory numbers = 2
data hash = "feb8229a…"
note = "Demo"
###### 1/2 ######
id = 1
hash = "98ea6e4f…"
directory = ""
name = "readme.txt"
contents = "aGkK"
>>>>>>END FILE<<<<<<
###### 2/2 ######
…
>>>>>>END DATA<<<<<<
```

Compressed archives (version 2) start with the line `# P16ARCHIV v2` and replace `contents` with three lines:

```text
compression = "zlib"
size = 3
payload = "eJzLyOQCAAIXANw="
```

Rules:

- `hash` is the SHA-256 of a member's original bytes. `data hash` is the SHA-256 of all original member bytes, concatenated in order.
- Members are numbered `1..N` in order. The payload is Base64.
- Paths are relative POSIX paths. They may not contain `..`, Windows-reserved names or the characters `\ : < > " | ? *`.
- No two paths may differ only in case, and no file may also be used as a folder name.
- Codecs: `store`, `zlib`, `lzma` (XZ), `bzip2`. Decompression is bounded by the declared size.
- `auto` picks the smallest result per member, STORE included. To save time, members of 1 MiB or more are stored without trying the codecs when four spread samples do not shrink with fast DEFLATE and none of 16 anchors repeats elsewhere in the file. Repetition that every anchor misses can still cost a little compression. Smaller members always try every codec.

Verification and extraction of native archives stream with bounded memory. Packing writes straight into a hidden temporary file beside the output, verifies it and then publishes it.

## SFX carts

`p16archiv sfx` (or the desktop app) turns files, a folder or an existing archive (`--from-archive`) into a single Python cart. On the console, pressing Z / (A) extracts the files into `extracted_p16_<name>_<id>/` next to the cart and then starts the game.

### Start file (`--autorun PATH` or `--detect`)

- **None:** extract only.
- **`.p16` / `.pdf`:** a native cart, started with `py16.run_cart`.
- **`.py`:** a conventional Python starter with exactly one `py16.run(update, draw[, init])` call. The call must be a top-level statement or inside an `if __name__ == "__main__":` guard. Only the call target (and the guard condition) is replaced. The game runs in the cart's engine loop with its own module scope, and comments and line numbers stay as written. Cache files are left out unless you pass `--include-cache`.

### Payload

- The cart holds a manifest (`[path, size, sha256]` per file) and the raw file bytes in manifest order. The bytes are compressed once (`-m auto|store|zlib`) and Base64-encoded once.
- One SHA-256 covers the manifest and the payload. The whole payload is checked before anything is written.
- Extraction is spread over frames (about 10 ms of work per frame) and shows a percentage.
- Each file is written atomically. Files cut off by an interrupted older cart are completed. A file that was changed otherwise is never overwritten. Data files changed by the game (caches, saves, settings) are kept and do not block the start; program files must match the manifest.
- If the installation is already complete, the cart skips the extraction and can be started right away.
- The installation folder name has been stable since 2.0.1. Changing the design or the cart format never causes a reinstall.

### PDF cartridges

```sh
p16archiv pdf mygame/ -o mygame.pdf --autorun main.py --title "MY GAME" --author "Me" \
  --cover title.png --background "#000000" --band "#990000" --title-color "#FFFFFF" \
  --manual manual.txt --shot "fight.png=First fight" --shot "boss.png=The boss"
```

This needs py-16 with its PDF extra (`pip install "py-16[pdf]" pillow`). Colors are palette numbers (0-255) or `#RRGGBB`, which selects the nearest palette color. Screenshots (at most 16) appear at the end of the manual, or where the manual file says `@image 1 50%`; `@page` starts a new page. Do not open the generated `.py` of a large SFX cart in an editor: the payload is a single line with millions of characters.

### Design

Presets (`--preset`), a title (`--title`, 1–60 printable ASCII characters), palette colors (0–255), an optional 256×224 `.p16canvas` background (`--canvas`, `--opaque-canvas`), `--hide-header`, and a manual (`--manual`).

## Encryption

`p16archiv encrypt` writes the authenticated P16A v1 envelope (`.p16enc`) and accepts any file up to 128 MiB:

| Offset | Size | Field |
| ---: | ---: | --- |
| 0 | 4 | `P16A` |
| 4 | 1 | Version `1` |
| 5 | 1 | Algorithm: `1` AES-256-GCM (default), `2` ChaCha20-Poly1305 |
| 6 | 1 | KDF: `1` Argon2id, `2` scrypt |
| 7 | 9 | KDF parameters (Argon2id: `>IIB` time, memory KiB, parallelism; scrypt: `>BII` log2 N, r, p) |
| 16 | 16 | Salt |
| 32 | 12 | Nonce |
| 44 | n + 16 | Ciphertext and tag |

- The 44-byte header is the associated data, so every header field is authenticated.
- KDF defaults: Argon2id with t=3, m=64 MiB, p=4 when `argon2-cffi` is installed, otherwise scrypt with N=2^16, r=8, p=1. Choose explicitly with `--kdf`.
- Every file gets a fresh salt and nonce.
- Decryption authenticates everything before writing any plaintext.
- Encryption is one-shot, not streaming.
- `crypto-info` shows the header. It does not prove the file is valid.

`--algorithm hypercube7d` selects the legacy Hypercube7D format (`.p16Xarc7d`) for compatibility. `decrypt` detects both formats. Hypercube7D has not been independently reviewed; use AES-256-GCM for new files.

## Signatures and trusted keys

- `keygen` creates an Ed25519 key pair: an encrypted PKCS#8 private key and a PEM public key.
- `sign` writes a detached `.p16sig` JSON file. It signs `"P16ARCHIV detached signature v1\0"` plus the SHA-256 of the exact file bytes.
- `verify-signature` needs a public key you trust: either `--public-key FILE`, or `--fingerprint` for a key in the local store `~/.p16archiv/trusted_keys.json`.
- A fingerprint is the SHA-256 of the raw public key. `trust-add` only accepts a key together with a fingerprint you confirmed independently.
- The store is a local list protected by your OS account. It is not a certificate authority and has no revocation.

## Batch jobs, profiles, settings

- The `batch-*` commands and `.p16batch` plans run independent jobs one after another. Jobs never overwrite anything and each has its own result; reports are JSON.
- Plans are versioned JSON with absolute paths: at most 1,000 jobs and 2 MiB. They never contain passwords, key locations or commands, and loading a plan does not run it.
- `.p16profile` build profiles store author, note, links, start file, compression and the cache policy, but no paths or passwords.
- `~/.p16archiv/settings.json` holds compression defaults, recent archives (20) and batch history (100). Files from other releases with the same schema version load: missing settings get their defaults, and unknown ones are kept.

## Recovery

- `recover` scans a damaged native, unencrypted archive. It keeps every complete block that has a safe path and a matching per-file SHA-256.
- `repair` writes those members into a new archive and never touches the source.
- Global integrity cannot be established, original metadata is not copied, and missing bytes cannot be restored.

## ZIP and TAR

- Regular files are imported and exported with their paths and bytes. Empty folders, timestamps, permissions and P16 metadata are not kept.
- Not supported: encrypted ZIP, 7z, RAR.
- ZIP and TAR archives are processed in memory (container up to 640 MiB). Exports are read back and compared before they are published.

## Safety notes and limits

- **No-clobber publication:** an atomic "rename unless the target exists" (Linux, macOS, Windows), then a hard link, and only on file systems without either (some FAT/exFAT/NTFS drivers) an exclusively created placeholder. An existing file is never replaced.
- **Temporary files:** hidden `.p16archiv-*.tmp`, `.p16pack-*` and `.p16archiv-stage-*` entries live beside the output or on the destination volume. They are removed on success and on errors, but can remain after a hard crash or power loss.
- **Permissions:** on POSIX systems, archives, carts and extracted files get the usual permissions for new files (0666 minus your umask). Private keys, the trust store, settings and decrypted files are owner-only (0600).
- **Symlinks:** symbolic-link inputs and destinations are refused.

| Limit | Value |
| --- | --- |
| Compressed (V2) member / archive, decoded | 256 MiB / 512 MiB |
| Members per native archive (streaming) | 100,000 |
| ZIP/TAR container in memory | 640 MiB |
| SFX payload | 512 MiB |
| P16A plaintext | 128 MiB |
| Batch plan | 1,000 jobs, 2 MiB |
| Trusted keys | 1,000 |

## Development

```sh
python -m pytest                    # from the repository root; GUI tests skip without a display
xvfb-run -a python -m pytest        # include the Tk tests
ruff check . && ruff format --check .
```

- `tests/fatlike_fs.py` is a small FUSE file system that behaves like FAT/exFAT drivers: no hard links, no rename flags. To run `tests/test_fileio.py` against it, or against a real USB stick, set `P16ARCHIV_FATLIKE_DIR` to a folder on that volume.
- The version is defined once, in `p16archiv/_version.py`.
- See `CHANGELOG.md` for the history and the tested scope of each release.
