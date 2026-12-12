"""`./jessa play`: live view + sound, hot-reloading rules.py and synth.scd."""
import colorsys
import datetime
import itertools
import os
import threading
import time
import traceback
from collections import deque

import numpy as np

os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")
import pygame  # noqa: E402
import pygame.gfxdraw  # noqa: E402

from . import seeds  # noqa: E402
from .audio import ROOT, LiveAudio  # noqa: E402
from .engine import World, load_rules  # noqa: E402
from .metrics import mmss  # noqa: E402

HELP = ("space pause · R restart · N new seed · / type seed · → +30s (⇧ +5m) · F favorite · "
        "K keep/restart on save · M mute · T trails · C clear · D dots · P plane · H hud · Q quit")


class Watcher:
    """Reports a file as changed once its mtime has settled (editors write in bursts)."""

    def __init__(self, path):
        self.path = path
        self.mtime = self._get()
        self.pending = None

    def _get(self):
        try:
            return os.stat(self.path).st_mtime
        except OSError:
            return None

    def changed(self):
        m = self._get()
        if m != self.mtime:
            self.mtime = m
            self.pending = time.time()
        if self.pending and time.time() - self.pending > 0.25:
            self.pending = None
            return True
        return False


class Player:
    def __init__(self, rules_path, seed_text, at=0.0, mute=False):
        self.rules_path = os.path.abspath(rules_path)
        print("compiling rules…", flush=True)
        self.rules = load_rules(self.rules_path)
        self.seed_text = seed_text
        self.keep_state = True
        self.paused = False
        self.muted = mute
        self.show_hud = True
        self.dots = 0
        self.plane = (0, 1)
        self.accumulate = self.rules.VIEW_FADE == 0
        self.messages = deque(maxlen=4)
        self.error = None
        self.typing = None
        self.poly_history = deque(maxlen=60 * self.rules.FPS)
        self.compiling = None  # (thread, result holder)
        self._synth_pending = False
        self.rules_watch = Watcher(self.rules_path)
        self.synth_watch = Watcher(os.path.join(ROOT, "synth.scd"))

        pygame.init()
        self._open_window()
        self.font = pygame.font.SysFont("menlo,monaco,courier", 13)
        self.big = pygame.font.SysFont("menlo,monaco,courier", 16, bold=True)

        self.audio = None
        if not mute:
            self._draw_splash("starting SuperCollider…")
            try:
                self.audio = LiveAudio(log=self.say)
            except Exception as e:  # keep going silently
                self.say(f"no sound: {e}", error=True)
        self.new_world(seed_text, at)

    # ---------------------------------------------------------------- setup
    def _open_window(self):
        s = self.rules.VIEW_SCALE
        self.size = (int(self.rules.SCREEN_WIDTH * s), int(self.rules.SCREEN_HEIGHT * s))
        self.screen = pygame.display.set_mode(self.size)
        self.trails = pygame.Surface(self.size)
        self.fader = pygame.Surface(self.size)
        self.fader.fill((0, 0, 0))

    def _draw_splash(self, text):
        self.screen.fill((0, 0, 0))
        self.screen.blit(self.big.render(text, True, (200, 200, 200)), (20, 20))
        pygame.display.flip()

    def say(self, text, error=False):
        self.messages.append((time.time(), text, error))
        print(("! " if error else "· ") + text, flush=True)

    def new_world(self, seed_text, at=0.0):
        self.seed_text = seeds.normalize(seed_text)
        self.world = World(self.rules, seeds.seed_int(self.seed_text))
        self.trails.fill((0, 0, 0))
        self.poly_history.clear()
        pygame.display.set_caption(f"jessa · {self.seed_text}")
        print(f'\n♪ "{self.seed_text}"   replay: ./jessa play "{self.seed_text}"', flush=True)
        if at > 0:
            self.skip(at)
        elif self.audio:
            self.audio.silence()

    def skip(self, seconds):
        if self.audio:
            self.audio.silence()
        for _ in range(int(seconds * self.rules.FPS)):
            self.world.step()
        self.trails.fill((0, 0, 0))

    # ---------------------------------------------------------------- reloads
    def _check_reloads(self):
        if self.rules_watch.changed() and self.compiling is None:
            holder = {}

            def work():
                try:
                    holder["rules"] = load_rules(self.rules_path)
                except Exception:
                    holder["error"] = traceback.format_exc(limit=-2)

            t = threading.Thread(target=work, daemon=True)
            t.start()
            self.compiling = (t, holder)
            self.say("rules.py changed: compiling…")
        if self.compiling and not self.compiling[0].is_alive():
            holder = self.compiling[1]
            self.compiling = None
            if "error" in holder:
                self.error = holder["error"].strip().splitlines()
                self.say("rules.py has an error, still running the old rules", error=True)
                print(holder["error"], flush=True)
            else:
                self.error = None
                old = self.rules
                self.rules = holder["rules"]
                if self.rules.SCREEN_WIDTH != old.SCREEN_WIDTH or self.rules.SCREEN_HEIGHT != old.SCREEN_HEIGHT \
                        or self.rules.VIEW_SCALE != old.VIEW_SCALE:
                    self._open_window()
                if self.plane[1] >= self.rules.D:
                    self.plane = (0, 1)
                if self.keep_state and self.world.adopt_rules(self.rules):
                    self.say(f"rules {self.rules.hash} loaded, continuing from here")
                else:
                    self.new_world(self.seed_text)
                    self.say(f"rules {self.rules.hash} loaded, restarted from the seed"
                             + (" (notes/dimensions changed)" if self.keep_state else ""))
        if self.synth_watch.changed() and self.audio:
            self.audio.reload_synth()
            self.say("synth.scd changed: reloading…")
            self._synth_pending = True
        if self._synth_pending and self.audio.reload_result:
            ok, msg = self.audio.reload_result
            self._synth_pending = False
            if ok:
                self.audio.restart_fx()
                self.say("synth.scd reloaded (new notes use it)")
            else:
                self.say(f"synth.scd: {msg} (see build/sclang.log)", error=True)

    # ---------------------------------------------------------------- favorites
    def favorite(self):
        fav_dir = os.path.join(ROOT, "favorites")
        os.makedirs(fav_dir, exist_ok=True)
        snap = os.path.join(fav_dir, f"rules-{self.rules.hash}.py")
        if not os.path.exists(snap):
            with open(snap, "w") as f:
                f.write(self.rules.source)
        when = mmss(max(0, self.world.seconds - 10))
        line = (f'{datetime.datetime.now():%Y-%m-%d %H:%M}  ./jessa play "{self.seed_text}" --at {when} '
                f"--rules favorites/rules-{self.rules.hash}.py\n")
        with open(os.path.join(ROOT, "favorites.txt"), "a") as f:
            f.write(line)
        self.say(f"saved to favorites.txt ({when}, rules {self.rules.hash})")

    # ---------------------------------------------------------------- drawing
    def _project(self, x):
        a, b = self.plane
        box = self.rules.box
        return x[..., a] / box[a] * self.size[0], x[..., b] / box[b] * self.size[1]

    def _hue(self, i):
        r = self.rules
        norm = (r.pitch[i] - r.MIN_PITCH) / (r.MAX_PITCH - r.MIN_PITCH)
        return (norm * 255 / 2 + 10) / 255

    def draw_lines(self):
        """The screensaver's picture: two thin lines per touching pair."""
        w, r = self.world, self.rules
        pos = w.pos
        raw = pos[:, None, :] - pos[None, :, :]
        delta = raw - r.box * np.round(raw / r.box)
        d2 = (delta**2).sum(-1)
        rr = w.radius[:, None] + w.radius[None, :]
        ii, jj = np.nonzero(np.triu(d2 < rr * rr, 1))
        if not len(ii):
            return
        px, py = self._project(pos)
        dx, dy = self._project(delta)
        wrapped = np.any(np.abs(raw - delta) > 1e-9, axis=-1)
        # hsv(h, 1, v) == v * hsv(h, 1, 1), so precompute each note's full-brightness colour
        base = np.array([colorsys.hsv_to_rgb(self._hue(i), 1, 1) for i in range(r.n)]) * 255
        closeness = 1 - np.sqrt(d2[ii, jj]) / rr[ii, jj]
        alpha = ((r.S[ii, jj] / 2 + 0.5) * 255 / 4).astype(int)
        line = pygame.gfxdraw.line
        surf = self.trails
        for k in range(len(ii)):
            if alpha[k] <= 0:
                continue
            i, j = ii[k], jj[k]
            ends = ((i, j), (j, i)) if wrapped[i, j] else ((i, j),)
            for a_, b_ in ends:
                c1 = (*(base[a_] * closeness[k]).astype(int), alpha[k])
                c2 = (*(base[b_] * closeness[k]).astype(int), alpha[k])
                x1, y1 = int(px[a_]), int(py[a_])
                x2, y2 = int(px[a_] - dx[a_, b_]), int(py[a_] - dy[a_, b_])
                line(surf, x1, y1, x2, y2, c1)
                line(surf, x1 + 1, y1 + 1, x2 + 1, y2 + 1, c2)

    def draw_dots(self):
        w = self.world
        px, py = self._project(w.pos)
        scale = self.size[0] / self.rules.box[self.plane[0]]
        for i in range(self.rules.n):
            col = [int(c * 255) for c in colorsys.hsv_to_rgb(self._hue(i), 0.8, 1)]
            x, y = int(px[i]), int(py[i])
            if w.voice[i] >= 0:
                pygame.draw.circle(self.screen, col, (x, y), 3 + int(4 * w.vol[i]))
            else:
                pygame.draw.circle(self.screen, col, (x, y), 2, 1)
            if self.dots == 2:
                pygame.gfxdraw.aacircle(self.screen, x, y, max(1, int(w.radius[i] * scale)), (*col, 60))

    def draw_hud(self):
        w, r = self.world, self.rules
        sounding = int((w.voice >= 0).sum())
        voices = r.MAX_VOICES or r.n
        state = "PAUSED" if self.paused else ("muted" if self.muted or not self.audio else "playing")
        lines = [
            (f'"{self.seed_text}"', (255, 255, 255)),
            (f"{mmss(w.seconds)}  {state}   rules {r.hash}  {r.D}D   on save: "
             f"{'keep state' if self.keep_state else 'restart'}", (200, 200, 200)),
            (f"sounding {sounding:2d}/{voices}   mean global sonance {w.gs.mean():+.2f}   "
             f"{w.phase}{'' if w.phase == 'normal' else f' (repulsion ×{w.st[3]:.2f})'}   "
             f"explosions {w.explosions}", (200, 200, 200)),
        ]
        if self.compiling:
            lines.append(("compiling rules…", (255, 220, 120)))
        y = 8
        panel = pygame.Surface((self.size[0], 18 * (len(lines) + len(self.messages)) + 12), pygame.SRCALPHA)
        panel.fill((0, 0, 0, 140))
        self.screen.blit(panel, (0, 0))
        for text, col in lines:
            self.screen.blit(self.font.render(text, True, col), (10, y))
            y += 18
        now = time.time()
        for t, text, err in list(self.messages):
            if now - t < 6:
                self.screen.blit(self.font.render(text, True, (255, 120, 120) if err else (140, 220, 160)), (10, y))
                y += 18
        if self.error:
            y += 6
            for text in self.error[-6:]:
                self.screen.blit(self.font.render(text[:160], True, (255, 120, 120)), (10, y))
                y += 16
        # polyphony over the last minute
        h = 40
        base = self.size[1] - 24
        hist = np.array(self.poly_history)
        if len(hist) > 1:
            xs = np.linspace(10, self.size[0] - 10, self.poly_history.maxlen)[-len(hist):]
            ys = base - hist / voices * h
            pygame.draw.lines(self.screen, (90, 160, 255), False, list(zip(xs, ys)), 1)
        self.screen.blit(self.font.render("polyphony, last minute", True, (90, 120, 160)), (10, base - h - 16))
        self.screen.blit(self.font.render(HELP, True, (110, 110, 110)), (10, self.size[1] - 18))

    def draw_typing(self):
        box = pygame.Surface((self.size[0] - 40, 40), pygame.SRCALPHA)
        box.fill((20, 20, 40, 230))
        self.screen.blit(box, (20, self.size[1] // 2 - 20))
        self.screen.blit(self.big.render("seed: " + self.typing + "▏", True, (255, 255, 255)),
                         (32, self.size[1] // 2 - 10))

    # ---------------------------------------------------------------- input
    def on_key(self, ev):
        if self.typing is not None:
            if ev.key == pygame.K_RETURN:
                text, self.typing = self.typing.strip(), None
                if text:
                    self.new_world(text)
            elif ev.key == pygame.K_ESCAPE:
                self.typing = None
            elif ev.key == pygame.K_BACKSPACE:
                self.typing = self.typing[:-1]
            elif ev.unicode and ev.unicode.isprintable():
                self.typing += ev.unicode
            return True
        k = ev.key
        if k in (pygame.K_q, pygame.K_ESCAPE):
            return False
        if k == pygame.K_SPACE:
            self.paused = not self.paused
            if self.paused and self.audio:
                self.audio.silence()
        elif k == pygame.K_r:
            self.new_world(self.seed_text)
        elif k == pygame.K_n:
            self.new_world(seeds.random_sentence())
        elif k == pygame.K_SLASH:
            self.typing = ""
        elif k == pygame.K_RIGHT:
            secs = 300 if ev.mod & pygame.KMOD_SHIFT else 30
            self.skip(secs)
            self.say(f"skipped to {mmss(self.world.seconds)}")
        elif k == pygame.K_f:
            self.favorite()
        elif k == pygame.K_k:
            self.keep_state = not self.keep_state
            self.say("on save: " + ("keep state" if self.keep_state else "restart from seed"))
        elif k == pygame.K_m:
            self.muted = not self.muted
            if self.muted and self.audio:
                self.audio.silence()
        elif k == pygame.K_t:
            self.accumulate = not self.accumulate
            self.say("trails: " + ("accumulate forever (as the screensaver)" if self.accumulate else "fade"))
        elif k == pygame.K_c:
            self.trails.fill((0, 0, 0))
        elif k == pygame.K_d:
            self.dots = (self.dots + 1) % 3
        elif k == pygame.K_p and self.rules.D > 2:
            pairs = list(itertools.combinations(range(self.rules.D), 2))
            self.plane = pairs[(pairs.index(self.plane) + 1) % len(pairs)]
            self.trails.fill((0, 0, 0))
            self.say(f"showing dimensions {self.plane[0] + 1} and {self.plane[1] + 1}")
        elif k == pygame.K_h:
            self.show_hud = not self.show_hud
        return True

    # ---------------------------------------------------------------- loop
    def run(self):
        clock = pygame.time.Clock()
        running = True
        try:
            while running:
                for ev in pygame.event.get():
                    if ev.type == pygame.QUIT:
                        running = False
                    elif ev.type == pygame.KEYDOWN:
                        running = self.on_key(ev)
                self._check_reloads()
                if not self.paused:
                    self.world.step()
                    if self.audio and not self.muted:
                        self.audio.frame(self.world)
                    self.poly_history.append(int((self.world.voice >= 0).sum()))
                    if not self.accumulate:
                        fade = self.rules.VIEW_FADE or 6
                        self.fader.set_alpha(fade)
                        self.trails.blit(self.fader, (0, 0))
                    self.draw_lines()
                self.screen.blit(self.trails, (0, 0))
                if self.dots:
                    self.draw_dots()
                if self.show_hud:
                    self.draw_hud()
                if self.typing is not None:
                    self.draw_typing()
                pygame.display.flip()
                clock.tick(self.rules.FPS)
        finally:
            if self.audio:
                self.audio.close()
            pygame.quit()


def play(rules_path, seed_text, at=0.0, mute=False):
    Player(rules_path, seed_text, at, mute).run()

