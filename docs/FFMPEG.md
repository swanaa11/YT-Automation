# FFMPEG — The Video Engine Reference

All rendering happens in `worker/assemble.py` (module 08). This file documents
every recipe, including the ones that were hard-won against ffmpeg 7.x quirks,
so you can tweak the look without reverse-engineering the code.

---

## 1. Per-clip prep (Ken Burns + 9:16 crop)

```
[0:v]scale=1080:1920:force_original_aspect_ratio=increase,
      crop=1080:1920,
      fps=30,
      zoompan=z='min(zoom+0.0011,1.22)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=1:s=1080x1920:fps=30[v0]
```

- `scale` up + center `crop` to 9:16 (any source aspect works).
- `zoompan` `d=1` = one output frame per input frame (no temporal stretching).
- Zoom alternates **in/out** per clip; clips 1 & 3 add a subtle horizontal /
  vertical drift via `40*sin(on/45)` / `40*cos(on/45)` for a living feel.
- ⚠️ **Never put `setpts=PTS-STARTPTS` before xfade** — in ffmpeg ≥ 7 it makes
  xfade emit zero frames (verified empirically; see OPERATIONS.md).

## 2. The xfade chain (transitions)

```
[v0][v1]xfade=transition=fade:duration=0.4:offset=3.82[x1];
[x1][v2]xfade=transition=slideup:duration=0.4:offset=7.76[x2];
...
```

**The math that matters** (this is the part everyone gets wrong):

- xfade consumes the **first** input up to `offset + duration`, and after the
  transition the **second** input resumes from its own time = `duration`.
- Therefore every clip must be **longer** than its display duration. This
  pipeline **loops every clip** (`-stream_loop -1`) and never pre-trims; the
  output is cut with `-t total`.
- Transition `k` starts at:  `offset_k = sum(d_0 .. d_{k-1}) - XFADE`
- Total output: `total = sum(durations) - XFADE`  (n ≥ 2)

Consequences: the narration/caption for segment *i* starts at
`sum(d_0..d_{i-1})` (its cumulative start), which lands exactly when the
previous segment's transition completes — voice leads the cut by 0.4 s, which
feels snappier.

## 3. Karaoke subtitles (libass)

`subtitles.py` writes `subs.ass` with word-level `\k` timing:

```
Style: Cap,DejaVu Sans,78,&H00FFFFFF,&H00FFE53B,&H00141414,&H96000000,-1,0,0,0,100,100,0,0,1,7,3,2,80,80,220,1
Style: Hook,DejaVu Sans,104, ... ,1,8,3,2,80,80,300,1
...
Dialogue: 0,0:00:00.00,0:00:03.20,Hook,,0,0,0,,{\k80}Wait{\k60}for{\k52}it{\k28}…
```

- White text, **yellow karaoke highlight** (`SecondaryColour`), black outline +
  shadow, DejaVu Sans (installed in the Docker image).
- The hook segment (0) is 30% bigger and raised (`Alignment 8`) for the
  retention window.
- Burn-in: `ass=/data/runs/<id>/subs.ass` (needs `--enable-libass` — present in
  the Docker image; the `-filter_complex` chain ends with `format=yuv420p`).

## 4. Hook text overlay (drawtext)

```
[<vlabel>]drawtext=fontfile=/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf:
   textfile=<run_dir>/assets/hook.txt:fontsize=84:fontcolor=white:
   borderw=10:bordercolor=black:x=(w-text_w)/2:y=h*0.14:
   enable='between(t,0.3,3.40)'[dt]
```

- Big bold line near the top for the first ~3 s only (the hook moment).
- `textfile` avoids shell/escaping issues with apostrophes and quotes.
- Disable with `DRAW_HOOK_TEXT=false`; style via `HOOK_TEXT_COLOR/SIZE`.

## 5. Audio: narration placement + music ducking

```
[7:a]adelay=0|0[na0]; [8:a]adelay=3820|3820[na1]; …          # each narration line at its segment start
[na0][na1]…amix=inputs=7:duration=longest:normalize=0,volume=1.0[narr_a];
[narr_a]asplit=2[narr][narr_sc]                              # fan-out (REQUIRED — see below)
[14:a]atrim=0:22.99,volume=0.16[mraw]                        # music, lowered
[mraw][narr_sc]sidechaincompress=threshold=0.05:ratio=12:attack=20:release=350:makeup=1[mduck]
[narr][mduck]amix=inputs=2:duration=first:normalize=0,
   afade=t=in:st=0:d=0.4,afade=t=out:st=22.49:d=0.5,
   loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000[afinal]
```

- **`asplit` is mandatory**: a label consumed by two filters later in the graph
  is not supported by ffmpeg's forward-only label resolver — without it the
  graph either errors ("matches no streams") or silently binds to the wrong
  stream (both observed; see OPERATIONS.md).
- `sidechaincompress` ducks the music under the voice automatically.
- `loudnorm I=-14` hits YouTube's preferred loudness target.
- No `asetpts=PTS-STARTPTS` anywhere in the audio chain (same ffmpeg ≥ 7 bug
  family as the video side).

## 6. Single-clip / fallback clip generation (module 06)

```bash
# PIL gradient image (540x960) + slow zoom:
ffmpeg -y -loop 1 -i grad.png -vf "zoompan=z='min(zoom+0.0006,1.15)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=96:s=1080x1920:fps=30,format=yuv420p" \
       -t 3.2 -c:v libx264 -preset veryfast -crf 26 clip_0.mp4

# generated ambient music pad (last-resort, no network):
ffmpeg -y -f lavfi -i "sine=frequency=196:duration=70" \
       -af "tremolo=f=0.4:d=0.7,volume=0.5,afade=t=in:st=0:d=2,afade=t=out:st=66:d=4" \
       -c:a libmp3lame -q:a 6 bgm.mp3

# timed silence (TTS failure fallback — keeps subtitle timing intact):
ffmpeg -y -f lavfi -i "anullsrc=r=48000:cl=mono" -t 4.2 -c:a libmp3lame -q:a 9 narr_0.mp3
```

## 7. Final render command shape

```
ffmpeg -y -loglevel error
  -stream_loop -1 -i clip_0.mp4  -stream_loop -1 -i clip_1.mp4 …   # every clip looped
  -i narr_0.mp3 … -stream_loop -1 -i music.mp3                     # audio inputs
  -filter_complex "<video graph>;<audio graph>"
  -map [vfinal] -map [afinal]
  -c:v libx264 -preset veryfast -crf 23 -pix_fmt yuv420p -r 30
  -c:a aac -b:a 192k -ar 48000 -movflags +faststart
  -t <total> video.mp4
```

## 8. Quick manual recipes (debugging)

```bash
# probe duration / resolution / frame count
ffprobe -v error -show_entries format=duration -of csv=p=0 video.mp4
ffprobe -v error -count_frames -select_streams v:0 -show_entries stream=nb_read_frames video.mp4

# extract a frame to eyeball captions
ffmpeg -y -ss 14 -i video.mp4 -frames:v 1 frame.png

# fast 10-frame preview render (no audio)
ffmpeg -i video.mp4 -t 0.4 -vf scale=270:480 -f null -
```
