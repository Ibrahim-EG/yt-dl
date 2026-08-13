#!/usr/bin/env python3
"""                                               Premium YouTube Audio Engine                      =============================
Interactive CLI that downloads audio from YouTube via yt-dlp, enriches it                           with Deezer metadata (iTunes as a fallback) + LRCLIB lyrics, and embeds                             everything with mutagen so tags are consistent across MP3 / M4A / FLAC /
Opus / Ogg.                                       
Requirements:
    pip install yt-dlp mutagen
    (ffmpeg must be installed and on PATH)

Run with --debug to see why an API lookup failed (timeout, 404, rate
limit, etc.) instead of it silently doing nothing.

Speed notes: metadata/lyrics lookups are capped at 2 short-timeout network
calls each, and the cover art image is downloaded exactly once - not
handed off to yt-dlp's own thumbnail pipeline and then re-fetched.
"""

import sys
import os
import re
import json
import logging
import base64
import urllib.request
import urllib.parse
import urllib.error
from pathlib import Path
from typing import Optional, Tuple

try:
    import yt_dlp
    from yt_dlp.postprocessor.common import PostProcessor
except ImportError:
    print("Missing dependency: yt-dlp. Install with: pip install yt-dlp")
    sys.exit(1)

try:
    from mutagen.id3 import ID3, APIC, USLT, TIT2, TPE1, ID3NoHeaderError
    from mutagen.mp4 import MP4, MP4Cover
    from mutagen.flac import FLAC, Picture
    from mutagen.oggopus import OggOpus
    from mutagen.oggvorbis import OggVorbis
    MUTAGEN_AVAILABLE = True
except ImportError:
    MUTAGEN_AVAILABLE = False

API_TIMEOUT = 4  # seconds - kept short so a slow/rate-limited API doesn't stall the whole run


# --------------------------------------------------------------------------- #
# Console styling / logging
# --------------------------------------------------------------------------- #

class Colors:
    CYAN = '\033[96m'
    GREEN = '\033[92m'
    YELLOW = '\033[93m'
    RED = '\033[91m'
    PURPLE = '\033[95m'
    RESET = '\033[0m'
    BOLD = '\033[1m'


def setup_logging(debug: bool) -> None:
    level = logging.DEBUG if debug else logging.WARNING
    logging.basicConfig(
        level=level,
        format=f"{Colors.YELLOW}[log]{Colors.RESET} %(levelname)s: %(message)s",
    )


def clear_screen() -> None:
    os.system('clear' if os.name == 'posix' else 'cls')


def show_banner() -> None:
    clear_screen()
    print(Colors.CYAN + Colors.BOLD + "=" * 50)
    print("      \U0001F3B6 PREMIUM YOUTUBE AUDIO ENGINE \U0001F3B6      ")
    print("=" * 50 + Colors.RESET)
    print(Colors.PURPLE + " Features Active: " + Colors.RESET + "SponsorBlock, HQ Art Injection,")
    print(" Auto-Lyrics, Metadata Tagging, Size Estimator.\n")
    if not MUTAGEN_AVAILABLE:
        print(Colors.YELLOW + " [!] mutagen not installed - HQ art/lyrics embedding disabled." + Colors.RESET)
        print(Colors.YELLOW + "     Install with: pip install mutagen\n" + Colors.RESET)


# --------------------------------------------------------------------------- #
# Output directory (cross platform)
# --------------------------------------------------------------------------- #

def get_output_dir() -> Path:
    """Pick the first writable candidate directory. Prefers the Android/
    Termux shared downloads folder, then the user's Downloads folder on
    Windows/Mac/Linux, then the current directory as a last resort."""
    candidates = [
        Path("/sdcard/downloads"),          # Android / Termux
        Path.home() / "Downloads",          # Windows / Mac / Linux
        Path.cwd(),                          # last resort
    ]

    for candidate in candidates:
        try:
            candidate.mkdir(parents=True, exist_ok=True)
            probe = candidate / ".write_test"
            probe.touch()
            probe.unlink()
            return candidate
        except Exception as e:
            logging.debug(f"Output dir candidate rejected: {candidate} ({e})")
            continue

    return Path.cwd()


# --------------------------------------------------------------------------- #
# Title cleaning / query building
# --------------------------------------------------------------------------- #

