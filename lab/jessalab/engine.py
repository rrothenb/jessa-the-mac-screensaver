"""The simulation: a port of Musical.m's +update, generalised to D dimensions.

The per-step work runs in one numba-compiled function built from the current
rules module, so a 10-minute composition simulates in about a second.
"""
import hashlib
import importlib.util
import itertools
import math
import os
import sys
from dataclasses import dataclass

import numpy as np

_load_counter = itertools.count()


# ----------------------------------------------------------------------------
# Rules loading
# ----------------------------------------------------------------------------
@dataclass
class Rules:
    module: object
    path: str
    hash: str
    source: str
    D: int
    box: np.ndarray
    pitch: np.ndarray  # 2**octave * ratio, per note
    degree: np.ndarray  # scale degree 0..6, per note
    octave: np.ndarray
    S: np.ndarray  # S[i, j] = sonance of j as heard from i (asymmetric with the quirk)
    Su: np.ndarray  # S[min(i,j), max(i,j)]: what the pair loops in Musical.m use
    step: object  # compiled step function

    @property
    def n(self):
        return len(self.pitch)

    def __getattr__(self, name):  # rules.FPS etc.
        return getattr(self.module, name)


def _sonance_table(m, octs, nums, dens):
    n = len(octs)
    S = np.zeros((n, n))
    for i in range(n):
        for j in range(n):
            if i == j:
                S[i, j] = m.interval_sonance(1, 1)
                continue
            lo, hi = i, j
            if m.SONANCE_ORDER_QUIRK:
                if octs[lo] > octs[hi]:  # same-octave order never gets sorted (integer division)
                    lo, hi = hi, lo
            else:
                if 2.0 ** octs[lo] * nums[lo] / dens[lo] > 2.0 ** octs[hi] * nums[hi] / dens[hi]:
                    lo, hi = hi, lo
            num = 2 ** octs[hi] * nums[hi] * dens[lo]
            den = 2 ** octs[lo] * nums[lo] * dens[hi]
            g = math.gcd(num, den)
            S[i, j] = m.interval_sonance(num // g, den // g)
    iu = np.triu_indices(n, 1)
    Su = np.zeros_like(S)
    Su[iu] = S[iu]
    Su = Su + Su.T
    np.fill_diagonal(Su, np.diag(S))
    return S, Su


def load_rules(path, jit=True):
    """Import a rules file and compile its step function. Raises on any error."""
    path = os.path.abspath(path)
    with open(path) as f:
        source = f.read()
    name = f"jessa_rules_{next(_load_counter)}"
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec)
    sys.modules[name] = m  # numba needs to find the module of the functions it compiles
    spec.loader.exec_module(m)

    D = int(m.DIMENSIONS)
    box = np.array(m.box_size(D), dtype=np.float64)
    if box.shape != (D,):
        raise ValueError(f"box_size({D}) must return {D} numbers")
    octs, nums, dens, degs = [], [], [], []
    for _ in range(m.COPIES):
        for o in m.OCTAVES:
            for k, (nu, de) in enumerate(m.SCALE):
                octs.append(o)
                nums.append(nu)
                dens.append(de)
                degs.append(k)
    pitch = np.array([2.0**o * nu / de for o, nu, de in zip(octs, nums, dens)])
    S, Su = _sonance_table(m, octs, nums, dens)
    step = make_step(m, len(pitch), jit=jit)
    rules = Rules(
        module=m, path=path, hash=hashlib.sha1(source.encode()).hexdigest()[:8], source=source,
        D=D, box=box, pitch=pitch, degree=np.array(degs), octave=np.array(octs), S=S, Su=Su, step=step,
    )
    World(rules, 0).step()  # compile now (numba is lazy), so errors show up here and not mid-performance
    return rules


# ----------------------------------------------------------------------------
# The step function
# ----------------------------------------------------------------------------
# st (per-world scalar state) layout:
FRAME, COMPRESS, EXPAND, REP_MOD, EXPLOSIONS = range(5)


