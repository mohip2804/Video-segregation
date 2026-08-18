#!/usr/bin/env python3
"""
split_lecture.py — prepare a long YouTube lecture for accurate AI transcription.

Downloads a YouTube video with yt-dlp, then cuts the audio into fixed-length
chunks (20 minutes by default) so each piece can be uploaded to Gemini on its
own. Small chunks stop the model from truncating, skipping, or inventing
filler for the parts it never really listened to.

Usage:
    python split_lecture.py "https://www.youtube.com/watch?v=..."
    python split_lecture.py "URL" --minutes 15 --format mp3 --mono
    python split_lecture.py --input-file lecture.m4a --title "Tax lecture 3"

Missing dependencies (yt-dlp, ffmpeg) are installed automatically when possible.
"""

from __future__ import annotations

import argparse
import glob
import json
import math
import os
import platform
import re
import shutil
import subprocess
import sys
import unicodedata

CHUNK_MINUTES_DEFAULT = 20
REMINDER = ("Upload each chunk to Gemini separately, in order, "
            "using the same transcription prompt each time.")

IS_WINDOWS = os.name == "nt"


# --------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------

def log(msg: str = "") -> None:
    print(msg, flush=True)


def step(msg: str) -> None:
    log("\n==> " + msg)


def die(msg: str, tip: str = "", code: int = 1) -> "NoReturn":  # type: ignore[valid-type]
    log("\nERROR: " + msg)
    if tip:
        log("HINT:  " + tip)
    sys.exit(code)


def run(cmd: list, **kw) -> subprocess.CompletedProcess:
    """Run a command, capturing output as text."""
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


def hms(seconds: float, sep: str = ":") -> str:
    """Format seconds as HH<sep>MM<sep>SS (used for both display and filenames)."""
    total = int(round(seconds))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}{sep}{m:02d}{sep}{s:02d}"


