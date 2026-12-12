"""Turning the simulation into SuperCollider commands, live or offline.

AudioMapper diffs the world's voices each frame into /s_new, /n_set and
(delayed) gate-off messages. LiveAudio sends them, timestamped, to a server
started through sclang; render() writes them into a score for scsynth's
non-realtime mode, so a render is exactly what you heard.
"""
import os
import shutil
import socket
import struct
import subprocess
import threading
import time

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUILD = os.path.join(ROOT, "build")
DEFS_DIR = os.path.join(BUILD, "synthdefs")
SC_APP = "/Applications/SuperCollider.app/Contents"
SCLANG = os.environ.get("JESSA_SCLANG", os.path.join(SC_APP, "MacOS", "sclang"))
SCSYNTH = os.environ.get("JESSA_SCSYNTH", os.path.join(SC_APP, "Resources", "scsynth"))
SERVER_PORT = 57140
NTP_EPOCH = 2208988800

VOICE_GROUP = 1000
FX_NODE = 999
VOICE_BUS = 16


# ----------------------------------------------------------------------------
# Minimal OSC encoding (own timetags, so the same code serves NRT scores)
# ----------------------------------------------------------------------------
def _str(s):
    b = s.encode() + b"\0"
    return b + b"\0" * (-len(b) % 4)


def osc_message(address, *args):
    tags, data = ",", b""
    for a in args:
        if isinstance(a, (bool, int, np.integer)):
            tags += "i"
            data += struct.pack(">i", int(a))
        elif isinstance(a, (float, np.floating)):
            tags += "f"
            data += struct.pack(">f", float(a))
        else:
            tags += "s"
            data += _str(str(a))
    return _str(address) + _str(tags) + data


def osc_bundle(seconds, messages):
    """seconds: NTP-epoch seconds for live use, or score time for NRT. None = immediately."""
    tt = 1 if seconds is None else int(seconds * 2**32)
    out = b"#bundle\0" + struct.pack(">Q", tt)
    for m in messages:
        if isinstance(m, tuple):
            m = osc_message(*m)
        out += struct.pack(">i", len(m)) + m
    return out


def osc_decode(data):
    """Just enough decoding for sclang's replies: address and int/float/string args."""
    def rstr(i):
        j = data.index(b"\0", i)
        return data[i:j].decode(), j + 1 + (-(j + 1 - i) % 4)
    addr, i = rstr(0)
    tags, i = rstr(i)
    args = []
    for t in tags[1:]:
        if t == "i":
            args.append(struct.unpack(">i", data[i:i + 4])[0]); i += 4
        elif t == "f":
            args.append(struct.unpack(">f", data[i:i + 4])[0]); i += 4
        elif t == "s":
            s, i = rstr(i); args.append(s)
    return addr, args


# ----------------------------------------------------------------------------
# World -> commands
# ----------------------------------------------------------------------------
def setup_commands():
    return [("/g_new", VOICE_GROUP, 0, 0), ("/s_new", "jessa_fx", FX_NODE, 3, VOICE_GROUP, "in", VOICE_BUS)]


class AudioMapper:
    def __init__(self):
        self.nodes = {}  # voice slot -> (node id, note index)
        self.next_id = 2000

    def reset(self):
        """Forget all nodes (call after freeing the voice group)."""
        self.nodes = {}

    def frame(self, world):
        """Returns (messages now, [(delay seconds, message)])."""
        r = world.rules
        m = r.module
        now, later = [], []
        notes = np.nonzero(world.voice >= 0)[0]
        current = {int(world.voice[i]): int(i) for i in notes}

        for slot, (nid, note) in list(self.nodes.items()):
            if current.get(slot) != note:  # released: hold last settings, then let go
                later.append((m.RELEASE_HOLD, ("/n_set", nid, "gate", 0)))
                del self.nodes[slot]

        if len(notes):
            p = r.pitch[notes]
            vol = world.vol[notes]
            hz = np.broadcast_to(m.note_hz(p), p.shape)
            pan, gain = m.spatial(world.pos[notes])
            amp = m.loudness(vol, p) * gain
            a, b, c = m.timbre(world.gs[notes], vol, p, world.speed[notes] / m.MAX_SPEED)
            a, b, c = (np.broadcast_to(x, p.shape) for x in (a, b, c))
            for k, i in enumerate(notes):
                slot = int(world.voice[i])
                ctl = ["hz", hz[k], "amp", amp[k], "a", a[k], "b", b[k], "c", c[k], "pan", pan[k],
                       "lag", float(m.PARAM_SMOOTHING)]
                if slot in self.nodes:
                    now.append(("/n_set", self.nodes[slot][0], *ctl))
                else:
                    nid = self.next_id
                    self.next_id += 1
                    self.nodes[slot] = (nid, int(i))
                    now.append(("/s_new", "jessa_voice", nid, 0, VOICE_GROUP, "out", VOICE_BUS,
                                "attack", float(m.ATTACK), "release", float(m.RELEASE_FADE), *ctl))
        return now, later


