"""./jessa play | scan | survey | render"""
import argparse
import os
import sys
import time

from . import seeds
from .audio import ROOT

DEFAULT_RULES = os.path.join(ROOT, "rules.py")


def parse_time(s):
    """'200', '3:20', '5m', '90s' -> seconds."""
    s = s.strip().lower()
    if ":" in s:
        m, sec = s.split(":")
        return int(m) * 60 + float(sec)
    if s.endswith("m"):
        return float(s[:-1]) * 60
    if s.endswith("s"):
        return float(s[:-1])
    return float(s)


def _seed(words):
    if words:
        return " ".join(words)
    s = seeds.random_sentence()
    print(f'(no seed given, using "{s}")')
    return s


def _progress(label):
    def p(frac):
        print(f"\r{label} {frac:4.0%}", end="", file=sys.stderr, flush=True)
    return p


def cmd_play(a):
    from .view import play
    play(a.rules, _seed(a.seed), parse_time(a.at), a.mute)


def cmd_scan(a):
    from .engine import load_rules
    from .metrics import format_report, scan
    rules = load_rules(a.rules)
    text = seeds.normalize(_seed(a.seed))
    t = time.time()
    result, _ = scan(rules, seeds.seed_int(text), parse_time(a.length), _progress("simulating"))
    print(f"\r{' ' * 30}\r", end="", file=sys.stderr)
    print(format_report(rules, result, text))
    print(f"\n({time.time() - t:.1f}s)   hear it: ./jessa play \"{text}\""
          + (f" --at {_best_at(rules, result)}" if result["windows"] else ""))


def _best_at(rules, result):
    from .metrics import mmss
    return mmss(result["windows"][result["best"][0]]["t"])


def cmd_survey(a):
    from .engine import load_rules
    from .metrics import BLOCKS, mmss, scan
    rules = load_rules(a.rules)
    if a.seeds_file:
        with open(a.seeds_file) as f:
            texts = [seeds.normalize(line) for line in f if line.strip()]
    else:
        texts = []
        while len(texts) < a.count:
            s = seeds.normalize(seeds.random_sentence())
            if s not in texts:
                texts.append(s)
    rows = []
    for k, text in enumerate(texts):
        print(f"\rscanning {k + 1}/{len(texts)}", end="", file=sys.stderr, flush=True)
        result, _ = scan(rules, seeds.seed_int(text), parse_time(a.length))
        rows.append((result, text))
    print(f"\r{' ' * 30}\r", end="", file=sys.stderr)
    rows.sort(key=lambda r: -r[0]["score"])
    voices = rules.MAX_VOICES or rules.n
    print(f"rules {rules.hash}, {len(rows)} seeds × {a.length}, best first\n")
    print(" score  silent  poly  starts/m  cons   best from      polyphony over time            seed")
    for result, text in rows[: a.top]:
        o, W = result["overall"], result["windows"]
        b0, b1 = result["best"]
        spark = "".join(BLOCKS[min(8, int(round(w["polyphony"] / voices * 8)))] for w in W)
        print(f"  {result['score']:.2f}  {o['silence']:5.0%}  {o['polyphony']:4.1f}  {o['events_per_min']:7.0f}"
              f"  {o['consonance']:+.2f}  {mmss(W[b0]['t'])} ({mmss((b1 - b0) * rules.METRIC_WINDOW)})"
              f"  |{spark:<28}|  {text}")
    if rows:
        print(f'\nhear the top one: ./jessa play "{rows[0][1]}" --at {_best_at(rules, rows[0][0])}')


def cmd_render(a):
    from . import audio
    from .engine import World, load_rules
    from .metrics import mmss
    rules = load_rules(a.rules)
    text = seeds.normalize(_seed(a.seed))
    world = World(rules, seeds.seed_int(text))
    start, length = parse_time(a.at), parse_time(a.length)
    for _ in range(int(start * rules.FPS)):
        world.step()
    out = a.out
    if not out:
        os.makedirs(os.path.join(ROOT, "renders"), exist_ok=True)
        slug = "-".join(text.split())[:60]
        out = os.path.join(ROOT, "renders", f"{slug}_{mmss(start).replace(':', 'm')}s_{rules.hash}.wav")
    path = audio.render(world, length, out, mp3=not a.wav, progress=_progress("rendering"))
    print(f"\r{' ' * 30}\r{path}")


def main(argv=None):
    p = argparse.ArgumentParser(prog="jessa", description="Testbed for the Jessa musical algorithm.")
    p.add_argument("--rules", default=DEFAULT_RULES, help="rules file (default: rules.py)")
    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("play", help="live view and sound; hot-reloads rules.py and synth.scd")
    sp.add_argument("seed", nargs="*", help="seed sentence (random if omitted)")
    sp.add_argument("--at", default="0", help="start this far in, e.g. 3:20")
    sp.add_argument("--mute", action="store_true", help="no sound")
    sp.set_defaults(fn=cmd_play)

    sp = sub.add_parser("scan", help="simulate silently and report metrics")
    sp.add_argument("seed", nargs="*")
    sp.add_argument("--length", default="10m")
    sp.set_defaults(fn=cmd_scan)

    sp = sub.add_parser("survey", help="scan many random seeds and rank them")
    sp.add_argument("count", nargs="?", type=int, default=30)
    sp.add_argument("--length", default="5m")
    sp.add_argument("--top", type=int, default=20)
    sp.add_argument("--seeds-file", help="one seed sentence per line instead of random ones")
    sp.set_defaults(fn=cmd_survey)

    sp = sub.add_parser("render", help="write a composition to an audio file")
    sp.add_argument("seed", nargs="*")
    sp.add_argument("--at", default="0", help="start time, e.g. 3:20")
    sp.add_argument("--length", default="5m")
    sp.add_argument("--wav", action="store_true", help="keep the WAV instead of compressing")
    sp.add_argument("--out", help="output path")
    sp.set_defaults(fn=cmd_render)

    # allow --rules after the subcommand too
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--rules" in argv[1:]:
        i = argv.index("--rules")
        argv = argv[i:i + 2] + argv[:i] + argv[i + 2:]
    a = p.parse_args(argv)
    if not os.path.exists(a.rules) and os.path.exists(os.path.join(ROOT, a.rules)):
        a.rules = os.path.join(ROOT, a.rules)  # e.g. favorites/rules-xxxx.py from anywhere
    a.rules = os.path.abspath(a.rules)
    a.fn(a)


if __name__ == "__main__":
    main()