def human_size(num_bytes: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if num_bytes < 1024 or unit == "GB":
            return f"{num_bytes:.1f} {unit}"
        num_bytes /= 1024
    return f"{num_bytes:.1f} GB"


def sanitize(name: str, max_len: int = 100) -> str:
    """Turn a video title into a folder name that is safe on every OS."""
    name = unicodedata.normalize("NFKC", name)
    name = re.sub(r"[<>:\"/\\|?*\x00-\x1f]", " ", name)   # illegal on Windows
    name = re.sub(r"\s+", " ", name).strip()
    name = name.strip(". ")                               # no trailing dot/space
    if len(name) > max_len:
        name = name[:max_len].rstrip(". ")
    reserved = {"CON", "PRN", "AUX", "NUL"} | {f"COM{i}" for i in range(1, 10)} \
        | {f"LPT{i}" for i in range(1, 10)}
    if not name or name.upper() in reserved:
        name = "lecture"
    return name


# --------------------------------------------------------------------------
# dependency bootstrap
# --------------------------------------------------------------------------

def pip_install(package: str) -> bool:
    """Install a package into the running interpreter, coping with managed envs."""
    base = [sys.executable, "-m", "pip", "install", "--upgrade", "--quiet"]
    attempts = [
        base + [package],
        base + ["--user", package],
        base + ["--break-system-packages", package],
        base + ["--user", "--break-system-packages", package],
    ]
    for cmd in attempts:
        log("    $ " + " ".join(cmd[1:]))
        proc = run(cmd)
        if proc.returncode == 0:
            return True
    log("    (pip install failed: " + (proc.stderr or proc.stdout or "").strip()[-300:] + ")")
    return False


def ensure_yt_dlp():
    """Return ('module', yt_dlp) or ('cli', path). Installs yt-dlp if needed."""
    try:
        import yt_dlp  # noqa: F401
        log(f"    yt-dlp {yt_dlp.version.__version__} (python module) — already installed")
        return "module", yt_dlp
    except ImportError:
        pass

    log("    yt-dlp not found, installing with pip ...")
    if pip_install("yt-dlp"):
        import importlib
        importlib.invalidate_caches()
        try:
            import yt_dlp  # noqa: F811
            log(f"    yt-dlp {yt_dlp.version.__version__} installed")
            return "module", yt_dlp
        except ImportError:
            pass

    # pipx / apt / pkg installs are not importable but work fine on the CLI.
    exe = shutil.which("yt-dlp")
    if exe:
        log(f"    using yt-dlp executable at {exe}")
        return "cli", exe

    die("could not install yt-dlp.",
        "Install it manually, then re-run:  pip install -U yt-dlp   "
        "(on Termux: pkg install python && pip install -U yt-dlp)")


FFMPEG_PACKAGE_MANAGERS = [
    (["pkg", "install", "-y", "ffmpeg"], "Termux pkg"),
    (["apt-get", "install", "-y", "ffmpeg"], "apt"),
    (["brew", "install", "ffmpeg"], "Homebrew"),
    (["dnf", "install", "-y", "ffmpeg"], "dnf"),
    (["pacman", "-S", "--noconfirm", "ffmpeg"], "pacman"),
    (["apk", "add", "ffmpeg"], "apk"),
    (["winget", "install", "-e", "--id", "Gyan.FFmpeg",
      "--accept-package-agreements", "--accept-source-agreements"], "winget"),
    (["choco", "install", "-y", "ffmpeg"], "Chocolatey"),
]


def ensure_ffmpeg() -> str:
    """Return a usable ffmpeg path, installing it if necessary."""
    exe = shutil.which("ffmpeg")
    if exe:
        log(f"    ffmpeg found at {exe}")
        return exe

    log("    ffmpeg not found, trying to install it ...")
    for cmd, label in FFMPEG_PACKAGE_MANAGERS:
        if not shutil.which(cmd[0]):
            continue
        # apt needs a fresh index more often than not
        if cmd[0] == "apt-get":
            run(["apt-get", "update"])
        log(f"    trying {label} ...")
        proc = run(cmd)
        exe = shutil.which("ffmpeg")
        if proc.returncode == 0 and exe:
            log(f"    ffmpeg installed via {label}: {exe}")
            return exe

    # Last resort that needs no root and no package manager: a static build
    # shipped as a pip wheel. This is what usually saves a phone/limited setup.
    log("    falling back to the pip-installable static build (imageio-ffmpeg) ...")
    try:
        import imageio_ffmpeg  # noqa: F401
    except ImportError:
        if not pip_install("imageio-ffmpeg"):
            imageio_ffmpeg = None  # type: ignore[assignment]
        else:
            import importlib
            importlib.invalidate_caches()
    try:
        import imageio_ffmpeg
        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and os.path.exists(exe):
            os.environ["PATH"] = os.path.dirname(exe) + os.pathsep + os.environ.get("PATH", "")
            log(f"    ffmpeg ready: {exe}")
            return exe
    except Exception:
        pass

    die("could not find or install ffmpeg.",
        "Install it manually and re-run. Termux: pkg install ffmpeg | "
        "Ubuntu/Debian: sudo apt install ffmpeg | macOS: brew install ffmpeg | "
        "Windows: winget install Gyan.FFmpeg")


def find_ffprobe(ffmpeg_path: str) -> str | None:
    """ffprobe sits next to ffmpeg when it exists at all (the pip build has none)."""
    exe = shutil.which("ffprobe")
    if exe:
        return exe
    guess = os.path.join(os.path.dirname(ffmpeg_path),
                         "ffprobe.exe" if IS_WINDOWS else "ffprobe")
    return guess if os.path.exists(guess) else None


# --------------------------------------------------------------------------
# YouTube: metadata + download
# --------------------------------------------------------------------------

def format_selector(want_video: bool) -> str:
    if want_video:
        # 720p cap: plenty for a lecture, a fraction of the bytes of 1080p+.
        return ("bv*[height<=720]+ba/b[height<=720]/"
                "bv*[height<=?720]+ba/b")
    # Audio is all the chunks need, so grab the smallest complete audio stream.
    return "bestaudio[ext=m4a]/bestaudio/best"


def friendly_download_error(raw: str) -> tuple[str, str]:
    """Map yt-dlp's message onto a plain explanation + what to do about it."""
    low = raw.lower()
    cases = [
        (("private video", "sign in if you've been granted access"),
         "This video is private.",
         "Only the owner can download it. Ask for an unlisted/public link, or pass "
         "cookies from an account that has access: --cookies-from-browser chrome"),
        (("members-only", "join this channel", "available to this channel's members"),
         "This video is members-only.",
         "Sign in with a member account and pass its cookies: "
         "--cookies-from-browser chrome  (or --cookies cookies.txt)"),
        (("not available in your country", "geo", "blocked it in your country"),
         "This video is region-locked.",
         "Try again on a connection in an allowed region (a VPN on the phone is "
         "enough), or pass cookies from an account that can play it: "
         "--cookies-from-browser chrome"),
        (("confirm your age", "age-restricted", "inappropriate for some users"),
         "This video is age-restricted.",
         "Pass cookies from a signed-in adult account: --cookies-from-browser chrome"),
        (("sign in to confirm you're not a bot", "sign in to confirm you’re not a bot",
          "cookies are no longer valid", "use --cookies"),
         "YouTube asked for a sign-in / bot check.",
         "Pass browser cookies: --cookies-from-browser chrome "
         "(or export cookies.txt and use --cookies cookies.txt)"),
        (("video unavailable", "has been removed", "account associated with this video "
          "has been terminated", "this video is no longer available"),
         "The video is unavailable (removed, deleted, or taken down).",
         "Double-check the URL opens in a normal browser."),
        (("is not a valid url", "unsupported url"),
         "That does not look like a URL yt-dlp can handle.",
         "Paste the full link, e.g. https://www.youtube.com/watch?v=XXXXXXXXXXX"),
        (("live event will begin", "is live", "premieres in"),
         "This is a live stream or an unreleased premiere.",
         "Wait until the stream has finished and the recording is published."),
        (("temporary failure in name resolution", "urlopen error", "timed out",
          "connection reset", "network is unreachable", "failed to resolve",
          "unable to connect to proxy", "tunnel connection failed"),
         "Network problem while talking to YouTube.",
         "Check your connection and re-run — the download resumes where it stopped."),
        (("no space left on device",),
         "The disk filled up.",
         "Free some space, or use --outdir to write to a bigger volume."),
    ]
    for needles, explanation, tip in cases:
        if any(n in low for n in needles):
            return explanation, tip
    return ("yt-dlp could not fetch this video.", raw.strip()[-500:])


class _QuietLogger:
    """Swallows yt-dlp's own console output; we print our own messages instead."""

    def debug(self, msg): pass

    def info(self, msg): pass

    def warning(self, msg): pass

    def error(self, msg): pass


class Downloader:
    """Thin wrapper so the module API and the CLI binary look the same here."""

    def __init__(self, backend: str, handle, args):
        self.backend = backend
        self.handle = handle          # the yt_dlp module, or path to the binary
        self.args = args

    # -- shared option pieces -------------------------------------------------
    def _cli_auth_flags(self) -> list:
        flags = []
        if self.args.cookies_from_browser:
            flags += ["--cookies-from-browser", self.args.cookies_from_browser]
        if self.args.cookies:
            flags += ["--cookies", self.args.cookies]
        return flags

    def _module_opts(self, extra: dict) -> dict:
        opts = {
            "noplaylist": True,
            "quiet": True,
            "no_warnings": True,
            "retries": 10,
            "fragment_retries": 10,
            "continuedl": True,
            "ffmpeg_location": self.args._ffmpeg,
            "logger": _QuietLogger(),
        }
        if self.args.cookies_from_browser:
            opts["cookiesfrombrowser"] = (self.args.cookies_from_browser,)
        if self.args.cookies:
            opts["cookiefile"] = self.args.cookies
        opts.update(extra)
        return opts

    # -- operations -----------------------------------------------------------
    def info(self, url: str) -> dict:
        if self.backend == "module":
            yt_dlp = self.handle
            try:
                with yt_dlp.YoutubeDL(self._module_opts({"skip_download": True})) as ydl:
                    data = ydl.extract_info(url, download=False)
            except Exception as exc:                    # DownloadError and friends
                die(*friendly_download_error(str(exc)), code=2)
        else:
            cmd = [self.handle, "--no-playlist", "--dump-single-json",
                   *self._cli_auth_flags(), url]
            proc = run(cmd)
            if proc.returncode != 0:
                die(*friendly_download_error(proc.stderr or proc.stdout), code=2)
            data = json.loads(proc.stdout)

        if data.get("_type") == "playlist":             # a link with &list=... etc.
            entries = [e for e in (data.get("entries") or []) if e]
            if not entries:
                die("that link is a playlist with no playable videos.",
                    "Open one video and copy its own URL.", code=2)
            log("    (link points at a playlist — using its first video)")
            data = entries[0]
        if data.get("is_live"):
            die("this video is currently live.",
                "Wait for the stream to end, then run the script on the recording.",
                code=2)
        return data

    def download(self, url: str, out_template: str) -> None:
        want_video = self.args.video
        fmt = format_selector(want_video)
        if self.backend == "module":
            yt_dlp = self.handle
            extra = {
                "format": fmt,
                "outtmpl": out_template,
                "progress_hooks": [_progress_hook],
                "merge_output_format": "mp4" if want_video else None,
            }
            extra = {k: v for k, v in extra.items() if v is not None}
            try:
                with yt_dlp.YoutubeDL(self._module_opts(extra)) as ydl:
                    ydl.download([url])
            except Exception as exc:
                die(*friendly_download_error(str(exc)), code=2)
        else:
            cmd = [self.handle, "--no-playlist", "-f", fmt, "-o", out_template,
                   "--retries", "10", "--fragment-retries", "10",
                   *self._cli_auth_flags()]
            if want_video:
                cmd += ["--merge-output-format", "mp4"]
            cmd.append(url)
            # stdout streams yt-dlp's progress bar; stderr is kept for diagnostics.
            proc = subprocess.run(cmd, text=True, stderr=subprocess.PIPE)
            if proc.returncode != 0:
                die(*friendly_download_error(proc.stderr or proc.stdout), code=2)


_last_pct = [-1.0]


def _progress_hook(d: dict) -> None:
    if d.get("status") == "downloading":
        total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
        done = d.get("downloaded_bytes") or 0
        if total:
            pct = done * 100.0 / total
            if pct - _last_pct[0] >= 2 or pct >= 100:    # keep the log short
                _last_pct[0] = pct
                sys.stdout.write(f"\r    downloading … {pct:5.1f}%  "
                                 f"({human_size(done)} / {human_size(total)})")
                sys.stdout.flush()
    elif d.get("status") == "finished":
        sys.stdout.write("\r    download complete.                              \n")
        sys.stdout.flush()


# --------------------------------------------------------------------------
# media inspection + chunking
# --------------------------------------------------------------------------

def probe_duration(path: str, ffmpeg: str, ffprobe: str | None) -> float:
    """Duration of a media file, in seconds (0.0 if it cannot be determined)."""
    if ffprobe:
        proc = run([ffprobe, "-v", "error", "-show_entries", "format=duration",
                    "-of", "default=nw=1:nk=1", path])
        try:
            return float(proc.stdout.strip())
        except ValueError:
            pass
    # No ffprobe (the pip build ships ffmpeg only) — read ffmpeg's own banner.
    proc = run([ffmpeg, "-hide_banner", "-i", path])
    m = re.search(r"Duration:\s*(\d+):(\d\d):(\d\d(?:\.\d+)?)", proc.stderr or "")
    if m:
        return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    return 0.0


def probe_audio_codec(path: str, ffmpeg: str, ffprobe: str | None) -> str:
    if ffprobe:
        proc = run([ffprobe, "-v", "error", "-select_streams", "a:0",
                    "-show_entries", "stream=codec_name",
                    "-of", "default=nw=1:nk=1", path])
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip()
    proc = run([ffmpeg, "-hide_banner", "-i", path])
    m = re.search(r"Stream #\d+:\d+.*?: Audio: (\w+)", proc.stderr or "")
    return m.group(1) if m else ""


def plan_chunks(duration: float, chunk_seconds: int) -> list:
    """[(index, start, end)] — the last chunk always runs to the end of the video."""
    count = max(1, math.ceil(duration / chunk_seconds))
    plan = []
    for i in range(count):
        start = i * chunk_seconds
        end = min(duration, start + chunk_seconds)
        plan.append((i + 1, float(start), float(end)))
    return plan


def cut_chunk(ffmpeg: str, src: str, dst: str, start: float, end: float,
              codec_args: list) -> None:
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
           "-ss", f"{start:.3f}"]
    if end is not None:
        cmd += ["-t", f"{end - start:.3f}"]
    cmd += ["-i", src, "-vn", "-map", "0:a:0", "-map_metadata", "-1",
            *codec_args, "-avoid_negative_ts", "make_zero", dst]
    proc = run(cmd)
    if proc.returncode != 0 or not os.path.exists(dst) or os.path.getsize(dst) == 0:
        raise RuntimeError((proc.stderr or proc.stdout or "ffmpeg failed").strip()[-500:])