# ----------------------------------------------------------------------------
# Live
# ----------------------------------------------------------------------------
class LiveAudio:
    LATENCY = 0.12

    def __init__(self, log=print):
        self.log = log
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.reply_port = self.sock.getsockname()[1]
        self.server = ("127.0.0.1", SERVER_PORT)
        self.mapper = AudioMapper()
        self.anchor = None
        self.last_tt = 0.0
        self.lang_port = None
        self.reload_result = None  # (ok, message) once sclang answers
        self.proc = None
        self.sock.sendto(osc_message("/quit"), self.server)  # an orphaned server from a crash
        time.sleep(0.2)
        self._start_sclang()
        threading.Thread(target=self._listen, daemon=True).start()
        self.send_now(setup_commands())

    def _start_sclang(self):
        if not os.path.exists(SCLANG):
            raise RuntimeError(f"sclang not found at {SCLANG} (set JESSA_SCLANG)")
        os.makedirs(BUILD, exist_ok=True)
        self.log_file = open(os.path.join(BUILD, "sclang.log"), "w")
        self.proc = subprocess.Popen(
            [SCLANG, os.path.join(ROOT, "sc", "boot.scd"), str(SERVER_PORT)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1,
        )
        ready = threading.Event()
        self._startup = {"status": None}

        def watch():
            for line in self.proc.stdout:
                self.log_file.write(line)
                self.log_file.flush()
                if not ready.is_set():
                    if line.startswith("JESSA READY"):
                        self._startup["status"] = line.split()
                        ready.set()
                    elif line.startswith("JESSA FAILED") or "could not initialize audio" in line:
                        self._startup["status"] = ["FAILED", line.strip()]
                        ready.set()
            ready.set()  # sclang exited

        threading.Thread(target=watch, daemon=True).start()
        if not ready.wait(45) or not self._startup["status"] or self._startup["status"][0] != "JESSA":
            why = self._startup["status"][1] if self._startup["status"] else "no answer"
            self.proc.kill()
            raise RuntimeError(f"SuperCollider didn't start ({why}); see build/sclang.log")
        parts = self._startup["status"]
        self.lang_port = int(parts[2])
        status = " ".join(parts[3:])
        if status != "ok":
            self.log(f"synth.scd: {status} (see build/sclang.log)")

    def _listen(self):
        while True:
            try:
                data, _ = self.sock.recvfrom(65536)
                addr, args = osc_decode(data)
            except Exception:
                continue
            if addr == "/jessa/reloaded":
                self.reload_result = (bool(args[0]), str(args[1]))

    def send_now(self, messages):
        if messages:
            self.sock.sendto(osc_bundle(None, messages), self.server)

    def reload_synth(self):
        self.reload_result = None
        self.sock.sendto(osc_message("/jessa/reload", self.reply_port), ("127.0.0.1", self.lang_port))

    def restart_fx(self):
        self.send_now([("/n_free", FX_NODE)] + setup_commands()[1:])

    def silence(self):
        """Stop every voice (pause, skip, restart), after any frames already queued."""
        t = max(self.last_tt, NTP_EPOCH + time.time())
        self.sock.sendto(osc_bundle(t, [("/g_freeAll", VOICE_GROUP)]), self.server)
        self.mapper.reset()
        self.anchor = None

    def frame(self, world):
        fps = world.rules.FPS
        wall = time.time()
        if self.anchor is None or self.anchor + world.frame / fps < wall + 0.02:
            self.anchor = wall - world.frame / fps  # (re)start the clock, or catch up after a stall
        t = NTP_EPOCH + self.anchor + world.frame / fps + self.LATENCY
        now, later = self.mapper.frame(world)
        self.last_tt = t
        packets = [osc_bundle(t, now)] if now else []
        for delay, msg in later:  # /error -1: the node may already be gone, don't complain
            packets.append(osc_bundle(t + delay, [("/error", -1), msg]))
        for p in packets:
            self.sock.sendto(p, self.server)

    def close(self):
        try:
            self.silence()
            time.sleep(self.LATENCY + 0.05)
            if self.lang_port:
                self.sock.sendto(osc_message("/jessa/quit"), ("127.0.0.1", self.lang_port))
            time.sleep(0.3)
            self.sock.sendto(osc_message("/quit"), self.server)
        finally:
            if self.proc:
                try:
                    self.proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    self.proc.kill()


# ----------------------------------------------------------------------------
# Offline
# ----------------------------------------------------------------------------
def write_synthdefs():
    os.makedirs(DEFS_DIR, exist_ok=True)
    out = subprocess.run([SCLANG, os.path.join(ROOT, "sc", "writedefs.scd")],
                         capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL)
    if "JESSA DEFS OK" not in out.stdout:
        raise RuntimeError("couldn't compile synth.scd:\n" + out.stdout[-2000:])


def render(world, seconds, out_path, mp3=False, tail=6.0, progress=None):
    """Render `seconds` of `world` (from where it is now) to a WAV (and optionally MP3)."""
    write_synthdefs()
    fps = world.rules.FPS
    mapper = AudioMapper()
    timed = [(0.0, [("/d_loadDir", DEFS_DIR)]), (0.0, setup_commands())]
    frames = int(round(seconds * fps))
    for k in range(frames):
        world.step()
        t = k / fps
        now, later = mapper.frame(world)
        if now:
            timed.append((t, now))
        for delay, msg in later:
            timed.append((t + delay, [msg]))
        if progress and k % fps == 0:
            progress(k / frames)
    end = frames / fps
    timed.append((end, [("/n_set", VOICE_GROUP, "gate", 0)]))
    timed.append((end + tail, [("/g_freeAll", 0), ("/c_set", 0, 0)]))  # scsynth crashes on exit with GVerb running
    timed.sort(key=lambda x: x[0])  # stable: keeps per-time order

    os.makedirs(BUILD, exist_ok=True)
    score = os.path.join(BUILD, "render.osc")
    with open(score, "wb") as f:
        for t, msgs in timed:
            b = osc_bundle(t, msgs)
            f.write(struct.pack(">i", len(b)) + b)
    wav = out_path if out_path.endswith(".wav") else os.path.splitext(out_path)[0] + ".wav"
    res = subprocess.run([SCSYNTH, "-N", score, "_", wav, "48000", "WAV", "int16", "-o", "2", "-i", "0"],
                         capture_output=True, text=True)
    if res.returncode != 0 or not os.path.exists(wav):
        raise RuntimeError("scsynth render failed:\n" + res.stdout[-2000:] + res.stderr[-2000:])
    if mp3:
        return _compress(wav)
    return wav


def _compress(wav):
    """MP3 via ffmpeg+lame if available, otherwise AAC (.m4a) via macOS afconvert."""
    base = os.path.splitext(wav)[0]
    if shutil.which("ffmpeg"):
        encoders = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True).stdout
        if "libmp3lame" in encoders:
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", wav, "-codec:a", "libmp3lame",
                            "-q:a", "2", base + ".mp3"], check=True)
            os.remove(wav)
            return base + ".mp3"
    if shutil.which("afconvert"):
        subprocess.run(["afconvert", "-f", "m4af", "-d", "aac", "-b", "256000", wav, base + ".m4a"], check=True)
        os.remove(wav)
        return base + ".m4a"
    raise RuntimeError(f"no MP3/AAC encoder found; the WAV is at {wav}")