_NOISE_PATTERNS = [
    r'\(official\s*(music\s*)?video\)',
    r'\(official\s*audio\)',
    r'\(official\s*lyrics?\s*video\)',
    r'\(lyrics?\s*video\)',
    r'\(audio\)',
    r'\(visualizer\)',
    r'\[official\s*(music\s*)?video\]',
    r'\[official\s*audio\]',
    r'\[lyrics?\s*video\]',
    r'\bofficial\s*(music\s*)?video\b',
    r'\bofficial\s*audio\b',
    r'\bofficial\s*lyrics?\s*video\b',
    r'\blyrics?\s*video\b',
    r'\bhd\b',
    r'\b4k\b',
    r'\bhq\b',
]


def clean_title(raw_title: str) -> str:
    """Strip common YouTube noise tokens without being so aggressive that
    it eats the actual track name."""
    title = raw_title or ""
    for pattern in _NOISE_PATTERNS:
        title = re.sub(pattern, '', title, flags=re.IGNORECASE)
    title = re.sub(r'\s{2,}', ' ', title).strip(" -|_\u2013\u2014")
    return title


def guess_artist_track(raw_title: str) -> Tuple[Optional[str], str]:
    """Try to split 'Artist - Track' style titles after cleaning."""
    cleaned = clean_title(raw_title)
    for sep in (' - ', ' \u2013 ', ' \u2014 ', ' | '):
        if sep in cleaned:
            artist, _, track = cleaned.partition(sep)
            artist, track = artist.strip(), track.strip()
            if artist and track:
                return artist, track
    return None, cleaned


def best_query(info: dict) -> str:
    """Single best-guess search query - used to keep lookups to one shot
    in the common case."""
    yt_track, yt_artist = info.get('track'), info.get('artist')
    if yt_track and yt_artist:
        return f"{yt_artist} {yt_track}"
    guess_a, guess_t = guess_artist_track(info.get('title', ''))
    if guess_a and guess_t:
        return f"{guess_a} {guess_t}"
    return clean_title(info.get('title', ''))


# --------------------------------------------------------------------------- #
# Metadata lookup - Deezer first (fast, no key, 1000x1000 art), iTunes as
# a single fallback if Deezer has nothing.
# --------------------------------------------------------------------------- #

def has_latin_letters(text: str) -> bool:
    return bool(re.search(r'[A-Za-z]', text or ''))


def script_mismatch(query: str, *result_fields: str) -> bool:
    """Deezer (and some other APIs) localize artist/title names based on
    the request's IP/geolocation - a Latin-script query can come back with
    the artist (or title) transliterated into Arabic, Cyrillic, etc, even
    while other fields stay in Latin script. If the query was Latin-script
    and ANY individual result field isn't, treat the whole match as
    unreliable rather than silently tagging the file with a name that
    won't match anything else (lyrics providers, etc)."""
    if not has_latin_letters(query):
        return False  # query itself wasn't Latin-script, nothing to compare against
    for field in result_fields:
        if field and re.search(r'\w', field, re.UNICODE) and not has_latin_letters(field):
            return True
    return False


def deezer_search(term: str) -> Optional[dict]:
    if not term.strip():
        return None
    url = f"https://api.deezer.com/search?q={urllib.parse.quote(term)}&limit=1"
    req = urllib.request.Request(url, headers={
        'User-Agent': 'Mozilla/5.0',
        'Accept-Language': 'en-US,en;q=0.9',
    })
    try:
        with urllib.request.urlopen(req, timeout=API_TIMEOUT) as resp:
            data = json.loads(resp.read().decode('utf-8'))
            results = data.get('data') or []
            if not results:
                logging.debug(f"Deezer: no results for {term!r}")
                return None
            hit = results[0]
            title = hit.get('title')
            artist = (hit.get('artist') or {}).get('name')
            if script_mismatch(term, title, artist):
                logging.debug(f"Deezer: discarding localized/transliterated match "
                               f"({artist!r} - {title!r}) for query {term!r}")
                return None
            return {
                'title': title,
                'artist': artist,
                'thumbnail': (hit.get('album') or {}).get('cover_xl')
                             or (hit.get('album') or {}).get('cover_big'),
            }
    except urllib.error.HTTPError as e:
        logging.warning(f"Deezer HTTP error for {term!r}: {e.code} {e.reason}")
    except urllib.error.URLError as e:
        logging.warning(f"Deezer network error for {term!r}: {e.reason}")
    except TimeoutError:
        logging.warning(f"Deezer request timed out for {term!r}")
    except json.JSONDecodeError:
        logging.warning(f"Deezer returned invalid JSON for {term!r}")
    except Exception as e:
        logging.warning(f"Deezer unexpected error for {term!r}: {e}")
    return None


