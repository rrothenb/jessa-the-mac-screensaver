"""
rules.py: everything about the musical algorithm you'd want to tweak.

Save this file while `./jessa play` is running and it hot-reloads:
  * keep-state mode (default): the points stay where they are and the new rules
    take over from there, so you hear the change happen.
  * restart mode (press K in the view): the composition restarts from its seed.
A syntax error or exception just shows up in the view; the old rules keep running.

The defaults reproduce Musical.m / Sound.c from the screensaver, quirks included.
Each quirk has a switch here so you can hear it with and without.

Functions marked (compiled) are compiled with numba: use plain arithmetic, `np.`
math functions, min/max, and if/else. No Python lists, dicts or strings inside them.
They read the module's constants when compiled, so editing a constant is fine.
"""
import numpy as np

# =============================================================================
# World
# =============================================================================
DIMENSIONS = 2
SCREEN_WIDTH, SCREEN_HEIGHT = 1440, 900  # the virtual screen; the original's constants scale with its area
FPS = 30  # simulation steps per second (the screensaver did one step per animation frame)

AREA = SCREEN_WIDTH * SCREEN_HEIGHT
SQRT_AREA = np.sqrt(AREA)


def box_size(D):
    """Extent of the (wrapping) world along each dimension."""
    return [SCREEN_WIDTH, SCREEN_HEIGHT] + [SQRT_AREA] * (D - 2)


# =============================================================================
# Notes: 7 octaves x the just-intonation A major scale = 49 points
# =============================================================================
SCALE = [(1, 1), (9, 8), (5, 4), (4, 3), (3, 2), (5, 3), (15, 8)]
OCTAVES = range(1, 8)  # note frequency = 2**octave * ratio * BASE_HZ
BASE_HZ = 27.5
COPIES = 1  # how many points per note (the original's outer `i < 1` loop)

# Musical.m's calcSonance decides which note is "low" with integer division
# (9/8 == 1), so inside an octave the order is never sorted out and the
# sonance of a pair depends on which note asks: 5/4 vs 3/2 is "6/5" one way and
# "5/6" (denominator 6) the other. True = keep that behaviour.
SONANCE_ORDER_QUIRK = True


def interval_sonance(numerator, denominator):
    """Sonance of a reduced interval: +1 for unison/octave down toward -1 for harsh ones."""
    return 2.0 / np.sqrt(denominator) - 1.0


# =============================================================================
# Constants from Musical.m (they scale with the virtual screen)
# =============================================================================
REST_RADIUS = SQRT_AREA * 0.065
MIN_RADIUS = SQRT_AREA * 0.00125
INITIAL_RADIUS = REST_RADIUS + MIN_RADIUS
INITIAL_SPEED = SQRT_AREA * 0.0002
MAX_SPEED = SQRT_AREA * 0.001  # also the "speed of light" for the relativistic mass
FORCE_CONSTANT = AREA * 0.0000000125
REPULSIVE_FORCE_CONSTANT = AREA**2 * 0.0000002
FRICTION = SQRT_AREA * 0.0000001
REST_MASS = 5.0

# =============================================================================
# Volume: a note only sounds while its disc overlaps another disc
# =============================================================================
MAX_VOLUME = 1.0


def volume_contribution(distance_factor, pair_sonance):  # (compiled)
    """What one overlapping pair adds to each note's volume.
    distance_factor is 1 when the centres coincide and 0 when the discs just touch."""
    return distance_factor * (pair_sonance / 2 + 0.5)


# =============================================================================
# Global sonance: how well a note fits with everything that's sounding
# =============================================================================
GLOBAL_SONANCE_WEIGHT = 0.25  # contribution = sonance(me, other) * other.volume * weight, summed, clamped to +-1


def radius_from_global_sonance(gs):  # (compiled)
    """Notes that fit the current harmony grow (and so touch more); ones that clash shrink."""
    return REST_RADIUS * (gs + 1) / 2 + MIN_RADIUS


# =============================================================================
# Forces
# =============================================================================
INTERACTION_RANGE = np.sqrt(2.0)  # forces act out to this multiple of the touching distance


def attraction_strength(gs1, gs2, pair_sonance):  # (compiled)
    """Attract only if both notes fit the room AND each other (a negative result repels)."""
    return min(gs1, gs2, pair_sonance)


def pair_force(d, strength, m1, m2, repulsion_modifier):  # (compiled)
    """Force between two notes at distance d. Positive pushes apart."""
    attraction = strength * FORCE_CONSTANT * m1 * m2 / d
    core_repulsion = REPULSIVE_FORCE_CONSTANT * repulsion_modifier / d**4
    return core_repulsion - attraction


# =============================================================================
# Motion (the "faithful" integrator)
#   * each pair's push is applied in turn; if it would take a note past
#     MAX_SPEED that push is simply dropped (the main energy sink in the original)
#   * mass grows relativistically with speed
#   * friction is applied per interaction, scaled by closeness (and is tiny)
# =============================================================================
INTEGRATOR = "faithful"

