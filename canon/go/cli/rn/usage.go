package rn

// Usage is `frostline help rn`: the front prints it, on a box and through a context.
const Usage = `Run a React Native or Expo development build on a device, against the Metro that runs on this machine.
Frostline starts no Metro and no backend: start them first, then run this where they run (your laptop, after frostline login).
It carries Metro, and each --forward port, to the device and returns once the app is ready.

usage: frostline rn up [APP] [--port PORT] [--forward PORT]... [--wait-for LABEL]   leave it running
       frostline rn up --attach | rn down | rn status
       frostline rn reload [--expect LABEL] [--settle S]
       frostline rn push ... | rn adapter

  --port PORT      Metro's port on this machine's 127.0.0.1 (default 8081)
  --forward PORT   a backend on this machine's 127.0.0.1 the app calls; the app uses the device address rn up prints
                   (frostline forward address prints it before you start anything). Repeat it, up to 7 times.
  --wait-for LABEL return once LABEL is on screen

A failed launch leaves its run folder (logs and answer): rn status names it, and the answer's "run" and "forward_log" fields too.

example: frostline rn up MyApp --port 8081 --forward 3000 --wait-for Home`
