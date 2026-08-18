#!/usr/bin/env python3
"""
split_lecture.py - prepare a long YouTube lecture for accurate AI transcription.

Downloads a YouTube video with yt-dlp, then cuts the AUDIO into fixed-length
chunks (20 minutes by default) so each piece can be uploaded to Gemini on its
own. Chunking matters: a single 3-hour upload tends to get truncated, skipped
or "filled in" with plausible-sounding hallucinations.

Usage:
    python split_lecture.py "https://www.youtube.com/watch?v=..."
    python split_lecture.py                       # prompts for the URL
    python split_lecture.py lecture.m4a           # chunk a local file instead
    python split_lecture.py URL --minutes 15 --format m4a --bitrate 96k

Missing dependencies (yt-dlp, ffmpeg) are installed automatically when
possible. Nothing but Python 3.8+ is assumed to be present up front.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

CHUNK_MINUTES_DEFAULT = 20
REMINDER = (
    "Upload each chunk to Gemini separately, in order, using the same "
    "transcription prompt each time."
)


# --------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------

def say(msg: str = "") -> None:
    print(msg, flush=True)


def step(msg: str) -> None:
    print("\n==> " + msg, flush=True)


def warn(msg: str) -> None:
    print("[!] " + msg, flush=True)


def die(msg: str, hint: str = "", code: int = 1) -> "NoReturn":  # type: ignore[valid-type]
    print("\n[x] " + msg, file=sys.stderr, flush=True)
    if hint:
        print("    " + hint.replace("\n", "\n    "), file=sys.stderr, flush=True)
    sys.exit(code)


def hhmmss(seconds: float, sep: str = ":") -> str:
    """3725 -> '01:02:05' (or '01-02-05' with sep='-')."""
    total = int(round(seconds))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return sep.join(("%02d" % h, "%02d" % m, "%02d" % s))


def human_size(num_bytes: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if num_bytes < 1024 or unit == "GB":
            return "%.1f %s" % (num_bytes, unit)
        num_bytes /= 1024.0
    return "%.1f GB" % num_bytes


def run(cmd, capture=True, check=False, **kw):
    """Run a command; returns CompletedProcess. Never raises on non-zero unless check."""
    return subprocess.run(
        cmd,
        stdout=subprocess.PIPE if capture else None,
        stderr=subprocess.STDOUT if capture else None,
        text=True,
        check=check,
        **kw
    )


def sanitize_filename(name: str, fallback: str = "lecture", limit: int = 100) -> str:
    """Make a string safe as a folder/file name on Windows, macOS, Linux and Android."""
    name = re.sub(r"[\x00-\x1f\x7f]", "", name or "")
    name = re.sub(r'[<>:"/\\|?*]', " ", name)       # illegal on Windows/FAT (SD cards)
    name = name.replace("​", " ")
    name = re.sub(r"\s+", " ", name).strip()
    name = name.strip(". ")                          # trailing dots/spaces break Windows
    if len(name) > limit:
        name = name[:limit].rstrip(" .-_")
    # reserved device names on Windows
    if re.fullmatch(r"(?i)(con|prn|aux|nul|com[1-9]|lpt[1-9])", name or ""):
        name += "_"
    return name or fallback


# --------------------------------------------------------------------------
# dependency bootstrap
# --------------------------------------------------------------------------

def pip_install(package: str) -> bool:
    """Install a package, working around externally-managed / non-root environments."""
    base = [sys.executable, "-m", "pip", "install", "--upgrade", "--disable-pip-version-check", package]
    attempts = [
        base,
        base + ["--user"],
        base + ["--break-system-packages"],              # Debian/Ubuntu/Termux PEP 668
        base + ["--user", "--break-system-packages"],
    ]
    last = None
    for cmd in attempts:
        say("    pip: " + " ".join(cmd[3:]))
        proc = run(cmd)
        if proc.returncode == 0:
            return True
        last = proc.stdout or ""
    if last:
        warn("pip could not install %s. Last output:\n%s" % (package, last.strip()[-800:]))
    return False


def is_termux() -> bool:
    return "com.termux" in os.environ.get("PREFIX", "") or bool(shutil.which("termux-setup-storage"))


def ensure_ytdlp(auto_install: bool = True) -> list:
    """Return the command prefix used to invoke yt-dlp, installing it if needed."""
    module_cmd = [sys.executable, "-m", "yt_dlp"]
    if run(module_cmd + ["--version"]).returncode == 0:
        return module_cmd
    exe = shutil.which("yt-dlp")
    if exe and run([exe, "--version"]).returncode == 0:
        return [exe]
    if not auto_install:
        die("yt-dlp is not installed.", "Install it with: %s -m pip install yt-dlp" % sys.executable)

    step("Installing yt-dlp (not found)")
    if pip_install("yt-dlp") and run(module_cmd + ["--version"]).returncode == 0:
        return module_cmd
    exe = shutil.which("yt-dlp")
    if exe:
        return [exe]
    die(
        "Could not install yt-dlp automatically.",
        "Try one of:\n"
        "  %s -m pip install --user yt-dlp\n"
        "  pkg install python && pip install yt-dlp        (Termux)\n"
        "  sudo apt install yt-dlp                          (Debian/Ubuntu)" % sys.executable,
    )


def ensure_ffmpeg(auto_install: bool = True) -> str:
    """Return a path to a usable ffmpeg binary, installing one if needed."""
    exe = shutil.which("ffmpeg")
    if exe:
        return exe

    # already-installed pip fallback (ships a static ffmpeg, no root needed)
    try:
        import imageio_ffmpeg  # type: ignore
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        pass

    if not auto_install:
        die("ffmpeg is not installed.", "Install ffmpeg and re-run, or drop --no-install.")

    step("Installing ffmpeg (not found)")

    # Termux: the pip wheels are glibc-only, so use the system package manager.
    if is_termux() and shutil.which("pkg"):
        say("    pkg install -y ffmpeg")
        run(["pkg", "install", "-y", "ffmpeg"], capture=False)
        exe = shutil.which("ffmpeg")
        if exe:
            return exe

    # Everywhere else: a static build from PyPI, no admin rights required.
    if pip_install("imageio-ffmpeg"):
        try:
            import imageio_ffmpeg  # type: ignore
            return imageio_ffmpeg.get_ffmpeg_exe()
        except Exception as exc:
            warn("imageio-ffmpeg installed but unusable: %s" % exc)

    # Last resort: package managers that are actually present.
    for probe, cmd in (
        ("apt-get", ["sudo", "apt-get", "install", "-y", "ffmpeg"]),
        ("dnf", ["sudo", "dnf", "install", "-y", "ffmpeg"]),
        ("pacman", ["sudo", "pacman", "-S", "--noconfirm", "ffmpeg"]),
        ("brew", ["brew", "install", "ffmpeg"]),
        ("winget", ["winget", "install", "-e", "--id", "Gyan.FFmpeg"]),
        ("choco", ["choco", "install", "-y", "ffmpeg"]),
    ):
        if shutil.which(probe) and (probe in ("brew", "winget", "choco") or shutil.which("sudo")):
            say("    " + " ".join(cmd))
            run(cmd, capture=False)
            exe = shutil.which("ffmpeg")
            if exe:
                return exe

    die(
        "Could not install ffmpeg automatically.",
        "Install it manually, then re-run:\n"
        "  pkg install ffmpeg          (Termux / Android)\n"
        "  sudo apt install ffmpeg     (Debian / Ubuntu)\n"
        "  brew install ffmpeg         (macOS)\n"
        "  winget install Gyan.FFmpeg  (Windows)\n"
        "  %s -m pip install imageio-ffmpeg   (any OS, no admin rights)" % sys.executable,
    )


# --------------------------------------------------------------------------
# youtube
# --------------------------------------------------------------------------

FRIENDLY_ERRORS = [
    ("private video", "This video is private. You need an account that can see it - "
                      "re-run with --cookies-from-browser chrome (or --cookies cookies.txt)."),
    ("sign in to confirm your age", "Age-restricted video. Re-run with "
                                    "--cookies-from-browser chrome (or --cookies cookies.txt)."),
    ("confirm you're not a bot", "YouTube is rate-limiting this IP. Re-run with "
                                 "--cookies-from-browser chrome, or try again later."),
    ("sign in to confirm", "YouTube wants a signed-in session. Re-run with "
                           "--cookies-from-browser chrome (or --cookies cookies.txt)."),
    ("members-only", "Members-only video. Use --cookies-from-browser chrome with an "
                     "account that has the membership."),
    ("not available in your country", "Region-locked video. Try a different network/VPN, "
                                      "or use --cookies from a region that can view it."),
    ("blocked it in your country", "Region-locked video. Try a different network/VPN."),
    ("video unavailable", "The video is unavailable (removed, private, or region-locked). "
                          "Double-check the URL opens in your browser."),
    ("copyright", "The video was taken down on a copyright claim."),
    ("live event will begin", "This is a scheduled premiere/livestream that has not started yet."),
    ("is live", "This is a live stream. Wait until it finishes and a replay is available."),
    ("is not a valid url", "That is not a URL (and no local file by that name exists). "
                           "Paste the full https://www.youtube.com/watch?v=... link, in quotes."),
    ("unsupported url", "That does not look like a URL yt-dlp can handle. "
                        "Paste the full https://www.youtube.com/watch?v=... link."),
    ("tunnel connection failed", "A network proxy is blocking YouTube. Run this on a normal "
                                 "internet connection, or unset HTTP_PROXY/HTTPS_PROXY."),
    ("unable to connect to proxy", "A network proxy is blocking the connection. Unset "
                                   "HTTP_PROXY/HTTPS_PROXY, or use a direct connection."),
    ("nodename nor servname", "DNS lookup failed - the device looks offline."),
    ("temporary failure in name resolution", "DNS lookup failed - the device looks offline."),
    ("network", "Network problem reaching YouTube. Check your connection and retry."),
]


def explain_ytdlp_error(output: str) -> str:
    low = (output or "").lower()
    for needle, hint in FRIENDLY_ERRORS:
        if needle in low:
            return hint
    return ("yt-dlp could not handle this video. If the link works in your browser, "
            "try updating yt-dlp:  %s -m pip install -U yt-dlp" % sys.executable)


def ytdlp_common(args) -> list:
    extra = ["--no-playlist", "--no-warnings"]
    if args.cookies:
        extra += ["--cookies", args.cookies]
    if args.cookies_from_browser:
        extra += ["--cookies-from-browser", args.cookies_from_browser]
    return extra


def fetch_info(ytdlp: list, url: str, args) -> dict:
    step("Reading video info")
    proc = run(ytdlp + ytdlp_common(args) + ["-J", "--skip-download", url])
    if proc.returncode != 0:
        out = proc.stdout or ""
        detail = [l for l in out.strip().splitlines() if l.strip() and l.strip() != "null"]
        die("Could not read that video.",
            explain_ytdlp_error(out) + "\n\nyt-dlp said:\n" + "\n".join(detail)[-1200:])
    try:
        blob = next(l for l in reversed((proc.stdout or "").splitlines())
                    if l.startswith("{") and l.rstrip().endswith("}"))
        info = json.loads(blob)
    except Exception:
        die("yt-dlp returned something unreadable instead of video info.",
            "Try updating it: %s -m pip install -U yt-dlp" % sys.executable)
    if info.get("_type") == "playlist":
        entries = [e for e in (info.get("entries") or []) if e]
        if not entries:
            die("That link is an empty playlist.", "Pass a link to a single video.")
        info = entries[0]
        warn("Link points at a playlist - using the first video: %s" % info.get("title"))
    if info.get("is_live"):
        die("That video is currently live.", "Wait for the stream to end, then chunk the replay.")
    return info


def download_source(ytdlp: list, url: str, workdir: Path, args, ffmpeg: str) -> Path:
    """Download the lecture. Audio-only by default; <=720p video with --video."""
    workdir.mkdir(parents=True, exist_ok=True)
    outtmpl = str(workdir / "source.%(ext)s")

    if args.video:
        # Keep the video file too, but never above 720p.
        fmt = ("bestvideo[height<=720]+bestaudio/best[height<=720]/best")
        say("    format: video up to 720p + best audio")
    else:
        # Audio-only is the same audio track a 720p download would carry, minus
        # the video bytes - much faster on a phone/limited connection.
        fmt = ("bestaudio[ext=m4a]/bestaudio/best[height<=720]/best")
        say("    format: audio-only (falls back to <=720p video if no audio-only stream exists)")

    cmd = ytdlp + ytdlp_common(args) + [
        "-f", fmt,
        "-o", outtmpl,
        "--ffmpeg-location", ffmpeg,
        "--continue",
        "--retries", "10",
        "--fragment-retries", "10",
        "--newline",
        url,
    ]
    step("Downloading")
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          text=True, bufsize=1)
    if proc.returncode != 0:
        out = proc.stdout or ""
        say(out[-2000:])
        die("Download failed.", explain_ytdlp_error(out))
    say(proc.stdout[-1500:] if proc.stdout else "")

    files = sorted((p for p in workdir.glob("source.*") if p.is_file() and not p.name.endswith(".part")),
                   key=lambda p: p.stat().st_size, reverse=True)
    if not files:
        die("Download finished but no media file was produced.",
            "Re-run; if it keeps happening, update yt-dlp.")
    return files[0]


# --------------------------------------------------------------------------
# ffmpeg
# --------------------------------------------------------------------------

DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d\d):(\d\d(?:\.\d+)?)")


def probe_duration(ffmpeg: str, path: Path) -> float:
    """Seconds of media in `path`. Uses ffprobe when available, else parses ffmpeg."""
    ffprobe = shutil.which("ffprobe")
    if ffprobe:
        proc = run([ffprobe, "-v", "error", "-show_entries", "format=duration",
                    "-of", "default=nw=1:nk=1", str(path)])
        try:
            value = float((proc.stdout or "").strip().splitlines()[0])
            if value > 0:
                return value
        except Exception:
            pass
    # ffprobe is not bundled with every ffmpeg build (e.g. imageio-ffmpeg), so
    # fall back to reading the banner ffmpeg prints for any input file.
    proc = run([ffmpeg, "-hide_banner", "-i", str(path)])
    match = DURATION_RE.search(proc.stdout or "")
    if match:
        h, m, s = match.groups()
        return int(h) * 3600 + int(m) * 60 + float(s)
    return 0.0


def source_audio_codec(ffmpeg: str, path: Path) -> str:
    proc = run([ffmpeg, "-hide_banner", "-i", str(path)])
    match = re.search(r"Audio:\s*([a-zA-Z0-9_]+)", proc.stdout or "")
    return match.group(1).lower() if match else ""


def plan_chunks(duration: float, chunk_seconds: int):
    count = max(1, int(math.ceil(duration / chunk_seconds)))
    plan = []
    for i in range(count):
        start = i * chunk_seconds
        end = min(duration, start + chunk_seconds)   # last chunk stops at the real end
        plan.append((i + 1, start, end))
    return plan


def encoder_args(args, src_codec: str) -> list:
    if args.copy:
        if args.format == "m4a" and src_codec in ("aac", "alac"):
            return ["-c:a", "copy"]
        warn("--copy needs an m4a output with an AAC source (source codec: %s) - re-encoding instead."
             % (src_codec or "unknown"))
    channels = ["-ac", "2"] if args.stereo else ["-ac", "1"]
    if args.format == "mp3":
        return ["-c:a", "libmp3lame", "-b:a", args.bitrate] + channels
    return ["-c:a", "aac", "-b:a", args.bitrate] + channels


def cut_chunk(ffmpeg: str, src: Path, dest: Path, start: float, end: float,
              enc: list, title: str, index: int, total: int) -> None:
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
           "-ss", "%.3f" % start, "-i", str(src)]
    if index < total:                       # last chunk: no -t, run to end of file
        cmd += ["-t", "%.3f" % (end - start)]
    cmd += ["-vn", "-map_metadata", "-1"]
    cmd += enc
    cmd += ["-metadata", "title=%s [part %02d/%02d %s to %s]"
            % (title, index, total, hhmmss(start), hhmmss(end)), str(dest)]
    proc = run(cmd)
    if proc.returncode != 0 or not dest.exists() or dest.stat().st_size == 0:
        die("ffmpeg failed while cutting part %02d." % index,
            (proc.stdout or "").strip()[-800:] or "No output from ffmpeg.")


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------

def parse_args(argv):
    p = argparse.ArgumentParser(
        prog="split_lecture.py",
        description="Download a YouTube lecture and cut its audio into chunks for Gemini transcription.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="example:\n  python split_lecture.py \"https://www.youtube.com/watch?v=XXXXXXXXXXX\"",
    )
    p.add_argument("url", nargs="?", help="YouTube URL (or a path to a local audio/video file)")
    p.add_argument("-m", "--minutes", type=float, default=CHUNK_MINUTES_DEFAULT,
                   help="chunk length in minutes (default: %d)" % CHUNK_MINUTES_DEFAULT)
    p.add_argument("-f", "--format", choices=("mp3", "m4a"), default="mp3",
                   help="output audio format (default: mp3)")
    p.add_argument("-b", "--bitrate", default="64k",
                   help="audio bitrate, e.g. 64k / 96k / 128k (default: 64k, clean for speech)")
    p.add_argument("--stereo", action="store_true",
                   help="keep stereo (default is mono - smaller files, no loss for a lecture)")
    p.add_argument("--copy", action="store_true",
                   help="no re-encode; only works with --format m4a and an AAC source")
    p.add_argument("-o", "--output-dir", default=".",
                   help="where the folder of chunks is created (default: current directory)")
    p.add_argument("--video", action="store_true",
                   help="also download the video itself, capped at 720p (default: audio-only)")
    p.add_argument("--keep-source", action="store_true",
                   help="keep the downloaded file after chunking (default: delete it)")
    p.add_argument("--overwrite", action="store_true",
                   help="re-cut chunks that already exist (default: skip them)")
    p.add_argument("--cookies", help="path to a cookies.txt (private / age-restricted videos)")
    p.add_argument("--cookies-from-browser", metavar="BROWSER",
                   help="pull cookies from a local browser, e.g. chrome, firefox, edge")
    p.add_argument("--no-install", action="store_true",
                   help="never install anything; fail if yt-dlp or ffmpeg is missing")
    return p.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv if argv is not None else sys.argv[1:])

    if sys.version_info < (3, 8):
        die("Python 3.8+ is required (found %s)." % sys.version.split()[0])

    target = (args.url or "").strip().strip('"').strip("'")
    if not target:
        try:
            target = input("Paste the YouTube URL: ").strip().strip('"').strip("'")
        except (EOFError, KeyboardInterrupt):
            say("")
            return 130
    if not target:
        die("No URL given.", "Usage: python split_lecture.py \"https://www.youtube.com/watch?v=...\"")

    if args.minutes <= 0:
        die("--minutes must be greater than 0.")
    chunk_seconds = int(round(args.minutes * 60))

    local_source = Path(target).expanduser()
    use_local = local_source.is_file()

    started = time.time()
    ffmpeg = ensure_ffmpeg(auto_install=not args.no_install)
    say("    ffmpeg: %s" % ffmpeg)

    out_root = Path(args.output_dir).expanduser().resolve()
    out_root.mkdir(parents=True, exist_ok=True)

    if use_local:
        step("Using local file (no download): %s" % local_source)
        title = local_source.stem
        folder_name = sanitize_filename(title, fallback="lecture")
        out_dir = out_root / folder_name
        out_dir.mkdir(parents=True, exist_ok=True)
        source = local_source
    else:
        ytdlp = ensure_ytdlp(auto_install=not args.no_install)
        say("    yt-dlp: %s" % " ".join(ytdlp))
        info = fetch_info(ytdlp, target, args)
        title = info.get("title") or info.get("id") or "lecture"
        reported = float(info.get("duration") or 0)
        say("    title    : %s" % title)
        say("    channel  : %s" % (info.get("uploader") or info.get("channel") or "unknown"))
        if reported:
            say("    duration : %s" % hhmmss(reported))
        folder_name = sanitize_filename(title, fallback=sanitize_filename(info.get("id") or "lecture"))
        out_dir = out_root / folder_name
        out_dir.mkdir(parents=True, exist_ok=True)
        source = download_source(ytdlp, target, out_dir / "_download", args, ffmpeg)
        say("    downloaded: %s (%s)" % (source.name, human_size(source.stat().st_size)))

    step("Measuring duration")
    duration = probe_duration(ffmpeg, source)
    if duration <= 0:
        die("Could not determine the duration of %s." % source.name,
            "The file may be incomplete - delete it and re-run.")
    say("    total duration: %s (%.0f seconds)" % (hhmmss(duration), duration))

    plan = plan_chunks(duration, chunk_seconds)
    enc = encoder_args(args, source_audio_codec(ffmpeg, source) if args.copy else "")

    step("Cutting %d chunk(s) of up to %g minutes" % (len(plan), args.minutes))
    produced = []
    for index, start, end in plan:
        name = "part%02d_%s_to_%s.%s" % (index, hhmmss(start, "-"), hhmmss(end, "-"), args.format)
        dest = out_dir / name
        if dest.exists() and dest.stat().st_size > 0 and not args.overwrite:
            say("    [%d/%d] %s  (exists, skipped)" % (index, len(plan), name))
            produced.append(dest)
            continue
        say("    [%d/%d] %s  (%s -> %s)" % (index, len(plan), name, hhmmss(start), hhmmss(end)))
        cut_chunk(ffmpeg, source, dest, start, end, enc, title, index, len(plan))
        produced.append(dest)

    # tidy up the intermediate download
    dl_dir = out_dir / "_download"
    if not use_local and dl_dir.exists():
        if args.keep_source:
            say("\n    source kept at: %s" % source)
        else:
            shutil.rmtree(dl_dir, ignore_errors=True)

    total_bytes = sum(p.stat().st_size for p in produced if p.exists())
    audio_label = ("stream-copied, channels as source" if "-c:a" in enc and "copy" in enc
                   else "%s, %s" % ("stereo" if args.stereo else "mono", args.bitrate))

    manifest = out_dir / "chunks_manifest.txt"
    with manifest.open("w", encoding="utf-8") as fh:
        fh.write("%s\n\n" % title)
        fh.write("Total duration : %s\n" % hhmmss(duration))
        fh.write("Chunks         : %d x %g min (%s, %s)\n" % (
            len(plan), args.minutes, args.format, audio_label))
        fh.write("Folder         : %s\n\n" % out_dir)
        for (index, start, end), path in zip(plan, produced):
            fh.write("part %02d  %s - %s  %s\n" % (index, hhmmss(start), hhmmss(end), path.name))
        fh.write("\n%s\n" % REMINDER)

    say("")
    say("=" * 72)
    say("DONE - %s" % title)
    say("=" * 72)
    say("Total duration : %s" % hhmmss(duration))
    say("Chunks         : %d  (up to %g minutes each)" % (len(plan), args.minutes))
    say("Audio          : %s, %s" % (args.format, audio_label))
    say("Total size     : %s" % human_size(total_bytes))
    say("Folder         : %s" % out_dir)
    say("Elapsed        : %s" % hhmmss(time.time() - started))
    say("")
    say("Files (upload in this order):")
    for (index, start, end), path in zip(plan, produced):
        size = human_size(path.stat().st_size) if path.exists() else "missing"
        say("  %2d. %s   [%s - %s, %s]" % (index, path, hhmmss(start), hhmmss(end), size))
    say("")
    say("REMINDER: " + REMINDER)
    say("(A copy of this list is saved in %s)" % manifest.name)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nInterrupted.", file=sys.stderr)
        sys.exit(130)
