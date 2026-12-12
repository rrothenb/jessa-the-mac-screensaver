"""Headless analysis: is a composition worth listening to, and from when?"""
import numpy as np

from .engine import COMPRESS, EXPAND, World

BLOCKS = " ▁▂▃▄▅▆▇█"


def record(world, seconds, progress=None):
    """Run the world for `seconds`, keeping what matters per frame."""
    fps = world.rules.FPS
    F = int(round(seconds * fps))
    N = world.rules.n
    sound = np.zeros((F, N), bool)
    vol = np.zeros((F, N), np.float32)
    exploding = np.zeros(F, bool)
    starved = np.zeros(F, bool)
    for f in range(F):
        world.step()
        s = world.voice >= 0
        sound[f] = s
        vol[f] = world.vol * s
        exploding[f] = world.st[COMPRESS] > 0 or world.st[EXPAND] > 0
        starved[f] = np.any((world.vol > 0) & ~s)
        if progress and f % (fps * 10) == 0:
            progress(f / F)
    return {"sound": sound, "vol": vol, "exploding": exploding, "starved": starved, "fps": fps,
            "start": world.frame - F}


def _window_stats(rules, sound, vol, exploding, starved, fps):
    F = len(sound)
    secs = F / fps
    count = sound.sum(1)
    silence = float((count == 0).mean())
    prev = np.vstack([sound[:1], sound[:-1]])
    events = int((sound & ~prev).sum())
    # volume-weighted consonance among what's sounding
    V = vol.astype(np.float64)
    Su = rules.Su.copy()
    np.fill_diagonal(Su, 0)
    num = np.einsum("fi,ij,fj->f", V, Su, V)
    den = V.sum(1) ** 2 - (V * V).sum(1)
    ok = den > 1e-9
    consonance = float((num[ok] / den[ok]).mean()) if ok.any() else 0.0
    # pitch-class spread
    by_degree = np.array([V[:, rules.degree == k].sum() for k in range(rules.degree.max() + 1)])
    if by_degree.sum() > 0:
        p = by_degree / by_degree.sum()
        p = p[p > 0]
        variety = float(-(p * np.log(p)).sum() / np.log(len(by_degree)))
    else:
        variety = 0.0
    # longest stretch with the same (non-empty) set of notes
    changed = np.any(sound != prev, axis=1)
    longest, run = 0, 0
    for f in range(F):
        run = 1 if changed[f] else run + 1
        if count[f] > 0 and run > longest:
            longest = run
    w = {
        "silence": silence,
        "polyphony": float(count.mean()),
        "events_per_min": events * 60.0 / secs,
        "consonance": consonance,
        "variety": variety,
        "longest_hold": longest / fps,
        "exploding": float(exploding.mean()),
        "starved": float(starved.mean()),
        "distinct_notes": int(sound.any(0).sum()),
    }
    w["interest"] = float(rules.interest(w))
    return w


def analyse(rules, rec):
    fps = rec["fps"]
    wlen = int(rules.METRIC_WINDOW * fps)
    F = len(rec["sound"])
    windows = []
    for a in range(0, F - wlen // 2, wlen):
        b = min(a + wlen, F)
        w = _window_stats(rules, rec["sound"][a:b], rec["vol"][a:b], rec["exploding"][a:b], rec["starved"][a:b], fps)
        w["t"] = (rec["start"] + a) / fps
        windows.append(w)
    overall = _window_stats(rules, rec["sound"], rec["vol"], rec["exploding"], rec["starved"], fps)
    interest = np.array([w["interest"] for w in windows])
    # best stretch: contiguous windows maximising sum(interest - half the peak)
    best = (0, 1)
    if len(interest) and interest.max() > 0:
        gain = interest - 0.5 * interest.max()
        cur, start, top = 0.0, 0, -1e9
        for k, g in enumerate(gain):
            if cur <= 0:
                cur, start = 0.0, k
            cur += g
            if cur > top:
                top, best = cur, (start, k + 1)
    k = max(1, len(interest) // 3)
    score = float(np.sort(interest)[-k:].mean()) if len(interest) else 0.0
    return {"windows": windows, "overall": overall, "best": best, "score": score}


def scan(rules, seed_int, seconds, progress=None):
    world = World(rules, seed_int)
    return analyse(rules, record(world, seconds, progress)), world


def mmss(t):
    t = int(round(t))
    return f"{t // 60:02d}:{t % 60:02d}"


def stars(x):
    n = x * 5
    full = int(n)
    return "█" * full + ("▌" if n - full >= 0.5 else "")


def format_report(rules, result, seed_text):
    out = []
    o, W = result["overall"], result["windows"]
    voices = rules.MAX_VOICES or rules.n
    spark = "".join(BLOCKS[min(8, int(round(w["polyphony"] / voices * 8)))] for w in W)
    out.append(f'"{seed_text}"   rules {rules.hash}   {rules.D}D')
    out.append(f"  polyphony over time  |{spark}|")
    out.append(f"  score {result['score']:.2f}   silent {o['silence']:.0%}   polyphony {o['polyphony']:.1f}"
               f"   note starts/min {o['events_per_min']:.0f}   consonance {o['consonance']:+.2f}"
               f"   variety {o['variety']:.2f}\n        voice-starved {o['starved']:.0%} (notes that should sound but have no voice)"
               f"   in explosion cycle {o['exploding']:.0%}")
    a, b = result["best"]
    if W and W[a]["interest"] > 0:
        out.append(f"  ▶ listen from {mmss(W[a]['t'])} for about {mmss((b - a) * rules.METRIC_WINDOW)}")
    else:
        out.append("  ▶ nothing much worth hearing")
    out.append("")
    out.append("   time  polyphony     starts/m  cons  var  silent starved hold   boom  interest")
    for k, w in enumerate(W):
        bar = "▇" * int(round(w["polyphony"] / voices * 10))
        mark = "▶" if a <= k < b else " "
        out.append(f" {mark} {mmss(w['t'])}  {bar:<10} {w['polyphony']:4.1f} {w['events_per_min']:6.0f}"
                   f"  {w['consonance']:+.2f} {w['variety']:.2f}  {w['silence']:5.0%}  {w['starved']:5.0%}  {w['longest_hold']:4.1f}s"
                   f"  {'*' if w['exploding'] > 0 else ' ':^4}  {stars(w['interest'])}")
    return "\n".join(out)
