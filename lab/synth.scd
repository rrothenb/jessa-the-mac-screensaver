// synth.scd: the sound. Save it while `./jessa play` is running and it reloads
// (new notes use the new synth right away; the reverb is restarted).
//
// jessa_voice is Sound.c's FM synth, unchanged:
//   sin(t + a*sin(t + b*c*sin(5t)) + b*sin(2t + a*c*sin(4t)) + c*sin(3t + a*b*sin(3t)))
// a, b, c are computed per note by timbre() in rules.py; amp by loudness(), pan by spatial().
// Python sends: hz, amp, a, b, c, pan, lag (smoothing), attack, release, gate.

SynthDef(\jessa_voice, { |out = 16, hz = 100, amp = 0, a = 0, b = 0, c = 0, pan = 0,
                          lag = 0, attack = 0.01, release = 0.003, gate = 1|
    var sig, env;
    a = Lag.kr(a, lag); b = Lag.kr(b, lag); c = Lag.kr(c, lag);
    amp = Lag.kr(amp, lag); pan = Lag.kr(pan, lag);
    sig = SinOsc.ar(hz,
        (a * SinOsc.ar(hz, b * c * SinOsc.ar(hz * 5)))
        + (b * SinOsc.ar(hz * 2, a * c * SinOsc.ar(hz * 4)))
        + (c * SinOsc.ar(hz * 3, a * b * SinOsc.ar(hz * 3)))
    );
    env = EnvGen.kr(Env.asr(attack, 1, release, 0), gate, doneAction: Done.freeSelf);
    Out.ar(out, Pan2.ar(sig * amp * env, pan));
}).add.writeDefFile(~defsDir);

// Everything from the voices arrives on bus 16. The original used OpenAL's
// "cathedral" reverb at full send; this is GVerb standing in for it.
SynthDef(\jessa_fx, { |in = 16, out = 0, wet = 0.4, room = 150, revtime = 6, damping = 0.4|
    var dry = In.ar(in, 2);
    var rev = GVerb.ar(dry.sum * 0.5, room, revtime, damping, 0.5, 15, 0, 0.5, 0.6, 300);
    // OpenAL hard-clipped when the mix got loud; a limiter is gentler.
    Out.ar(out, Limiter.ar(dry + (rev * wet), 0.95, 0.01));
}).add.writeDefFile(~defsDir);
