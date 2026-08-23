# Premium YouTube Audio Engine

Interactive CLI that downloads audio from YouTube via yt-dlp, enriches it with Deezer metadata (iTunes as a fallback) + LRCLIB lyrics, and embeds tags/cover art using mutagen when available.

Features
- Detects music tracks and attempts to fetch high-quality metadata and cover art (Deezer -> iTunes fallback).
- Fetches lyrics via LRCLIB when available and embeds them.
- Supports MP3, M4A, FLAC, Opus/Ogg output (via ffmpeg).
- SponsorBlock removal, thumbnail embedding, and metadata enforcement with mutagen.

Quickstart
1. Install ffmpeg (required) and Python 3.8+.
   - Linux: use your distro package manager, e.g. `sudo apt install ffmpeg`.
   - macOS: `brew install ffmpeg` (Homebrew).
   - Windows: download from https://ffmpeg.org/ or use a package manager like choco/scoop.
   - Termux (Android): `pkg install ffmpeg python` (Termux package manager).

2. Run the installer to create a virtual environment and install Python dependencies (recommended):

   python install.py

   The installer will offer to create a `.venv` virtual environment and install the packages from `requirements.txt` into it.

3. Run the tool:

   python audio.py

   Or, if you used the installer and activated the `.venv`:

   .venv/bin/python audio.py    # Linux/macOS/Termux
   .venv\Scripts\python.exe audio.py  # Windows

Notes
- ffmpeg must be installed and on PATH for audio extraction/conversion.
- If `mutagen` is not installed, the script will still run but HQ art/lyrics embedding will be disabled.
- Termux: Downloaded audio files are typically saved to `/data/data/com.termux/files/home/` or the storage directory `/sdcard/` depending on permissions. Use file managers or the `ls` command to locate them.

Files added in this repository root
- audio.py (main interactive script)
- install.py (installer TUI)
- requirements.txt (Python deps)
- README.md (this file)
- DISCLAIMER.md (copyright / legal notice)

Troubleshooting
- If metadata/lyrics lookups fail silently, run with `--debug` to see network timeouts/HTTP errors.
- If cover art doesn't embed, ensure `mutagen` is installed and the format supports embedding.

Contributing
Feel free to open issues or pull requests. Keep network calls limited to avoid accidental rate limits.
