// Package devicehub serves the device hub protocol T3 Code's Device panel speaks (Expo's device hub with serve-sim's
// routes), on 127.0.0.1, for the devices this front's caller can see: `frostline _device-hub`, hidden until a released
// T3 Code can add a hub by URL.
//
// It is a front command beside agent-device (cli/agentdevice), not a core verb: it runs where T3 Code's server runs and
// reaches devices through the front's own call path (the core on this machine, or serve through --context), so the
// core's scope, serve's token scope, audit and revoke apply to every call it makes. Nothing new listens on the box.
//
// Each watched device has one `live` session (service/verbs/input/live.go), shared by every viewer and ended 30 s after
// the last one goes, or when live ends (it was stopped, the device's session changed, or a read failed). live outlasts
// `device home`, `device lock` and a display that stops drawing, and says so with a screen record: the hub then replaces
// the held frame with a plain one that says why no picture comes (screen.go), so a viewer who joins during a lock never
// gets the picture from before it. Its JPEG frames go out as serve-sim's stream.mjpeg parts and as stream.avcc seed messages (kind 4),
// which T3 Code's player paints as pictures while no H.264 has been decoded. Touches, keys, Home and rotation come in on
// the helper WebSocket and become live's own stdin lines, or `device home --for 2` (a Frostline device runs one app and
// has no home screen, so Home sends it to the background and brings it back) and `device rotate`.
//
// A person driving a device from the panel holds it, as the live canvas does (drive.go): the panel's first input runs
// `device hold --if-free` under the panel's own owner id, input renews it, and the socket's close or a minute without input
// gives it back. An agent's calls on the device then fail with person-driving, and every live line the panel sends names its
// owner, so it lands only while that hold stands. A panel never takes a device another person holds: its input is dropped.
//
// The guards, in the order a request meets them:
//   - the listener is 127.0.0.1 only, at most 16 connections, each admitted by agentdevice.KernelAdmission before its
//     first byte and again on every request: a process of this account, outside every device, not NoNewPrivs. That
//     check runs on Linux only: elsewhere (a Mac running T3 Code with --context) any local process is let in, the token
//     is the only guard, and a token on a client's command line is not caught; the hub says so when it starts;
//   - Host must be the hub's own 127.0.0.1:PORT (DNS rebinding), OPTIONS is refused and no CORS header is ever sent;
//   - Origin, when present, must be the hub's own origin: T3 Code's proxy rewrites the browser's to that;
//   - every route but /readyz needs the hub's token as Authorization: Bearer, compared in constant time;
//     a token in the query is refused;
//   - Sec-Fetch-* headers are tolerated, unlike agent-device, because T3 Code's proxy forwards the browser's: the
//     admission, the token, the Host check and the Origin check carry the weight.
//
// The token is 256 bits, minted once into $XDG_CONFIG_HOME/frostline/device-hub/token (0600 in a 0700 folder) so T3
// Code's saved setting outlives a restart; --new-token replaces it. It is never printed. A client found with the token on
// its command line ends the hub and the token file is removed, so the next start makes a new one.
//
// The port is a fixed 17380, so the URL saved in T3 Code outlives a restart. On a box others log in to (a team box, or
// more than one account people log in to: SharedBox), another account could listen on that port while the hub is down
// and catch the token and what is typed, so the hub starts there only on a port --port names. T3 Code does not yet ask
// the hub to prove it holds the token before sending it; that comes with the upstream change, before the hub is public.
package devicehub
