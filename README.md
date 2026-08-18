# split_lecture.py

Turns a long YouTube lecture into 20-minute **audio** chunks so Gemini transcribes
it honestly. Uploading a 3-hour file in one go makes the model truncate, skip
sections, and fill the gaps with plausible-sounding invented content; one chunk at
a time removes that failure mode.

```bash
python split_lecture.py "https://www.youtube.com/watch?v=XXXXXXXXXXX"
```

That is the whole workflow. Missing dependencies install themselves.

## What it does

1. Installs `yt-dlp` and `ffmpeg` if they are not already there.
2. Reads the video's title and duration.
3. Downloads **audio only** by default (a fraction of the bytes of a video download
   — it matters on mobile data). Use `--video` if you also want the picture, capped
   at 720p.
4. Works out how many 20-minute chunks are needed; the last one runs to the exact
   end of the video, however short it is.
5. Cuts the chunks with ffmpeg and drops them in a folder named after the video.

Chunks are named by their position in the original recording:

```
CA Final IDT - GST Returns Marathon/
├── part01_00-00-00_to_00-20-00.m4a
├── part02_00-20-00_to_00-40-00.m4a
├── ...
├── part10_03-00-00_to_03-02-15.m4a   <- last chunk, short
├── _chunks_manifest.txt               <- the list, as a file
├── _gemini_prompt.txt                 <- ready-made Hinglish transcription prompt
└── _source.m4a                        <- the download (delete freely)
```

## Options

| Flag | What it does |
|---|---|
| `-m, --minutes 15` | chunk length (default 20) |
| `-f, --format mp3` | `m4a` (default) or `mp3` |
| `--mono` | downmix to mono — roughly half the upload size, fine for speech |
| `-b, --bitrate 96k` | bitrate when re-encoding (default `128k`) |
| `-o, --outdir ~/lectures` | where the video's folder is created |
| `--video` | also download video, capped at 720p (chunks stay audio-only) |
| `--input-file lecture.m4a` | skip the download, chunk a file you already have |
| `--cookies-from-browser chrome` | for private / members-only / age-restricted videos |
| `--cookies cookies.txt` | same, from an exported cookies file |
| `--overwrite` | re-cut chunks that already exist |
| `--delete-source` | delete the downloaded file once chunking succeeds |

## Notes

- **m4a chunks are cut without re-encoding** when the source is already AAC, so
  splitting a 3-hour lecture takes seconds and loses nothing. `--format mp3` and
  `--mono` re-encode, which is slower.
- **Re-running is safe.** A finished download is reused, and chunks that already
  exist are skipped — so a dropped connection costs you nothing. Interrupted
  downloads resume.
- **Cuts overlap by a few milliseconds** rather than leaving gaps, so no word falls
  between two chunks.
- **Failures explain themselves.** Private, members-only, region-locked,
  age-restricted, removed videos, sign-in checks, dead connections and full disks
  each get a plain description and the flag that fixes it.

## Transcribing

Upload each chunk to Gemini separately, in order, using the same transcription
prompt each time. `_gemini_prompt.txt` in the output folder contains a prompt
written for Hinglish lectures — it tells the model to keep the speaker's own
Hindi/English mix, preserve section numbers and figures, mark unclear audio
`[inaudible]` rather than guessing, and never summarise.

## Requirements

Python 3.8+. Everything else (`yt-dlp`, `ffmpeg`) is installed on first run —
via your package manager where possible, otherwise via a pip-installable static
ffmpeg build that needs no root. On Termux, `pkg install python` first.