def make_step(m, n_notes, jit=True):
    if m.INTEGRATOR != "faithful":
        raise ValueError(f"unknown INTEGRATOR {m.INTEGRATOR!r}")
    if jit:
        import numba

        compile_ = numba.njit(cache=False)
    else:
        compile_ = lambda f: f  # noqa: E731

    vol_fn = compile_(m.volume_contribution)
    rad_fn = compile_(m.radius_from_global_sonance)
    str_fn = compile_(m.attraction_strength)
    force_fn = compile_(m.pair_force)

    MAXV = float(m.MAX_VOLUME)
    GSW = float(m.GLOBAL_SONANCE_WEIGHT)
    RANGE = float(m.INTERACTION_RANGE)
    RANGE2 = RANGE * RANGE
    FRIC = float(m.FRICTION)
    VMAX = float(m.MAX_SPEED)
    REST = float(m.REST_MASS)
    EXPLODE = bool(m.EXPLOSIONS)
    MAXT = int(m.MAX_TOUCHING)
    CF = int(m.COMPRESS_FRAMES)
    EF = int(m.EXPAND_FRAMES)
    CSTEP = float(m.COMPRESS_TO) ** (1.0 / max(CF, 1))
    EBOOST = float(m.EXPAND_BOOST)
    HOLD = int(round(m.RELEASE_HOLD * m.FPS))
    NV = int(m.MAX_VOICES) if m.MAX_VOICES > 0 else n_notes

    def step(pos, vel, speed, mass, radius, vol, last_vol, gs, voice, slot_free_at, slot_used,
             S, Su, box, st, delta, d2):
        N, D = pos.shape
        frame = int(st[FRAME])
        compress = int(st[COMPRESS])
        expand = int(st[EXPAND])
        rep_mod = st[REP_MOD]

        # --- wrapped (minimum-image) separations
        for i in range(N):
            d2[i, i] = 0.0
            for j in range(i + 1, N):
                s = 0.0
                for k in range(D):
                    x = pos[i, k] - pos[j, k]
                    L = box[k]
                    if x > 0.5 * L:
                        x -= L
                    elif x < -0.5 * L:
                        x += L
                    delta[i, j, k] = x
                    delta[j, i, k] = -x
                    s += x * x
                d2[i, j] = s
                d2[j, i] = s

        # --- volume: every overlapping pair adds to both notes
        counting = compress == 0 and expand == 0
        max_touching = 0
        touching = np.zeros(N, np.int64)
        for i in range(N):
            last_vol[i] = vol[i]
            vol[i] = 0.0
            gs[i] = 0.0
        for i in range(N - 1):
            for j in range(i + 1, N):
                rr = radius[i] + radius[j]
                if d2[i, j] < rr * rr:
                    if counting:
                        touching[i] += 1
                        touching[j] += 1
                        if touching[i] > max_touching:
                            max_touching = touching[i]
                        if touching[j] > max_touching:
                            max_touching = touching[j]
                    df = 1.0 - np.sqrt(d2[i, j]) / rr
                    c = vol_fn(df, Su[i, j])
                    vol[i] += c
                    vol[j] += c
        for i in range(N):
            if vol[i] > MAXV:
                vol[i] = MAXV

        # --- explosion cycle
        if EXPLODE:
            if max_touching > MAXT:
                if compress == 0:
                    st[EXPLOSIONS] += 1
                compress = CF
            if compress > 0:
                rep_mod *= CSTEP
                compress -= 1
                if compress == 0:
                    expand = EF
            if expand > 0:
                rep_mod = EBOOST
                expand -= 1
                if expand == 0:
                    rep_mod = 1.0

        # --- global sonance: how well each note fits with everything sounding
        for i in range(N):
            g = 0.0
            for j in range(N):
                if j != i and vol[j] != 0.0:
                    g += S[i, j] * vol[j] * GSW
            if g > 1.0:
                g = 1.0
            elif g < -1.0:
                g = -1.0
            gs[i] = g

        # --- forces, applied pair by pair (order matters, as in the original)
        tmp = np.empty(D)
        for i in range(N - 1):
            for j in range(i + 1, N):
                rr = radius[i] + radius[j]
                if d2[i, j] < RANGE2 * rr * rr and d2[i, j] > 0.01:
                    d = np.sqrt(d2[i, j])
                    f = force_fn(d, str_fn(gs[i], gs[j], Su[i, j]), mass[i], mass[j], rep_mod)
                    for e, o in ((i, j), (j, i)):
                        acc = f / mass[e]
                        closeness = 1.0 - d / (radius[e] + radius[o]) / RANGE
                        s2 = 0.0
                        for k in range(D):
                            v = vel[e, k] + delta[e, o, k] / d * acc - FRIC * vel[e, k] * closeness / mass[e]
                            tmp[k] = v
                            s2 += v * v
                        sp = np.sqrt(s2)
                        if sp < VMAX:  # otherwise this push is simply dropped
                            for k in range(D):
                                vel[e, k] = tmp[k]
                            speed[e] = sp
                            mass[e] = REST / np.sqrt(1.0 - sp * sp / (VMAX * VMAX))
                            radius[e] = rad_fn(gs[e])

        # --- move, wrapping around the edges
        for i in range(N):
            for k in range(D):
                x = pos[i, k] + vel[i, k]
                L = box[k]
                while x >= L:
                    x -= L
                while x < 0.0:
                    x += L
                pos[i, k] = x

        # --- voices: allocate when a note starts sounding, release when it stops
        for i in range(N):
            if vol[i] == 0.0 and last_vol[i] > 0.0:
                if voice[i] >= 0:
                    slot_used[voice[i]] = 0
                    slot_free_at[voice[i]] = frame + HOLD  # still draining its queued audio
                voice[i] = -1
            elif vol[i] > 0.0 and last_vol[i] == 0.0:
                voice[i] = -1
                for v in range(NV):
                    if slot_used[v] == 0 and frame >= slot_free_at[v]:
                        slot_used[v] = 1
                        voice[i] = v
                        break

        st[FRAME] = frame + 1
        st[COMPRESS] = compress
        st[EXPAND] = expand
        st[REP_MOD] = rep_mod

    return compile_(step)