# =============================================================================
# The "explosion": when some note touches too many others, the core repulsion
# drains away for COMPRESS_FRAMES, then is boosted for EXPAND_FRAMES.
# =============================================================================
EXPLOSIONS = True
MAX_TOUCHING = 10
COMPRESS_FRAMES = 900
EXPAND_FRAMES = 900
COMPRESS_TO = 1.0 / 100.0  # repulsion multiplier reached at the end of the compression
EXPAND_BOOST = 100.0  # repulsion multiplier during the expansion

# =============================================================================
# Sound
# =============================================================================
MAX_VOICES = 24  # 0 = unlimited. A note that can't get a voice stays silent until it goes quiet and comes back.

# Sound.c turns `frequency * 27.5 * seconds` straight into sin(), i.e. radians,
# so every note actually played at 1/(2*pi) of its intended pitch (~2.65
# octaves down, not in A, the lowest fundamentals around 9 Hz). True = fix it.
PITCH_FIX = False

# In the original a released voice keeps playing what's already queued in
# OpenAL (~0.25 s at its last settings) and then stops dead.
RELEASE_HOLD = 0.25  # seconds the last settings hold after a note goes silent
RELEASE_FADE = 0.003  # seconds of fade at the very end (raise it to get rid of the click)
ATTACK = 0.01  # seconds of fade-in when a note starts
PARAM_SMOOTHING = 0.0  # seconds; the original stepped every frame (raise it to remove zipper noise)

MIN_PITCH = 2.0**OCTAVES[0] * SCALE[0][0] / SCALE[0][1]
MAX_PITCH = 2.0**OCTAVES[-1] * SCALE[-1][0] / SCALE[-1][1]


def note_hz(pitch):
    """pitch = 2**octave * ratio (2 .. 240). Returns the frequency actually played."""
    hz = pitch * BASE_HZ
    return hz if PITCH_FIX else hz / (2 * np.pi)


def a_weighting(f):
    f2 = f * f
    return 12200**2 * f2 * f2 / ((f2 + 20.6**2) * (f2 + 12200**2) * np.sqrt((f2 + 107.7**2) * (f2 + 737.9**2)))


def loudness(volume, pitch):
    """Amplitude of a voice. The original compensated with A-weighting of the
    *intended* frequency (even though it played a different one)."""
    return volume * 0.025 / a_weighting(pitch * BASE_HZ) * 0.75 * 0.75  # source gain x listener gain


def timbre(global_sonance, volume, pitch, speed_fraction):
    """The three knobs of the FM synth in synth.scd (a, b, c)."""
    a = global_sonance / 2 + 0.5
    b = volume * (pitch - MIN_PITCH) / (MAX_PITCH - MIN_PITCH)
    c = speed_fraction
    return a, b, c


def spatial(pos):
    """Stereo pan (-1..1) and distance gain for each note. pos is (n, D).
    Mimics the OpenAL setup: listener at bottom-centre of the screen, 2 units
    in front of it; inverse-distance falloff beyond 500 px. (Doppler was a few
    cents at most, so it's left out.)"""
    rx = pos[:, 0] - SCREEN_WIDTH / 2
    ry = pos[:, 1] - SCREEN_HEIGHT
    dist = np.sqrt(rx * rx + ry * ry + 4.0)
    pan = rx / dist
    gain = np.minimum(1.0, 500.0 / dist)
    return pan, gain


# =============================================================================
# Metrics (used by `scan`, `survey` and the view's status line)
# =============================================================================
METRIC_WINDOW = 30  # seconds per row of the scan timeline


def interest(w):
    """A 0..1 guess at how worth-listening-to a window is. w has keys:
    silence (fraction of time with nothing sounding), polyphony (mean notes
    sounding), events_per_min (note starts per minute), consonance (-1..1),
    variety (0..1 pitch-class spread), longest_hold (seconds the same set of
    notes held unchanged), exploding (fraction of the window in the explosion cycle),
    starved (fraction of time some note should be sounding but has no voice).
    Purely a heuristic: tune it to your ears."""
    if w["silence"] > 0.9:
        return 0.0
    presence = 1.0 - w["silence"]
    texture = min(w["polyphony"], 4.0) / 4.0
    ev = w["events_per_min"]
    motion = min(ev / 20.0, 1.0) * (1.0 if ev < 200 else 200.0 / ev)  # some change, not a blur
    stuck = min(w["longest_hold"] / METRIC_WINDOW, 1.0)
    return presence * (0.4 + 0.6 * texture) * (0.3 + 0.7 * motion) * (0.6 + 0.4 * w["variety"]) * (1.0 - 0.5 * stuck)


# =============================================================================
# View
# =============================================================================
VIEW_SCALE = 0.75  # window size relative to the virtual screen
VIEW_FADE = 6  # 0..255 fade per frame; 0 = the screensaver's endless accumulation (T toggles)