def codec_arguments(fmt: str, source_codec: str, bitrate: str, mono: bool) -> tuple:
    """Pick encoder flags; copy the stream untouched when the container allows it."""
    channel_args = ["-ac", "1"] if mono else []
    if fmt == "m4a" and source_codec in ("aac", "mp4a") and not mono:
        return ["-c:a", "copy"], "stream copy (no re-encode, original quality)"
    if fmt == "m4a":
        return ["-c:a", "aac", "-b:a", bitrate, *channel_args], f"AAC {bitrate}"
    return ["-c:a", "libmp3lame", "-b:a", bitrate, *channel_args], f"MP3 {bitrate}"


# --------------------------------------------------------------------------
# extras written next to the chunks
# --------------------------------------------------------------------------

PROMPT_TEMPLATE = """\
Transcription prompt — use this SAME prompt for every chunk, in order.

You are transcribing part {n} of {total} of a recorded lecture
({start} to {end} of the full recording).

Instructions:
- Transcribe the audio completely and verbatim, from the first second to the last.
- The speaker mixes Hindi and English (Hinglish). Keep the speaker's own wording:
  write Hindi words in Roman script as spoken, and keep English terms in English.
  Do not translate, do not "clean up" into pure English or pure Hindi.
- Keep all technical/legal terms, section numbers, figures, dates and case names
  exactly as spoken.
- Add a timestamp roughly every 2 minutes, relative to the start of THIS chunk.
- If a passage is inaudible or unclear, write [inaudible] — never guess and never
  invent content to fill a gap.
- Do not summarise, do not skip repetition, do not add commentary of your own.
- If you cannot process the whole file, say so explicitly instead of stopping silently.
"""