def itunes_search(term: str) -> Optional[dict]:
    if not term.strip():
        return None
    url = f"https://itunes.apple.com/search?term={urllib.parse.quote(term)}&entity=song&limit=1"
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
    try:
        with urllib.request.urlopen(req, timeout=API_TIMEOUT) as resp:
            data = json.loads(resp.read().decode('utf-8'))
            if data.get('resultCount', 0) > 0:
                result = data['results'][0]
                title, artist = result.get('trackName'), result.get('artistName')
                if script_mismatch(term, title, artist):
                    logging.debug(f"iTunes: discarding localized/transliterated match "
                                   f"({artist!r} - {title!r}) for query {term!r}")
                    return None
                overrides = {'title': title, 'artist': artist}
                hq_art = result.get('artworkUrl100', '')
                if hq_art:
                    overrides['thumbnail'] = hq_art.replace('100x100bb', '1000x1000bb')
                return overrides
            logging.debug(f"iTunes: no results for {term!r}")
            return None
    except urllib.error.HTTPError as e:
        logging.warning(f"iTunes HTTP error for {term!r}: {e.code} {e.reason}")
    except urllib.error.URLError as e:
        logging.warning(f"iTunes network error for {term!r}: {e.reason}")
    except TimeoutError:
        logging.warning(f"iTunes request timed out for {term!r}")
    except json.JSONDecodeError:
        logging.warning(f"iTunes returned invalid JSON for {term!r}")
    except Exception as e:
        logging.warning(f"iTunes unexpected error for {term!r}: {e}")
    return None


def fetch_track_metadata(info: dict) -> dict:
    """At most 2 network calls total: Deezer, then iTunes only if Deezer
    came up empty."""
    query = best_query(info)
    if not query:
        return {}

    logging.debug(f"Metadata query: {query!r}")
    result = deezer_search(query)
    if result and result.get('title') and result.get('artist'):
        logging.debug("Matched via Deezer")
        return result

    result = itunes_search(query)
    if result and result.get('title') and result.get('artist'):
        logging.debug("Matched via iTunes (Deezer fallback)")
        return result

    return {}


# --------------------------------------------------------------------------- #
# Lyrics lookup - at most 2 calls: exact match, then feat.-stripped retry.
# --------------------------------------------------------------------------- #

def strip_features(artist: str) -> str:
    """'Artist A feat. Artist B' -> 'Artist A' so LRCLIB's exact-match
    lookup has a better chance of succeeding."""
    parts = re.split(r'\bfeat\.?\b|\bft\.?\b|\bfeaturing\b|,|&', artist, flags=re.IGNORECASE)
    return parts[0].strip() if parts else artist


def lrclib_get(artist: str, track: str) -> Optional[str]:
    url = (
        "https://lrclib.net/api/get"
        f"?artist_name={urllib.parse.quote(artist)}&track_name={urllib.parse.quote(track)}"
    )
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
    try:
        with urllib.request.urlopen(req, timeout=API_TIMEOUT) as resp:
            data = json.loads(resp.read().decode('utf-8'))
            return data.get('plainLyrics') or None
    except urllib.error.HTTPError as e:
        if e.code != 404:
            logging.warning(f"LRCLIB HTTP error: {e.code} {e.reason}")
        else:
            logging.debug(f"LRCLIB: no exact match for {artist!r} - {track!r}")
    except urllib.error.URLError as e:
        logging.warning(f"LRCLIB network error: {e.reason}")
    except Exception as e:
        logging.warning(f"LRCLIB unexpected error: {e}")
    return None


def fetch_lyrics(artist: str, track: str) -> Optional[str]:
    lyrics = lrclib_get(artist, track)
    if lyrics:
        return lyrics

    stripped = strip_features(artist)
    if stripped != artist:
        lyrics = lrclib_get(stripped, track)
        if lyrics:
            return lyrics

    logging.debug(f"LRCLIB: no lyrics found for {artist!r} - {track!r}")
    return None


# --------------------------------------------------------------------------- #
# Music detection + metadata enrichment orchestration
# --------------------------------------------------------------------------- #

