// Package agentdevice is `frostline agent-device`: a loopback listener on the caller's machine that speaks the open
// agent-device daemon protocol (rpcProtocolVersion 3, as callstack/agent-device defines it; an independent implementation, not
// affiliated with Callstack), so an unmodified agent-device client (CLI, MCP, or a skill written for hosted simulators) drives
// one Frostline device.
//
// Design: a private note, security read SEC-agent-device.md. Each request is translated into the ordinary
// verbs (up, status, app list, look, tap, type, swipe, key, and device for its settings) through the same caller the front uses for any call: the core on
// this machine, or serve through the context chosen at launch, so serve's token scope, device pin, audit and revoke apply
// unchanged and serve gains nothing. What this package adds is the listener and its own guards:
//
//   - it binds the literal 127.0.0.1 on a kernel-chosen port, never SO_REUSEPORT, and every URL it writes says 127.0.0.1;
//   - every accepted connection is admitted the way the core admits a caller (api/local.Admission): the peer socket is found
//     by its exact 4-tuple (sock_diag, rn.PeerSocket), and its uid, the cgroup it was made in and every process holding it
//     must pass; a process of a device or of its conditions keeper, a NoNewPrivs process or a peer the kernel cannot name is refused before a byte is
//     read. On a box this admission, not the secret, is the boundary against apps under test;
//   - a 256-bit secret made per launch is required on every route; it lives in memory, in the child's environment (the
//     `-- CMD` form) or in one 0600 file under $XDG_RUNTIME_DIR, never on stdout or a command line, and a peer whose command
//     line carries it is refused and the adapter exits so the leaked secret dies;
//   - requests from a browser (Origin, Sec-Fetch-*), with another Host, chunked, oversized or unauthenticated are refused
//     before their body is read;
//   - screenshots and copies of the app's log are kept in memory, one-shot, and no request names a path on this machine.
//
// It serves health, devices, capabilities, open, close, snapshot, press/click, fill, type, scroll, back, screenshot, wait,
// find, is, get, alert, longpress, swipe, focus, home, appstate, shake, orientation, clipboard, keyboard, settings, logs, network, record and the
// lease calls; every other command, and every flag a command does not read that asks for something, answers UNSUPPORTED_OPERATION and
// runs nothing. open takes a link too (a scheme and ://, never file:), which iOS hands to the app that claims it.
// record runs the front's own record command, since a call carries no folder: it writes into a folder of the adapter's, which goes
// at stop or with the launch, and the recorder ends with this process.
// The adapter stops nothing but the Safari that a web link of the same session started, when that session opens an app again. A secure field (the core's row: role field, the secure field label) gets its text
// as a secret on the type verb's stdin, never in an argument. Text goes as plain only into a field the session's own frame
// shows is plain; any other target is read from the screen, and a secure field on it makes the text a secret (focus).
package agentdevice