def write_extras(folder: str, title: str, url: str, duration: float,
                 chunk_seconds: int, results: list) -> None:
    manifest = os.path.join(folder, "_chunks_manifest.txt")
    with open(manifest, "w", encoding="utf-8") as fh:
        fh.write(f"Title:    {title}\n")
        if url:
            fh.write(f"Source:   {url}\n")
        fh.write(f"Duration: {hms(duration)}\n")
        fh.write(f"Chunks:   {len(results)} x {chunk_seconds // 60} min\n\n")
        for idx, start, end, path in results:
            fh.write(f"{idx:02d}  {hms(start)} -> {hms(end)}  {os.path.basename(path)}\n")
        fh.write("\n" + REMINDER + "\n")

    prompt = os.path.join(folder, "_gemini_prompt.txt")
    with open(prompt, "w", encoding="utf-8") as fh:
        fh.write(PROMPT_TEMPLATE.format(n="N", total=len(results),
                                        start="<chunk start>", end="<chunk end>"))
        fh.write("\nPer-chunk header to paste (copy the line for the chunk you upload):\n\n")
        for idx, start, end, path in results:
            fh.write(f"  part {idx:02d} of {len(results)} — {hms(start)} to {hms(end)} "
                     f"— {os.path.basename(path)}\n")


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------