def looks_like_music(info: dict) -> bool:
    """Loose-but-cheap heuristic. We no longer need to be ultra-strict
    here because a lookup is only 1-2 fast calls - a miss just means we
    keep YouTube's own title/artist, so it's safe to attempt more often."""
    yt_track, yt_artist = info.get('track'), info.get('artist')
    if yt_track and yt_artist:
        return True

    categories = [c.lower() for c in (info.get('categories') or [])]
    if 'music' in categories:
        return True

    uploader = (info.get('uploader') or '').lower()
    title = (info.get('title') or '').lower()

    music_signals = ['vevo', 'records', ' music', 'official audio', 'official video',
                      'lyric video', 'official music video']
    return any(sig in uploader for sig in music_signals) or any(sig in title for sig in music_signals)


def detect_and_fetch_music_data(info: dict) -> dict:
    """Checks if the video is plausibly a song, then fetches Deezer/iTunes
    metadata + LRCLIB lyrics (max ~4 short network calls total)."""
    if not looks_like_music(info):
        logging.debug("Music detection: no music signal found, skipping enrichment")
        return {}

    print(Colors.PURPLE + "\n[*] \U0001F3B6 Music Track Detected! Enhancing Metadata..." + Colors.RESET)

    overrides = fetch_track_metadata(info)
    if overrides.get('title') and overrides.get('artist'):
        print(Colors.GREEN + f"   -> Found Match: {overrides['artist']} - {overrides['title']}" + Colors.RESET)
        if overrides.get('thumbnail'):
            print(Colors.GREEN + "   -> High-Quality Cover Art found." + Colors.RESET)

        lyrics = fetch_lyrics(overrides['artist'], overrides['title'])
        if lyrics:
            overrides['lyrics'] = lyrics
            print(Colors.GREEN + "   -> Lyrics found." + Colors.RESET)
        else:
            print(Colors.YELLOW + "   -> No lyrics found (run with --debug to see why)." + Colors.RESET)
    else:
        print(Colors.YELLOW + "   -> No confident metadata match; keeping YouTube's title/artist." + Colors.RESET)

    return overrides


# --------------------------------------------------------------------------- #
# Info / size preview
# --------------------------------------------------------------------------- #

def fetch_info(url: str) -> Tuple[bool, dict]:
    print(Colors.YELLOW + "[*] Analyzing link & calculating file size..." + Colors.RESET)
    ydl_opts_info = {
        'quiet': True,
        'noplaylist': True,
    }
    try:
        with yt_dlp.YoutubeDL(ydl_opts_info) as ydl:
            info = ydl.extract_info(url, download=False)

            overrides = detect_and_fetch_music_data(info)

            title = overrides.get('title', info.get('title', 'Unknown Title'))
            channel = overrides.get('artist', info.get('uploader', 'Unknown Artist'))
            duration = info.get('duration', 0) or 0

            size_bytes = info.get('filesize_approx') or info.get('filesize')
            size_mb = (size_bytes / (1024 * 1024)) if size_bytes else (duration / 60) * 1.2

            mins, secs = divmod(int(duration), 60)

            print(Colors.GREEN + "\n--- Track Details ---" + Colors.RESET)
            print(f"{Colors.BOLD}Title:{Colors.RESET}   {title}")
            print(f"{Colors.BOLD}Artist:{Colors.RESET}  {channel}")
            print(f"{Colors.BOLD}Length:{Colors.RESET}  {mins}:{secs:02d}")
            print(f"{Colors.BOLD}Est Size:{Colors.RESET} ~{size_mb:.2f} MB")
            print(Colors.GREEN + "---------------------\n" + Colors.RESET)
            return True, overrides
    except Exception as e:
        print(Colors.RED + f"[X] Could not fetch info: {e}" + Colors.RESET)
        logging.debug("fetch_info failure", exc_info=True)
        return False, {}


# --------------------------------------------------------------------------- #
# Tag enforcement (single postprocessor, single cover-art download)
# --------------------------------------------------------------------------- #

