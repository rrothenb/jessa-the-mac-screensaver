// Started by `./jessa play`. Boots a private server and reloads synth.scd on request.
(
var root = thisProcess.nowExecutingPath.dirname.dirname;
var synthFile = root +/+ "synth.scd";
var port = (thisProcess.argv[0] ? "57140").asInteger;
var load;
~defsDir = root +/+ "build" +/+ "synthdefs";
File.mkdir(~defsDir);
s = Server(\jessa, NetAddr("127.0.0.1", port));
Server.default = s;
// sample rate: whatever the output device is running at
s.options.numInputBusChannels = 0;   // no microphone permission prompt
s.options.numOutputBusChannels = 2;
s.options.memSize = 65536;
s.options.maxLogins = 4;

load = {
    var fn = thisProcess.interpreter.compileFile(synthFile);
    if (fn.isNil) {
        "syntax error in synth.scd"
    } {
        var err = nil;
        try { fn.value } { |e| err = e.errorString };
        err
    }
};

s.waitForBoot({
    var err = load.value;
    s.sync;
    OSCdef(\jessaReload, { |msg|
        var replyPort = msg[1];
        fork {
            var err = load.value;
            s.sync;
            NetAddr("127.0.0.1", replyPort).sendMsg('/jessa/reloaded', err.isNil.asInteger, err ? "ok");
        };
    }, '/jessa/reload');
    OSCdef(\jessaQuit, { fork { s.quit; 1.wait; 0.exit } }, '/jessa/quit');
    ("JESSA READY " ++ NetAddr.langPort ++ " " ++ (err ? "ok")).postln;
}, 30, { "JESSA FAILED server did not boot".postln; 1.exit });
)