def parse_args(argv=None):
    p = argparse.ArgumentParser(
        prog="split_lecture.py",
        description="Download a YouTube lecture and split its audio into "
                    "fixed-length chunks for Gemini transcription.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog='Example:  python split_lecture.py "https://youtu.be/XXXXXXXXXXX"')
    p.add_argument("url", nargs="?", help="YouTube URL (you are prompted if omitted)")
    p.add_argument("-m", "--minutes", type=float, default=CHUNK_MINUTES_DEFAULT,
                   help=f"chunk length in minutes (default {CHUNK_MINUTES_DEFAULT})")
    p.add_argument("-f", "--format", choices=("m4a", "mp3"), default="m4a",
                   help="output audio format (default m4a; use mp3 for max compatibility)")
    p.add_argument("-b", "--bitrate", default="128k",
                   help="audio bitrate when re-encoding (default 128k)")
    p.add_argument("--mono", action="store_true",
                   help="downmix to mono — smaller uploads, fine for speech")
    p.add_argument("-o", "--outdir", default=".",
                   help="where the video's folder is created (default: current dir)")
    p.add_argument("--video", action="store_true",
                   help="also download the video track (capped at 720p) instead of "
                        "audio only; chunks are still audio")
    p.add_argument("--input-file",
                   help="skip downloading and chunk this local audio/video file")
    p.add_argument("--title",
                   help="override the folder name (default: sanitized video title)")
    p.add_argument("--cookies-from-browser",
                   help="browser to read cookies from, e.g. chrome / firefox — "
                        "needed for private, members-only or age-restricted videos")
    p.add_argument("--cookies", help="path to a cookies.txt file")
    p.add_argument("--overwrite", action="store_true",
                   help="re-cut chunks that already exist")
    p.add_argument("--delete-source", action="store_true",
                   help="delete the downloaded source file once chunking succeeds")
    return p.parse_args(argv)


def locate_source(folder: str) -> str | None:
    """Find the downloaded _source.* file, ignoring yt-dlp's partial files."""
    candidates = [f for f in glob.glob(os.path.join(folder, "_source.*"))
                  if not f.endswith((".part", ".ytdl", ".temp"))
                  and os.path.getsize(f) > 0]
    return max(candidates, key=os.path.getsize) if candidates else None


def main(argv=None) -> int:
    args = parse_args(argv)

    if not args.url and not args.input_file:
        try:
            args.url = input("Paste the YouTube URL: ").strip()
        except (EOFError, KeyboardInterrupt):
            log("")
            return 1
        if not args.url:
            die("no URL given.", 'Run:  python split_lecture.py "YOUTUBE_URL"')

    chunk_seconds = int(round(args.minutes * 60))
    if chunk_seconds < 30:
        die("--minutes must be at least 0.5.")

    log("=" * 64)
    log(" YouTube lecture -> Gemini-sized audio chunks")
    log("=" * 64)
    log(f" python {platform.python_version()} on {platform.system()} "
        f"{platform.machine()}")

    # 1. dependencies -------------------------------------------------------
    step("Checking dependencies")
    ffmpeg = ensure_ffmpeg()
    ffprobe = find_ffprobe(ffmpeg)
    args._ffmpeg = ffmpeg
    backend = handle = None
    if not args.input_file:
        backend, handle = ensure_yt_dlp()

    # 2. metadata -----------------------------------------------------------
    url = args.url or ""
    duration = 0.0
    if args.input_file:
        src_input = os.path.abspath(os.path.expanduser(args.input_file))
        if not os.path.exists(src_input):
            die(f"input file not found: {src_input}")
        title = args.title or os.path.splitext(os.path.basename(src_input))[0]
        uploader = ""
    else:
        step("Fetching video info")
        dl = Downloader(backend, handle, args)
        info = dl.info(url)
        title = args.title or info.get("title") or "lecture"
        uploader = info.get("uploader") or info.get("channel") or ""
        duration = float(info.get("duration") or 0)
        log(f"    Title    : {title}")
        if uploader:
            log(f"    Channel  : {uploader}")
        log(f"    Duration : {hms(duration) if duration else 'unknown (will probe the file)'}")

    folder_name = sanitize(title)
    folder = os.path.abspath(os.path.join(os.path.expanduser(args.outdir), folder_name))
    os.makedirs(folder, exist_ok=True)
    log(f"    Folder   : {folder}")

    # 3. download -----------------------------------------------------------
    if args.input_file:
        source = src_input
    else:
        step("Downloading audio" + (" + video (<=720p)" if args.video else
                                    " (audio only — smallest download)"))
        existing = locate_source(folder)
        if existing and not args.overwrite:
            log(f"    reusing already-downloaded file: {os.path.basename(existing)} "
                f"({human_size(os.path.getsize(existing))})")
            source = existing
        else:
            dl = Downloader(backend, handle, args)
            dl.download(url, os.path.join(folder, "_source.%(ext)s"))
            source = locate_source(folder)
            if not source:
                die("the download finished but no media file was found.",
                    f"Check the folder: {folder}")
            log(f"    saved {os.path.basename(source)} "
                f"({human_size(os.path.getsize(source))})")

    # 4. duration + plan ----------------------------------------------------
    step("Measuring the audio")
    file_duration = probe_duration(source, ffmpeg, ffprobe)
    if file_duration > 0:
        duration = file_duration          # the file itself is the source of truth
    if duration <= 0:
        die("could not determine the duration of the media file.",
            "The download may be incomplete — delete the _source.* file and re-run.")
    codec = probe_audio_codec(source, ffmpeg, ffprobe)
    codec_args, codec_label = codec_arguments(args.format, codec, args.bitrate, args.mono)
    plan = plan_chunks(duration, chunk_seconds)
    log(f"    Duration : {hms(duration)}  ({duration:.0f} s)")
    log(f"    Source   : {codec or 'unknown'} audio")
    log(f"    Chunks   : {len(plan)} x {chunk_seconds // 60} min "
        f"(last one ends at {hms(duration)})")
    log(f"    Encoding : {codec_label}")

    # 5. cut ----------------------------------------------------------------
    step(f"Cutting {len(plan)} chunks")
    results = []
    for idx, start, end in plan:
        name = f"part{idx:02d}_{hms(start, '-')}_to_{hms(end, '-')}.{args.format}"
        dst = os.path.join(folder, name)
        if os.path.exists(dst) and os.path.getsize(dst) > 0 and not args.overwrite:
            log(f"    [{idx:2d}/{len(plan)}] {name}  (already there, skipped)")
            results.append((idx, start, end, dst))
            continue
        try:
            cut_chunk(ffmpeg, source, dst, start, end, codec_args)
        except RuntimeError as exc:
            if "-c:a" in codec_args and "copy" in codec_args:
                # Stream copy can fail on odd sources; re-encode that chunk instead.
                log(f"    [{idx:2d}/{len(plan)}] stream copy failed, re-encoding …")
                fallback, _ = codec_arguments(args.format, "", args.bitrate, args.mono)
                cut_chunk(ffmpeg, source, dst, start, end, fallback)
            else:
                die(f"ffmpeg failed on chunk {idx}: {exc}")
        log(f"    [{idx:2d}/{len(plan)}] {name}  "
            f"({human_size(os.path.getsize(dst))})")
        results.append((idx, start, end, dst))

    write_extras(folder, title, url, duration, chunk_seconds, results)

    if args.delete_source and not args.input_file and os.path.exists(source):
        os.remove(source)
        log(f"\n    removed the downloaded source file ({os.path.basename(source)})")

    # 6. summary ------------------------------------------------------------
    total_bytes = sum(os.path.getsize(p) for _, _, _, p in results)
    log("")
    log("=" * 64)
    log(" DONE")
    log("=" * 64)
    log(f" Title          : {title}")
    if uploader:
        log(f" Channel        : {uploader}")
    log(f" Total duration : {hms(duration)}  ({duration:.0f} seconds)")
    log(f" Chunk length   : {chunk_seconds // 60} minutes")
    log(f" Number of chunks: {len(results)}")
    log(f" Output folder  : {folder}")
    log(f" Total size     : {human_size(total_bytes)}")
    log("")
    log(" Files (upload in this order):")
    for idx, start, end, path in results:
        log(f"   {idx:2d}. {hms(start)} -> {hms(end)}   {path}  "
            f"({human_size(os.path.getsize(path))})")
    log("")
    log(" Also written:")
    log(f"   {os.path.join(folder, '_chunks_manifest.txt')}   (this list, as a file)")
    log(f"   {os.path.join(folder, '_gemini_prompt.txt')}     (ready-made transcription prompt)")
    log("")
    log("-" * 64)
    log(" REMINDER: " + REMINDER)
    log("-" * 64)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        log("\nInterrupted. Re-run the same command to continue where it stopped.")
        sys.exit(130)