class TagEnforcerPP(PostProcessor):
    """Runs once, after FFmpeg has finished extracting audio. If we have
    override data (Deezer/iTunes match), this is the ONLY place cover art
    is ever downloaded from the network - we deliberately skip handing the
    HQ thumbnail URL to yt-dlp's own thumbnail pipeline, since that meant
    the image was being fetched twice (once by yt-dlp, once for tagging)
    for no benefit. mutagen writes title/artist/lyrics/cover directly."""

    def __init__(self, downloader=None, overrides=None):
        super().__init__(downloader)
        self.overrides = overrides or {}

    def _download_cover_bytes(self) -> Optional[bytes]:
        thumb_url = self.overrides.get('thumbnail')
        if not thumb_url:
            return None
        try:
            req = urllib.request.Request(thumb_url, headers={'User-Agent': 'Mozilla/5.0'})
            with urllib.request.urlopen(req, timeout=8) as resp:
                return resp.read()
        except Exception as e:
            self.report_warning(f"Could not download HQ cover art: {e}")
            return None

    def run(self, info):
        if not self.overrides or not MUTAGEN_AVAILABLE:
            if self.overrides and not MUTAGEN_AVAILABLE:
                self.report_warning("mutagen not installed - skipping HQ tag embedding "
                                     "(pip install mutagen to enable it)")
            return [], info

        filepath = info.get('filepath')
        if not filepath or not os.path.exists(filepath):
            self.report_warning("Tag enforcement skipped: output file not found")
            return [], info

        ext = os.path.splitext(filepath)[1].lower()
        title = self.overrides.get('title')
        artist = self.overrides.get('artist')
        lyrics = self.overrides.get('lyrics')
        cover_bytes = self._download_cover_bytes()

        try:
            if ext == '.mp3':
                self._tag_mp3(filepath, title, artist, lyrics, cover_bytes)
            elif ext in ('.m4a', '.mp4'):
                self._tag_mp4(filepath, title, artist, lyrics, cover_bytes)
            elif ext == '.flac':
                self._tag_flac(filepath, title, artist, lyrics, cover_bytes)
            elif ext in ('.opus', '.ogg'):
                self._tag_ogg(filepath, ext, title, artist, lyrics, cover_bytes)
            else:
                self.report_warning(f"No mutagen tagging strategy for '{ext}', skipping enforcement")
                return [], info
            self.to_screen(f"Tagged final file ({ext}) with enhanced metadata")
        except Exception as e:
            self.report_warning(f"Mutagen tagging failed: {e}")

        return [], info

    @staticmethod
    def _tag_mp3(filepath, title, artist, lyrics, cover_bytes):
        try:
            tags = ID3(filepath)
        except ID3NoHeaderError:
            tags = ID3()
        if title:
            tags.setall('TIT2', [TIT2(encoding=3, text=title)])
        if artist:
            tags.setall('TPE1', [TPE1(encoding=3, text=artist)])
        if lyrics:
            tags.setall('USLT', [USLT(encoding=3, lang='eng', desc='', text=lyrics)])
        if cover_bytes:
            tags.delall('APIC')
            tags.add(APIC(encoding=3, mime='image/jpeg', type=3, desc='Cover', data=cover_bytes))
        tags.save(filepath, v2_version=3)

    @staticmethod
    def _tag_mp4(filepath, title, artist, lyrics, cover_bytes):
        mp4 = MP4(filepath)
        if title:
            mp4['\xa9nam'] = [title]
        if artist:
            mp4['\xa9ART'] = [artist]
        if lyrics:
            mp4['\xa9lyr'] = [lyrics]
        if cover_bytes:
            mp4['covr'] = [MP4Cover(cover_bytes, imageformat=MP4Cover.FORMAT_JPEG)]
        mp4.save()

    @staticmethod
    def _tag_flac(filepath, title, artist, lyrics, cover_bytes):
        flac = FLAC(filepath)
        if title:
            flac['title'] = [title]
        if artist:
            flac['artist'] = [artist]
        if lyrics:
            flac['lyrics'] = [lyrics]
        if cover_bytes:
            flac.clear_pictures()
            pic = Picture()
            pic.data = cover_bytes
            pic.type = 3
            pic.mime = 'image/jpeg'
            flac.add_picture(pic)
        flac.save()

    @staticmethod
    def _tag_ogg(filepath, ext, title, artist, lyrics, cover_bytes):
        cls = OggOpus if ext == '.opus' else OggVorbis
        audio = cls(filepath)
        if title:
            audio['title'] = [title]
        if artist:
            audio['artist'] = [artist]
        if lyrics:
            audio['lyrics'] = [lyrics]
        if cover_bytes:
            pic = Picture()
            pic.data = cover_bytes
            pic.type = 3
            pic.mime = 'image/jpeg'
            audio['metadata_block_picture'] = [base64.b64encode(pic.write()).decode('ascii')]
        audio.save()


