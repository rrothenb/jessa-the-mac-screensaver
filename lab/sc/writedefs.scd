// Used by `./jessa render`: compile synth.scd into build/synthdefs, then exit.
(
var root = thisProcess.nowExecutingPath.dirname.dirname;
var fn;
~defsDir = root +/+ "build" +/+ "synthdefs";
File.mkdir(~defsDir);
fn = thisProcess.interpreter.compileFile(root +/+ "synth.scd");
if (fn.isNil) { "JESSA DEFS ERROR".postln; 1.exit } { fn.value; "JESSA DEFS OK".postln; 0.exit };
)
