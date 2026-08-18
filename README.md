# split_lecture.py

Turn a long YouTube lecture into 20-minute audio chunks that Gemini can transcribe
honestly. Feeding a 3-hour video to Gemini in one go tends to produce truncated
output, skipped stretches, and plausible-sounding filler; one chunk at a time
does not.

```bash
python split_lecture.py "https://www.youtube.com/watch?v=XXXXXXXXXXX"
```

That single command installs anything missing (yt-dlp, ffmpeg), downloads the
lecture, cuts the audio, and prints the list of files to upload.

## What you get

A folder named after the video title (sanitized so it is safe on Android, Windows
and SD cards), containing:

```
CA Final Direct Tax - Full Revision/
    part01_00-00-00_to_00-20-00.mp3
    part02_00-20-00_to_00-40-00.mp3
    ...
    part10_03-00-00_to_03-05-37.mp3     <- last chunk runs to the real end
    chunks_manifest.txt
```

Defaults are mono MP3 at 64 kbps — clean for a lecture voice and about 9 MB per
20 minutes, which matters when you are uploading from a phone. Use
`--bitrate 128k` if you want more headroom.

## Requirements

Python 3.8 or newer. Nothing else: the script installs `yt-dlp` from PyPI and
finds ffmpeg in this order —

1. an `ffmpeg` already on your PATH,
2. `pkg install ffmpeg` on Termux/Android,
3. `pip install imageio-ffmpeg`, a static build that needs no admin rights,
4. apt / dnf / pacman / brew / winget / choco if one is present.

If every route fails it prints the exact command to run for your platform.
`ffprobe` is not required — duration is read from ffmpeg itself.

## Options

| Flag | Meaning |
| --- | --- |
| `-m, --minutes 20` | chunk length in minutes |
| `-f, --format mp3` | `mp3` or `m4a` |
| `-b, --bitrate 64k` | audio bitrate, e.g. `96k`, `128k` |
| `--stereo` | keep stereo (default mono) |
| `--copy` | no re-encode; `--format m4a` with an AAC source only, near-instant |
| `-o, --output-dir .` | where the chunk folder is created |
| `--video` | also download the video, capped at 720p (default is audio-only) |
| `--keep-source` | keep the downloaded file instead of deleting it |
| `--overwrite` | re-cut chunks that already exist (default: skip them) |
| `--cookies-from-browser chrome` | for private / age-restricted / members-only videos |
| `--cookies cookies.txt` | same, from an exported cookie file |
| `--no-install` | never install anything; fail if a dependency is missing |

Notes:

- **Audio-only by default.** The audio track in a 720p download is the same one
  the audio-only stream carries, so skipping the video bytes just makes the
  download faster. `--video` gets you a ≤720p video file as well.
- **Re-running is cheap.** Existing chunks are skipped, so you can stop a run and
  start it again, or re-cut at a different length with `--overwrite`.
- **Local files work too.** Pass a path instead of a URL to chunk something you
  already have: `python split_lecture.py lecture.m4a -m 20`.

## Errors it explains

Private, age-restricted, members-only, region-locked, removed, live/premiere,
bot checks, blocking proxies, and offline DNS all produce a one-line explanation
and the fix (usually `--cookies-from-browser chrome`) rather than a stack trace.

## Suggested Gemini prompt

Use the *same* prompt for every chunk, and upload them in order:

> This is part N of a recorded CA Final tax lecture in Hinglish (mixed Hindi and
> English). Transcribe the audio completely and verbatim, start to finish. Keep
> Hindi in Devanagari and English in Latin script, exactly as spoken. Keep all
> section numbers, figures, dates, and case names precise. Do not summarize, do
> not skip, and do not invent anything: if a passage is inaudible, write
> [inaudible] instead of guessing. Add a timestamp roughly every 2 minutes.

Add `part N` and the chunk's time range so the pieces stitch together cleanly.
After each response, check that the transcript actually reaches the end of the
chunk — that is the point of splitting it up.