# --------------------------------------------------------------------------- #
# Interactive flow
# --------------------------------------------------------------------------- #

def interactive_download() -> None:
    show_banner()

    url = input(Colors.BOLD + "[?] Enter YouTube URL: " + Colors.RESET).strip()
    if not url:
        return

    # Strip trackers / unnecessary query params from the URL.
    if "&" in url and "list=" not in url:
        url = url.split("&")[0]
    if "?" in url and "watch?v=" not in url and "list=" not in url:
        url = url.split("?")[0]

    success, overrides = fetch_info(url)
    if not success:
        proceed = input("Proceed anyway? (y/n): ").strip().lower()
        if proceed != 'y':
            return
        overrides = {}

    print(Colors.CYAN + "Select Format:" + Colors.RESET)
    print("  1) Best Native Stream (Opus/M4A) - Fastest")
    print("  2) MP3 - Best Compatibility for Cover Art")
    print("  3) M4A (AAC)")
    print("  4) FLAC (Lossless)")

    fmt_choice = input(Colors.BOLD + "\nChoice [1-4, default 1]: " + Colors.RESET).strip()
    fmt_map = {"1": "best", "2": "mp3", "3": "m4a", "4": "flac"}
    audio_format = fmt_map.get(fmt_choice, "best")
    bitrate = "320"

    if audio_format != "best":
        print(Colors.CYAN + "\nSelect Quality / Bitrate:" + Colors.RESET)
        print("  1) 320 kbps (Highest Quality)")
        print("  2) 256 kbps (High Quality)")
        print("  3) 192 kbps (Standard Quality)")
        print("  4) 128 kbps (Smaller File Size)")

        bit_choice = input(Colors.BOLD + "Choice [1-4, default 1]: " + Colors.RESET).strip()
        bit_map = {"1": "320", "2": "256", "3": "192", "4": "128"}
        bitrate = bit_map.get(bit_choice, "320")

    output_dir = get_output_dir()
    postprocessors = [
        {'key': 'SponsorBlock', 'categories': ['sponsor', 'intro', 'outro', 'selfpromo', 'interaction']},
    ]

    if audio_format != "best":
        postprocessors.append({
            'key': 'FFmpegExtractAudio',
            'preferredcodec': audio_format,
            'preferredquality': bitrate,
        })
    else:
        postprocessors.append({'key': 'FFmpegExtractAudio', 'preferredcodec': 'best'})

    # When we have an override match, skip yt-dlp's own thumbnail
    # download+embed pipeline entirely - TagEnforcerPP fetches the HQ art
    # once and embeds it directly, which is both faster (no ffmpeg jpg
    # conversion subprocess) and more reliable across containers.
    have_hq_art = bool(overrides.get('thumbnail'))
    ydl_opts = {
        'format': 'bestaudio/best',
        'outtmpl': str(output_dir / '%(title)s (%(id)s).%(ext)s'),
        'writethumbnail': not have_hq_art,
        'quiet': False,
        'no_warnings': True,
        'continuedl': True,
    }

    if not have_hq_art:
        postprocessors.append({'key': 'FFmpegThumbnailsConvertor', 'format': 'jpg'})
        postprocessors.append({'key': 'EmbedThumbnail'})
    postprocessors.append({'key': 'FFmpegMetadata'})
    ydl_opts['postprocessors'] = postprocessors

    try:
        print(Colors.CYAN + f"\n[*] Engaging Engine... downloading to {output_dir}" + Colors.RESET)
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            ydl.add_post_processor(TagEnforcerPP(ydl, overrides=overrides), when='post_process')
            ydl.download([url])

        print(Colors.GREEN + Colors.BOLD + f"\n[SUCCESS] File stored in {output_dir}" + Colors.RESET)
    except Exception as e:
        print(Colors.RED + f"\n[Engine Failure] {e}" + Colors.RESET)
        logging.debug("Download failure", exc_info=True)


if __name__ == "__main__":
    setup_logging(debug='--debug' in sys.argv)
    try:
        interactive_download()
    except KeyboardInterrupt:
        print(Colors.RED + "\n[!] Operation cancelled by user." + Colors.RESET)
        sys.exit(0)
