# Jessa lab

A testbed for the screensaver's musical algorithm (`Jessa/Musical.m` + `Jessa/Sound.c`):
the physics runs in Python (numba-compiled), the sound in SuperCollider.

```sh
./jessa play                                   # random seed, live view + sound
./jessa play nine amber herons drift slowly    # a specific composition (quotes optional)
./jessa play "nine amber herons" --at 3:20     # start partway in
./jessa scan nine amber herons --length 10m    # metrics + timeline, ~1 s
./jessa survey 50 --length 5m                  # rank 50 random seeds
./jessa render nine amber herons --at 3:20 --length 5m   # → renders/*.m4a (or .mp3 if ffmpeg has lame; --wav to keep WAV)
```

## The loop

1. `./jessa play <seed>` and leave the window open.
2. Edit **`rules.py`** (physics, notes, timbre mapping, spatialisation, metrics heuristic) or
   **`synth.scd`** (the FM synth and reverb) and save.
3. Hear it. `rules.py` reloads in a second or two; by default the points stay put and the new
   rules take over from there (press **K** to restart from the seed on every save instead).
   Errors appear in the window; the old rules keep playing.

Keys: **space** pause · **R** restart · **N** new random seed · **/** type a seed ·
**→** skip 30 s (**⇧→** 5 min) · **F** save favourite · **K** keep-state/restart on save ·
**M** mute · **T** fading/accumulating trails · **C** clear · **D** dots/radii · **P** projection plane (3D+) ·
**H** hide HUD · **Q** quit

**F** appends a ready-to-run command to `favorites.txt` and snapshots the rules into `favorites/`,
so a favourite stays reproducible after you've changed `rules.py`.

A composition = seed sentence + rules version (the 8-character hash shown everywhere).
Seeds ignore case and punctuation.

## Faithful by default

`rules.py` reproduces the screensaver, including its accidents. Each has a switch:

| Quirk | Switch |
|---|---|
| Notes play at 1/2π of the intended pitch (radians vs Hz in `Sound.c`) | `PITCH_FIX` |
| Pair sonance is asymmetric within an octave (integer division in `calcSonance`) | `SONANCE_ORDER_QUIRK` |
| Only 24 voices; a note that misses out stays silent until it goes quiet | `MAX_VOICES` |
| Released notes hold ~0.25 s then stop dead (OpenAL queue draining) | `RELEASE_HOLD`, `RELEASE_FADE` |
| Parameters step every frame (zipper noise) | `PARAM_SMOOTHING` |
| The trails accumulate forever | `VIEW_FADE = 0` / **T** |

Deliberate differences from the original: the wrap-around distance uses a clean minimum-image
calculation (the original's corner case had a sign bug); a never-voiced note doesn't scribble on
voice 0 (an uninitialised-`voice` bug); Doppler is omitted (it was a few cents); the cathedral
reverb is approximated with GVerb, and a limiter replaces OpenAL's hard clipping; the random
numbers obviously differ. The original's "find a non-overlapping start spot" loop never actually
worked (the overlap it summed was always negative), so starting positions are plain uniform random,
as they effectively were.

## Files

- `rules.py`: everything tweakable
- `synth.scd`: SynthDefs (`jessa_voice` = the FM synth from `Sound.c`, `jessa_fx` = reverb + limiter)
- `jessalab/engine.py`: the simulation step (a port of `+[Musical update]`, any number of dimensions)
- `jessalab/audio.py`: world → OSC, live and offline (renders use the same messages as live)
- `jessalab/view.py`, `metrics.py`, `cli.py`, `seeds.py`
- `build/sclang.log`: SuperCollider's output, if something sounds wrong