# ----------------------------------------------------------------------------
# World state
# ----------------------------------------------------------------------------
class World:
    STATE = ("pos", "vel", "speed", "mass", "radius", "vol", "last_vol", "gs", "voice",
             "slot_free_at", "slot_used", "st")

    def __init__(self, rules, seed_int):
        self.rules = rules
        self.seed_int = seed_int
        m, N, D = rules.module, rules.n, rules.D
        rng = np.random.default_rng(seed_int)
        self.pos = np.empty((N, D))
        self.vel = np.empty((N, D))
        for i in range(N):
            self.pos[i] = rng.uniform(-0.01, 1.01, D) * rules.box
            if D == 2:
                h = rng.uniform(0, 2 * np.pi)
                direction = np.array([np.sin(h), np.cos(h)])
            else:
                direction = rng.normal(size=D)
                direction /= np.linalg.norm(direction)
            self.vel[i] = direction * m.INITIAL_SPEED
        self.pos %= rules.box
        self.speed = np.full(N, float(m.INITIAL_SPEED))
        self.mass = np.full(N, float(m.REST_MASS))
        self.radius = np.full(N, float(m.INITIAL_RADIUS))
        self.vol = np.zeros(N)
        self.last_vol = np.zeros(N)
        self.gs = np.zeros(N)
        self.voice = np.full(N, -1, np.int64)
        slots = max(N, int(m.MAX_VOICES))
        self.slot_free_at = np.zeros(slots, np.int64)
        self.slot_used = np.zeros(slots, np.int64)
        self.st = np.array([0.0, 0.0, 0.0, 1.0, 0.0])
        self._delta = np.zeros((N, N, D))
        self._d2 = np.zeros((N, N))

    @property
    def frame(self):
        return int(self.st[FRAME])

    @property
    def seconds(self):
        return self.frame / self.rules.FPS

    @property
    def phase(self):
        if self.st[COMPRESS] > 0:
            return "compressing"
        if self.st[EXPAND] > 0:
            return "expanding"
        return "normal"

    @property
    def explosions(self):
        return int(self.st[EXPLOSIONS])

    def step(self):
        r = self.rules
        r.step(self.pos, self.vel, self.speed, self.mass, self.radius, self.vol, self.last_vol, self.gs,
               self.voice, self.slot_free_at, self.slot_used, r.S, r.Su, r.box, self.st,
               self._delta, self._d2)

    def sounding(self):
        return self.voice >= 0

    def adopt_rules(self, rules):
        """Switch to new rules keeping the current state. False if the shapes don't fit."""
        if rules.n != self.rules.n or rules.D != self.rules.D:
            return False
        slots = max(rules.n, int(rules.MAX_VOICES))
        if slots > len(self.slot_used):
            self.slot_used = np.concatenate([self.slot_used, np.zeros(slots - len(self.slot_used), np.int64)])
            self.slot_free_at = np.concatenate([self.slot_free_at, np.zeros(slots - len(self.slot_free_at), np.int64)])
        self.rules = rules
        self.pos %= rules.box
        return True
