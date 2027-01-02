package agentdevice

import (
	"context"
	"encoding/json"
	"errors"
	"math"
	"sort"
	"strconv"
	"strings"
	"sync"
	"time"
	"unicode/utf8"

	"frostline/domain/lazyre"
	"frostline/domain/observe"
)

// supported is every command slice 1 serves; any other command (and every method but agent_device.command and the lease
// calls) is refused with UNSUPPORTED_OPERATION before anything runs. capabilities and the refusal tests read this list.
var supported = []string{"devices", "capabilities", "open", "close", "snapshot", "press", "click", "fill", "type", "scroll", "back",
	"screenshot", "wait", "find", "is", "get", "alert", "longpress", "swipe", "focus", "home", "shake", "orientation", "clipboard", "keyboard",
	"appstate", "settings", "logs", "network", "record"}

func supportedList() string { return strings.Join(supported, ", ") }

// refusedMethods are methods a reference daemon serves that hand a client a path or a build on this machine: refused by
// name, so a future default never serves them.
var refusedMethods = map[string]bool{
	"agent_device.install_from_source":        true,
	"agent-device.install_from_source":        true,
	"agent_device.release_materialized_paths": true,
	"agent-device.release_materialized_paths": true,
}

type handler func(ctx context.Context, a *Adapter, s *session, p *commandParams) (any, error)

func handlerFor(command string) handler {
	switch command {
	case "devices":
		return cmdDevices
	case "capabilities":
		return cmdCapabilities
	case "open":
		return cmdOpen
	case "close":
		return cmdClose
	case "snapshot":
		return cmdSnapshot
	case "press", "click":
		return cmdPress
	case "fill":
		return cmdFill
	case "type":
		return cmdType
	case "scroll":
		return cmdScroll
	case "back":
		return cmdBack
	case "screenshot":
		return cmdScreenshot
	case "wait":
		return cmdWait
	case "find":
		return cmdFind
	case "is":
		return cmdIs
	case "get":
		return cmdGet
	case "alert":
		return cmdAlert
	case "longpress":
		return cmdLongpress
	case "swipe":
		return cmdSwipe
	case "focus":
		return cmdFocus
	case "home":
		return cmdHome
	case "shake":
		return cmdShake
	case "orientation":
		return cmdOrientation
	case "clipboard":
		return cmdClipboard
	case "keyboard":
		return cmdKeyboard
	case "appstate":
		return cmdAppstate
	case "settings":
		return cmdSettings
	case "logs":
		return cmdLogs
	case "network":
		return cmdNetwork
	case "record":
		return cmdRecord
	}
	return nil
}

// session is what the adapter keeps for one client session name: the app it opened and the last frame it read (the full
// node list, for a settle diff, and its generation, which a bare ref is pinned to).
type session struct {
	appName    string
	bundleID   string
	lease      string
	browser    string // the core's session of the Safari that a link of this session started
	nodes      []node
	logFrom    logPlace // where the last logs clear was
	viewport   [2]float64
	generation uint64
	focus      focus // what the last tap focused, as far as the session's own frame shows it
	away       bool  // home sent the app to the background
}

// focus is what the adapter knows of the focused field. Only a tap on a plain field of the session's own frame makes it
// plain; open, scroll, back, a tap the frame cannot place and a typed line break or tab make it unknown, and so does every
// input while it is out (one that fails may still have landed). Text typed with an unknown focus goes as a secret when the
// screen holds any secure field (focus can move without a tap: a keyboard's Next key, a login screen that focuses its
// password field). An app that moves focus by itself after a tap on a plain field is not seen: rows carry no focus.
type focus uint8

const (
	focusUnknown focus = iota
	focusPlain
	focusSecure
)

// Adapter answers agent-device requests with Frostline verbs on one device. Commands run one at a time.
type Adapter struct {
	core      Core
	artifacts *artifactStore
	front     Front // nil: this launch records nothing
	take      *take // the recording that runs
	now       func() time.Time
	fatal     func(error)
	sessions  map[string]*session
	leases    map[string]*lease
	device    string
	owner     string // this process, as a recorder is told of it; "" through a context
	mu        sync.Mutex
}

// NewAdapter serves device through core. fatal is called once a Core error says the launch must end.
func NewAdapter(core Core, device string, now func() time.Time, fatal func(error)) *Adapter {
	if now == nil {
		now = time.Now
	}
	return &Adapter{core: core, device: device, now: now, fatal: fatal, artifacts: newArtifactStore(now),
		sessions: map[string]*session{}, leases: map[string]*lease{}}
}

// command runs one agent_device.command.
func (a *Adapter) command(ctx context.Context, p *commandParams, leaseID string) (any, error) {
	run := handlerFor(p.Command)
	if run == nil {
		return nil, unsupported("the command " + strconv.Quote(clip(p.Command, 40)))
	}
	// devices filters by platform itself (an Android listing is empty); every other command refuses one.
	if refused := a.targetRefusal(p.Flags, p.Command != "devices"); refused != nil {
		return nil, refused
	}
	if refused := flagRefusal(p.Command, p.Flags); refused != nil {
		return nil, refused
	}
	a.mu.Lock()
	defer a.mu.Unlock()
	was := a.sessions[p.Session]
	s := was
	if s == nil {
		s = &session{}
	}
	if err := a.checkLease(s, leaseID); err != nil {
		return nil, err
	}
	data, err := run(ctx, a, s, p)
	if errors.Is(err, ErrFatal) {
		a.endLeases()
		if a.fatal != nil {
			a.fatal(err)
		}
		return nil, &rpcError{Code: codeUnauthorized, Message: "the box no longer accepts this caller; frostline agent-device stopped"}
	}
	if err != nil {
		return nil, err
	}
	switch {
	case p.Command == "close":
		delete(a.sessions, p.Session)
	case a.sessions[p.Session] == was: // a wait lets other commands run: one that closed or opened this session has the last word
		a.sessions[p.Session] = s
	}
	return data, nil
}

// call runs one verb and returns its JSON output; a failed verb is COMMAND_FAILED with the verb's own message. A stale ref
// is ref_frame_expired, returned with the core's reply, which holds the frame it published instead.
func (a *Adapter) call(ctx context.Context, verb string, args any) ([]byte, error) {
	return a.callWith(ctx, verb, args, nil)
}

// callWith is call with stdin as the verb's standard input.
func (a *Adapter) callWith(ctx context.Context, verb string, args any, stdin []byte) ([]byte, error) {
	raw, err := json.Marshal(args)
	if err != nil {
		return nil, err
	}
	reply, err := a.core.Call(ctx, verb, raw, stdin)
	if err != nil {
		return nil, err
	}
	if reply.Code != 0 {
		f := failureOf(reply)
		if f.Error == "stale-ref" { // the reply carries the screen as it is now, in the frame the core just published
			return reply.JSON, &rpcError{Code: codeInvalidArgs, Message: "the ref belongs to an older snapshot", Reason: "ref_frame_expired",
				Hint: "take a new snapshot and use its refs"}
		}
		return nil, &rpcError{Code: codeFailed, Message: f.Message, Hint: f.hint()}
	}
	return reply.JSON, nil
}

// clientFlags are flags a client sends about itself and its connection with any command: none changes what a command
// does here. The target and device-spec flags among them were checked by targetRefusal, which refused any naming another
// device, platform or spec.
var clientFlags = flagSet("daemonBaseUrl", "daemonAuthToken", "daemonTransport", "daemonServerMode", "remoteConfig", "config",
	"stateDir", "verbose", "json", "help", "version", "cost", "responseLevel", "mcpStructured", "tenant", "sessionIsolation", "runId",
	"leaseId", "ttlMs", "session", "sessionLock", "noRecord", "platform", "target", "device", "udid", "serial", "leaseBackend",
	"backend", "osVersion", "imageTag", "deviceMode", "deviceBaseline", "deviceNeeds", "physical")

// commandFlags are the flags each command reads. settleQuietMs and timeoutMs are taken and change no wait: the core's tap and
// type settle the screen themselves, within their own deadline, before they answer.
var commandFlags = map[string]map[string]bool{
	"open":      flagSet("relaunch", "timeoutMs"),
	"snapshot":  flagSet("snapshotInteractiveOnly"),
	"press":     flagSet("doubleTap", "holdMs", "count", "settle", "settleQuietMs", "timeoutMs"),
	"click":     flagSet("doubleTap", "holdMs", "count", "settle", "settleQuietMs", "timeoutMs"),
	"fill":      flagSet("settle", "settleQuietMs", "timeoutMs"),
	"scroll":    flagSet("pixels", "settle", "settleQuietMs", "timeoutMs"),
	"back":      flagSet("settle", "settleQuietMs", "timeoutMs"),
	"wait":      flagSet("timeoutMs"),
	"find":      flagSet("findFirst", "findLast", "settle", "settleQuietMs", "timeoutMs"),
	"alert":     flagSet("label", "timeoutMs"),
	"longpress": flagSet("settle", "settleQuietMs", "timeoutMs"),
	"logs":      flagSet("restart"),
	"network":   flagSet("networkInclude"),
	"record":    flagSet("fps", "hideTouches"),
	"swipe":     flagSet("count", "pauseMs", "pattern", "settle", "settleQuietMs", "timeoutMs"),
}

func flagSet(names ...string) map[string]bool {
	set := make(map[string]bool, len(names))
	for _, name := range names {
		set[name] = true
	}
	return set
}

// flagRefusal refuses, before anything runs, every flag that is set and that the command does not read: a client asking for
// a double tap, a scoped snapshot or a cleared app is told so, never served something else.
func flagRefusal(command string, flags map[string]json.RawMessage) *rpcError {
	var refused []string
	for name, value := range flags {
		if !clientFlags[name] && !commandFlags[command][name] && flagIsSet(value) {
			refused = append(refused, name)
		}
	}
	if len(refused) == 0 {
		return nil
	}
	sort.Strings(refused)
	for i := range refused {
		refused[i] = clip(refused[i], 40)
	}
	if len(refused) > 8 {
		refused = refused[:8]
	}
	return &rpcError{Code: codeUnsupported, Reason: "flag_unsupported", Keys: refused,
		Message: "frostline agent-device does not serve " + strings.Join(refused, ", ") + " on " + command,
		Hint:    "drop the flag; agent-device capabilities lists the commands served"}
}

// flagIsSet reports whether a flag's value asks for anything: false, 0, "", null and empty lists ask for nothing.
func flagIsSet(value json.RawMessage) bool {
	switch strings.TrimSpace(string(value)) {
	case "", "null", "false", "0", `""`, "[]", "{}":
		return false
	}
	return true
}

func flagBool(p *commandParams, name string) bool {
	var v bool
	return json.Unmarshal(p.Flags[name], &v) == nil && v
}

func flagString(p *commandParams, name string) string {
	var v string
	_ = json.Unmarshal(p.Flags[name], &v)
	return v
}

// flagNumber is a numeric flag; given reports whether it is set, ok whether it is a number.
func flagNumber(p *commandParams, name string) (v float64, given, ok bool) {
	raw, given := p.Flags[name]
	if !given || !flagIsSet(raw) {
		return 0, false, true
	}
	return v, true, json.Unmarshal(raw, &v) == nil && !math.IsNaN(v) && !math.IsInf(v, 0)
}

// statusReply is the part of `status` the adapter reads.
type statusReply struct {
	DeviceType *struct {
		Name   string    `json:"name"`
		Points []float64 `json:"points"`
	} `json:"device_type"`
	Screen *struct {
		Points []float64 `json:"points"`
	} `json:"screen"`
	App *struct {
		Display  string `json:"display"`
		BundleID string `json:"bundle_id"`
	} `json:"app"`
	Session string `json:"session"`
	State   string `json:"state"`
	Standby bool   `json:"standby"` // an unclaimed warm-pool standby: a copy kept for the next up, not the caller's app yet
}

func (a *Adapter) status(ctx context.Context) (statusReply, error) {
	var st statusReply
	out, err := a.call(ctx, "status", map[string]any{})
	if err != nil {
		return st, err
	}
	_ = json.Unmarshal(out, &st)
	return st, nil
}

// running reports whether the device is up with bundleID as its app.
func (st *statusReply) running(bundleID string) bool {
	return st.App != nil && st.App.BundleID == bundleID && st.up()
}

// up reports whether the device is up with an app (a device that is not up answers state "none" and no app). An unclaimed
// standby is not: its app is not the caller's until an up claims it.
func (st *statusReply) up() bool {
	return st.App != nil && st.State != "" && st.State != "none" && !st.Standby
}

func (st *statusReply) viewport() [2]float64 {
	switch {
	case st.Screen != nil && len(st.Screen.Points) == 2:
		return [2]float64{st.Screen.Points[0], st.Screen.Points[1]}
	case st.DeviceType != nil && len(st.DeviceType.Points) == 2:
		return [2]float64{st.DeviceType.Points[0], st.DeviceType.Points[1]}
	}
	return [2]float64{}
}

func (st *statusReply) model() string {
	if st.DeviceType != nil && st.DeviceType.Name != "" {
		return st.DeviceType.Name
	}
	return "iPhone"
}

func (a *Adapter) descriptor(st *statusReply, booted bool) map[string]any {
	return map[string]any{"platform": "ios", "appleOs": "ios", "id": a.device, "name": a.device, "kind": "simulator", "target": "mobile",
		"model": st.model(), "osVersion": "", "booted": booted}
}

func cmdDevices(ctx context.Context, a *Adapter, _ *session, p *commandParams) (any, error) {
	if platform := flagString(p, "platform"); platform != "" && platform != "ios" && platform != "apple" {
		return map[string]any{"devices": []any{}}, nil
	}
	// A device that is not up answers status with state none, and is listed not booted; a failed status is the failure.
	st, err := a.status(ctx)
	if err != nil {
		return nil, err
	}
	return map[string]any{"devices": []any{a.descriptor(&st, st.up())}}, nil
}

// cmdCapabilities names the device and the commands served, as a reference daemon's capabilities does.
func cmdCapabilities(ctx context.Context, a *Adapter, _ *session, _ *commandParams) (any, error) {
	st, err := a.status(ctx)
	if err != nil {
		return nil, err
	}
	return map[string]any{"device": a.descriptor(&st, st.up()), "availableCommands": append([]string(nil), supported...)}, nil
}

// appNamePattern is an app name `open` accepts: a catalog name, display name or bundle id, never a path, URL or option.
var appNamePattern = lazyre.New(`^[A-Za-z0-9][A-Za-z0-9 ._-]{0,127}$`)

// bundleIDPattern is the bundle id passed to `up`.
var bundleIDPattern = lazyre.New(`^[A-Za-z0-9][A-Za-z0-9.-]{0,254}$`)

// openName checks an `open` positional before anything runs: a path, URL, `..` or option-like word is refused.
func openName(positionals []string) (string, *rpcError) {
	if len(positionals) != 1 {
		return "", invalid("open takes one app name from `frostline app list`, a link, or both", "invalid_app")
	}
	name := positionals[0]
	if !appNamePattern.MatchString(name) || strings.Contains(name, "..") || strings.HasSuffix(name, ".app") {
		return "", invalid("open takes an installed app's name or bundle id, or a link such as myapp://cart; never a path, a file: link or an option", "invalid_app")
	}
	return name, nil
}

type appEntry struct {
	Name     string `json:"name"`
	Display  string `json:"display"`
	BundleID string `json:"bundle_id"`
}

func cmdOpen(ctx context.Context, a *Adapter, s *session, p *commandParams) (any, error) {
	s.focus = focusUnknown // an up or relaunch that fails may still have changed the screen
	words, url := p.Positionals, ""
	if n := len(words); n > 0 && link(words[n-1]) {
		words, url = words[:n-1], words[n-1]
		if len(words) == 0 {
			if err := a.openLink(ctx, s, url); err != nil {
				return nil, err
			}
			return map[string]any{"session": p.Session, "platform": "ios", "appName": s.appName, "appBundleId": s.bundleID, "message": "Opened: " + url}, nil
		}
	}
	name, refused := openName(words)
	if refused != nil {
		return nil, refused
	}
	out, err := a.call(ctx, "app list", map[string]any{"action": "list"})
	if err != nil {
		return nil, err
	}
	var list struct {
		Apps []appEntry `json:"apps"`
	}
	if json.Unmarshal(out, &list) != nil {
		return nil, &rpcError{Code: codeFailed, Message: "the box's app list could not be read"}
	}
	var found []appEntry
	for _, app := range list.Apps {
		if app.Name == name || app.Display == name || app.BundleID == name {
			found = append(found, app)
		}
	}
	switch {
	case len(found) == 0:
		return nil, &rpcError{Code: codeInvalidArgs, Message: "no installed app is named " + strconv.Quote(name), Reason: "app_not_found",
			Hint: "frostline app list"}
	case len(found) > 1:
		return nil, invalid("more than one installed app matches "+strconv.Quote(name)+"; open it by bundle id", "app_ambiguous")
	case !bundleIDPattern.MatchString(found[0].BundleID):
		return nil, &rpcError{Code: codeFailed, Message: "the installed app has no usable bundle id"}
	}
	app := found[0]
	st, err := a.status(ctx)
	if err != nil {
		return nil, err
	}
	// The device already running this app is opened as it is (the core refuses a second up), or relaunched when asked; any
	// other state goes to up, which starts the device or names what holds it.
	switch running := st.running(app.BundleID); {
	case running && flagBool(p, "relaunch"):
		if _, err = a.call(ctx, "relaunch", map[string]any{}); err != nil { // relaunch --app restages a build; this restarts the app
			return nil, err
		}
		if st, err = a.status(ctx); err != nil {
			return nil, err
		}
	case running && s.away:
		if _, err = a.call(ctx, "device foreground", map[string]any{}); err != nil {
			return nil, err
		}
	case !running:
		if err = a.leaveBrowser(ctx, s, &st); err != nil { //nolint:gocritic // govet refuses the shadow that gocritic asks for
			return nil, err
		}
		if _, err = a.call(ctx, "up", map[string]any{"target": app.BundleID}); err != nil {
			return nil, err
		}
		if st, err = a.status(ctx); err != nil {
			return nil, err
		}
	}
	display := app.Display
	if display == "" {
		display = app.Name
	}
	*s = session{appName: display, bundleID: app.BundleID, viewport: st.viewport(), lease: s.lease}
	data := a.descriptor(&st, true)
	delete(data, "name")
	delete(data, "booted")
	data["session"], data["device"], data["device_udid"] = p.Session, a.device, a.device
	data["appName"], data["appBundleId"], data["message"] = display, app.BundleID, "Opened: "+display
	if url != "" {
		if err := a.openLink(ctx, s, url); err != nil {
			return nil, err
		}
		data["message"] = "Opened: " + url + " with " + display + " up"
	}
	return data, nil
}

func cmdClose(_ context.Context, _ *Adapter, _ *session, p *commandParams) (any, error) {
	// The device stays up: close never calls down. Closing ends this session's refs and lease binding.
	return map[string]any{"session": p.Session, "message": "Session closed"}, nil
}

// lookReply is the part of a look the adapter reads.
type lookReply struct {
	Alert     *observe.SystemAlert `json:"system_alert"`
	Rows      []lookRow            `json:"rows"`
	Labels    []labelRow           `json:"labels"`
	Image     []byte               `json:"image_b64"`
	Gen       uint64               `json:"gen"`
	Width     float64              `json:"w"`
	Height    float64              `json:"h"`
	Total     int                  `json:"rows_total"`
	Skipped   int                  `json:"nodes_skipped"`
	Truncated bool                 `json:"tree_truncated"`
}

// keep makes a screen the session's frame: the one the client's bare refs name from now on.
func (s *session) keep(got *screen) {
	s.nodes, s.generation = got.nodes, got.gen
	if s.viewport == [2]float64{} && got.size[0] > 0 {
		s.viewport = got.size
	}
}

// look reads the whole tree with refs and records it as the session's frame.
func (a *Adapter) look(ctx context.Context, s *session) ([]node, error) {
	got, err := a.read(ctx)
	if err != nil {
		return nil, err
	}
	s.keep(&got)
	return got.nodes, nil
}

func cmdSnapshot(ctx context.Context, a *Adapter, s *session, p *commandParams) (any, error) {
	if len(p.Positionals) > 0 {
		return nil, invalid("snapshot takes no positionals here", "invalid_args")
	}
	nodes, err := a.look(ctx, s)
	if err != nil {
		return nil, err
	}
	if flagBool(p, "snapshotInteractiveOnly") {
		filtered := make([]node, 0, len(nodes))
		for i := range nodes {
			if interactiveKinds[nodes[i].Kind] {
				n := nodes[i]
				n.Index = len(filtered)
				filtered = append(filtered, n)
			}
		}
		nodes = filtered
	}
	return map[string]any{"nodes": nodes, "truncated": false, "appName": s.appName, "appBundleId": s.bundleID, "backend": "frostline",
		"viewport": map[string]float64{"width": s.viewport[0], "height": s.viewport[1]}, "refsGeneration": s.generation,
		"snapshotQuality": map[string]string{"state": "healthy", "backend": "tree"}}, nil
}

// target reads a ref or an x y pair from the front of positionals; rest is what follows it.
type target struct {
	core    any // the tap verb's x: the core ref, or a number
	y       any
	options map[string]any // more of the tap verb's arguments (count, hold_ms)
	node    *node
	ref     string // agent-device spelling, e3; empty for coordinates
	by      string // the selector that named it; empty for a ref or coordinates
	center  [2]float64
	pinned  bool // the client named the ref's generation
}

func (s *session) target(positionals []string) (target, []string, *rpcError) {
	if len(positionals) == 0 {
		return target{}, nil, invalid("name a ref from the last snapshot (@e3) or x y coordinates", "invalid_target")
	}
	if ref, ok := parseRef(positionals[0]); ok {
		coreRef, pinned := ref.coreRef(s.generation)
		if !pinned {
			return target{}, nil, &rpcError{Code: codeInvalidArgs, Message: "take a snapshot before using a bare ref", Reason: "ref_frame_missing",
				Hint: "agent-device snapshot -i"}
		}
		t := target{ref: "e" + strconv.Itoa(ref.index), core: coreRef, pinned: ref.generation != 0}
		if ref.generation != 0 && ref.generation != s.generation {
			return t, positionals[1:], nil // a frame this session does not hold: its eN may be any node
		}
		for i := range s.nodes {
			if s.nodes[i].Ref == t.ref {
				t.node, t.center = &s.nodes[i], s.nodes[i].center
				break
			}
		}
		return t, positionals[1:], nil
	}
	if len(positionals) >= 2 {
		x, xerr := strconv.ParseFloat(positionals[0], 64)
		y, yerr := strconv.ParseFloat(positionals[1], 64)
		if xerr == nil && yerr == nil && inScreen(x) && inScreen(y) {
			return target{core: int(math.Round(x)), y: int(math.Round(y)), center: [2]float64{x, y}}, positionals[2:], nil
		}
	}
	return target{}, nil, invalid("the target must be a ref (@e3, @e3-s4), x y coordinates or a selector (label=\"Log in\")", "invalid_target")
}

// target is a node of a screen just read, as a target.
func (got *screen) target(n *node) target {
	return target{ref: n.Ref, core: "@" + n.Ref + "~s" + strconv.FormatUint(got.gen, 10), node: n, center: n.center}
}

// targetOf reads what to act on from the front of positionals: a ref, x y, a selector, or one text an element must show. It
// leaves the last keep positionals alone.
func (a *Adapter) targetOf(ctx context.Context, s *session, positionals []string, keep int) (target, []string, error) {
	sel, rest, ok, refused := splitSelector(positionals, keep)
	switch {
	case ok:
	case refused != nil:
		return target{}, nil, refused
	case len(positionals) == 1+keep && plainText(positionals[0]):
		sel, rest = selector{raw: positionals[0], alts: [][]term{{{key: "text", text: positionals[0]}}}}, positionals[1:]
	default:
		t, after, bad := s.target(positionals)
		if bad != nil {
			return t, after, bad
		}
		return t, after, nil
	}
	got, err := a.read(ctx)
	if err != nil {
		return target{}, nil, err
	}
	n, refused := got.one(sel.raw, sel.matches(got.nodes), false)
	if refused != nil {
		return target{}, nil, refused
	}
	t := got.target(n)
	t.by = sel.raw
	return t, rest, nil
}

// answer is what every tap says of its target. targetKind is a field the client's own schema requires.
func (t *target) answer(message string) map[string]any {
	data := map[string]any{"targetKind": "point", "x": t.center[0], "y": t.center[1], "message": message}
	switch {
	case t.by != "":
		data["targetKind"], data["selector"], data["ref"] = "selector", t.by, t.ref
	case t.ref != "":
		data["targetKind"], data["ref"] = "ref", t.ref
	}
	return data
}

// plainText reports whether a target is the text an element shows, and not a ref, a number or a selector gone wrong.
func plainText(s string) bool {
	_, ref := parseRef(s)
	return !ref && strings.TrimSpace(s) != "" && !numeric(s) && !strings.ContainsAny(s, "=|@")
}

func inScreen(v float64) bool { return v >= 0 && v <= 10000 && !math.IsNaN(v) }

func (a *Adapter) tap(ctx context.Context, t *target) error {
	args := map[string]any{"x": t.core}
	for k, v := range t.options {
		args[k] = v
	}
	if t.y != nil {
		args["y"] = t.y
	}
	out, err := a.call(ctx, "tap", args)
	var refused *rpcError
	if t.pinned || t.node == nil || !errors.As(err, &refused) || refused.Reason != "ref_frame_expired" {
		return err
	}
	// A bare ref names a node of the client's last snapshot. The core's frame can move on without the client (another
	// input, or a stale tap, whose refusal publishes the screen as it is now). When the frame in the refusal still holds that
	// node as the same row under the same ref, tap it there once: the tap the core would take after a new snapshot.
	var frame lookReply
	if json.Unmarshal(out, &frame) != nil {
		return err
	}
	nodes, gen := mapRows(frame.Rows, false)
	for i := range nodes {
		if nodes[i].Ref == t.ref && sameNode(&nodes[i], t.node) {
			args["x"] = "@" + t.ref + "~s" + strconv.FormatUint(gen, 10)
			_, err = a.call(ctx, "tap", args)
			return err
		}
	}
	return err
}

// sameNode reports whether two frames show the same row: what the core compares before it takes a ref.
func sameNode(a, b *node) bool {
	return a.Ref == b.Ref && a.Label == b.Label && a.Role == b.Role && a.Value == b.Value && a.center == b.center
}

const settleTimeoutMs = 3000

// settled reads the screen after an action and diffs it against the frame before it.
func (a *Adapter) settled(ctx context.Context, s *session, before []node, started time.Time) (map[string]any, error) {
	after, err := a.look(ctx, s)
	if err != nil {
		return nil, err
	}
	d := diffNodes(before, after)
	lines := d.Lines
	for _, t := range d.tail {
		lines = append(lines, diffLine{Kind: "unchanged", Text: "@" + t.Ref + " [" + t.Role + "] " + strconv.Quote(t.Label), Ref: t.Ref})
	}
	diff := map[string]any{"summary": d.Summary, "lines": lines}
	if d.Truncated {
		diff["truncated"] = true
	}
	return map[string]any{"settled": true, "waitedMs": a.now().Sub(started).Milliseconds(), "captures": 1, "quietMs": 0,
		"timeoutMs": settleTimeoutMs, "diff": diff, "refsGeneration": s.generation}, nil
}

func (a *Adapter) withSettle(ctx context.Context, s *session, p *commandParams, data map[string]any, before []node, started time.Time) (any, error) {
	if !flagBool(p, "settle") {
		return data, nil
	}
	settle, err := a.settled(ctx, s, before, started)
	if err != nil {
		return nil, err
	}
	data["settle"] = settle
	return data, nil
}

// maxHoldMs is the longest press --hold-ms served: a minute, as the core's long press plan allows.
const maxHoldMs = 60_000

// pressOptions maps press's flags to the tap verb's: --double-tap is a two-tap series (count 2), --hold-ms the hold. A
// repeated press (--count above 1) is refused: the core's count is a multi-tap series, not separate presses.
func pressOptions(p *commandParams) (map[string]any, *rpcError) {
	options := map[string]any{}
	count, given, ok := flagNumber(p, "count")
	if !ok || given && count != 1 {
		return nil, &rpcError{Code: codeUnsupported, Reason: "flag_unsupported", Keys: []string{"count"},
			Message: "frostline agent-device presses once per command; send the press again to repeat it"}
	}
	hold, holding, ok := flagNumber(p, "holdMs")
	if !ok || holding && (hold < 0 || hold > maxHoldMs || hold != math.Trunc(hold)) {
		return nil, invalid("--hold-ms is a whole number of milliseconds, 0 to 60000", "invalid_args")
	}
	if double := flagBool(p, "doubleTap"); double && holding {
		return nil, invalid("--double-tap and --hold-ms do not go together", "invalid_args")
	} else if double {
		options["count"] = 2
	}
	if holding {
		options["hold_ms"] = int64(hold)
	}
	return options, nil
}

func cmdPress(ctx context.Context, a *Adapter, s *session, p *commandParams) (any, error) {
	options, refused := pressOptions(p)
	if refused != nil {
		return nil, refused
	}
	t, rest, err := a.targetOf(ctx, s, p.Positionals, 0)
	if err != nil {
		return nil, err
	}
	if len(rest) > 0 {
		return nil, invalid(p.Command+" takes one target", "invalid_args")
	}
	t.options = options
	return a.press(ctx, s, p, &t)
}

func (a *Adapter) press(ctx context.Context, s *session, p *commandParams, t *target) (any, error) {
	before, started := s.nodes, a.now()
	s.focus = focusUnknown // a tap that fails may still have landed
	if err := a.tap(ctx, t); err != nil {
		return nil, err
	}
	s.focus = t.focus()
	message := "Tapped"
	if t.ref != "" {
		message += " @" + t.ref
	}
	data := t.answer(message)
	return a.withSettle(ctx, s, p, data, before, started)
}

const maxTypedText = 4096

// typedText is the text words spell; empty is allowed only where it means something (fill clears the field).
func typedText(words []string, empty bool) (string, *rpcError) {
	text := strings.Join(words, " ")
	if text == "" && !empty || len(text) > maxTypedText || !utf8.ValidString(text) {
		return "", invalid("the text must be 1 to 4096 bytes of UTF-8", "invalid_text")
	}
	return text, nil
}

// focus is what a tap on the target focuses: a node of the session's own frame is secure or plain by its row; anything
// else (coordinates, a ref the frame does not hold, a tap on what is not a field) is unknown.
func (t *target) focus() focus {
	switch {
	case t.node == nil:
		return focusUnknown
	case t.node.Password != nil:
		return focusSecure
	case t.node.Editable != nil:
		return focusPlain
	}
	return focusUnknown
}

// secret reports whether text typed now goes as a secret. An unknown focus is read from the screen as it is: a look at its
// fields, kept out of the session's frame so the client's refs keep naming the snapshot it read. Any secure field on screen
// makes it a secret, which costs only the secret's limits (one line of keys a US keyboard has).
func (a *Adapter) secret(ctx context.Context, s *session) (bool, error) {
	if s.focus != focusUnknown {
		return s.focus == focusSecure, nil
	}
	out, err := a.call(ctx, "look", map[string]any{"only": "fields"})
	if err != nil {
		return false, err
	}
	var reply lookReply
	if json.Unmarshal(out, &reply) != nil {
		return false, &rpcError{Code: codeFailed, Message: "the device's screen could not be read"}
	}
	for i := range reply.Rows {
		if secureRow(&reply.Rows[i]) {
			return true, nil
		}
	}
	return false, nil
}

// breakByte reports whether b, typed, can move focus to another field: a line break or a tab.
func breakByte(b byte) bool { return b == '\r' || b == '\n' || b == '\t' }

// runs splits text into its runs of breaks and runs of other text, in order.
func runs(text string) []string {
	var out []string
	start := 0
	for i := 1; i < len(text); i++ {
		if breakByte(text[i]) != breakByte(text[i-1]) {
			out = append(out, text[start:i])
			start = i
		}
	}
	return append(out, text[start:])
}

// typeFocused types text into the focused field, replacing what it holds when replace is set. It goes run by run: a run of
// line breaks or tabs can move focus to another field, so it goes as plain text (it holds nothing secret) and leaves the
// focus unknown, and each run of other text is decided again (secret), so what follows a break is read from the screen.
// The focus is unknown while a call is out: a call that fails may still have typed.
func (a *Adapter) typeFocused(ctx context.Context, s *session, text string, replace bool) error {
	for i, run := range runs(text) {
		was, secure := s.focus, false
		if run != "" && !breakByte(run[0]) {
			var err error
			if secure, err = a.secret(ctx, s); err != nil {
				return err
			}
		}
		s.focus = focusUnknown
		if err := a.typeText(ctx, run, replace && i == 0, secure); err != nil {
			return err
		}
		if run == "" || !breakByte(run[0]) {
			s.focus = was
		}
	}
	return nil
}

// typeText types text into the focused field, replacing what it holds when replace is set. Into a secure field the text goes
// on the verb's stdin (type --secret takes it nowhere else), so it is in no argument, reply or log line and the core neither
// echoes nor journals it; a secret is one line of keys a US keyboard has, which the core checks. Empty text with clear
// empties the field with the keys the core's own clear presses: select all, then delete.
func (a *Adapter) typeText(ctx context.Context, text string, replace, secure bool) error {
	if text == "" {
		for _, chord := range []string{"cmd+a", "backspace"} {
			if _, err := a.call(ctx, "key", map[string]any{"name": chord}); err != nil {
				return err
			}
		}
		return nil
	}
	args := map[string]any{"text": text}
	if replace {
		args["clear"] = true
	}
	if !secure {
		_, err := a.call(ctx, "type", args)
		return err
	}
	if strings.ContainsAny(text, "\r\n") {
		return invalid("a secure field takes one line of text", "invalid_text")
	}
	delete(args, "text") // type --secret with no text reads it from stdin ("-" is refused: it reads as an option)
	args["secret"] = true
	_, err := a.callWith(ctx, "type", args, []byte(text+"\n"))
	return err
}

func cmdFill(ctx context.Context, a *Adapter, s *session, p *commandParams) (any, error) {
	keep := 1 // the text
	if len(p.Positionals) < 2 {
		keep = 0
	}
	t, rest, err := a.targetOf(ctx, s, p.Positionals, keep)
	if err != nil {
		return nil, err
	}
	text, refused := typedText(rest, true)
	if refused != nil {
		return nil, refused
	}
	return a.fill(ctx, s, p, &t, text)
}

func typedWords(what, text string) string {
	return what + " " + strconv.Itoa(utf8.RuneCountInString(text)) + " characters"
}

func (a *Adapter) fill(ctx context.Context, s *session, p *commandParams, t *target, text string) (any, error) {
	before, started := s.nodes, a.now()
	s.focus = focusUnknown // a tap that fails may still have landed
	if err := a.tap(ctx, t); err != nil {
		return nil, err
	}
	s.focus = t.focus()
	if err := a.typeFocused(ctx, s, text, true); err != nil {
		return nil, err
	}
	message := typedWords("Filled", text)
	if text == "" {
		message = "Cleared"
	}
	data := t.answer(message)
	data["text"] = text
	if s.focus != focusPlain { // it may have gone as a secret: say how long it was, never what it was
		data["text"] = "<" + typedWords("secret:", text) + ">"
	}
	return a.withSettle(ctx, s, p, data, before, started)
}

// cmdType types into the focused field: a secret unless the session's last tap focused a plain field (see focus).
func cmdType(ctx context.Context, a *Adapter, s *session, p *commandParams) (any, error) {
	text, refused := typedText(p.Positionals, false)
	if refused != nil {
		return nil, refused
	}
	if err := a.typeFocused(ctx, s, text, false); err != nil {
		return nil, err
	}
	return map[string]any{"message": typedWords("Typed", text)}, nil
}

// defaultScrollAmount is the share of the screen a scroll moves when the client names no amount, as the reference does.
const defaultScrollAmount = 0.6

// scrollPoints is the reference client's swipe for a scroll (scroll-gesture.js): travel is the amount's share of the axis,
// or pixels when given, kept inside a margin of a tenth of the axis at each end and centred on the screen. Scrolling down
// moves the finger up.
func scrollPoints(direction string, w, h, amount, pixels float64) (x1, y1, x2, y2 int) {
	vertical := direction == "up" || direction == "down"
	axis, cross := w, h
	if vertical {
		axis, cross = h, w
	}
	travel := jsRound(axis * amount)
	if pixels > 0 {
		travel = max(1, jsRound(pixels))
	}
	margin := max(1, jsRound(axis*0.1))
	travel = max(1, min(travel, max(1, axis-2*margin)))
	half, mid := jsRound(travel/2), jsRound(axis/2)
	start, end, across := int(mid-half), int(mid+half), int(jsRound(cross/2))
	if direction == "down" || direction == "right" {
		start, end = end, start
	}
	if vertical {
		return across, start, across, end
	}
	return start, across, end, across
}

// jsRound rounds as JavaScript's Math.round does: halves go up.
func jsRound(v float64) float64 { return math.Floor(v + 0.5) }

func cmdScroll(ctx context.Context, a *Adapter, s *session, p *commandParams) (any, error) {
	if len(p.Positionals) == 0 || len(p.Positionals) > 2 {
		return nil, invalid("scroll takes up, down, left or right and an optional amount (a share of the screen)", "invalid_args")
	}
	amount := defaultScrollAmount
	if len(p.Positionals) == 2 {
		v, err := strconv.ParseFloat(p.Positionals[1], 64)
		if err != nil || !(v > 0) || math.IsInf(v, 0) {
			return nil, invalid("the scroll amount is a positive share of the screen", "invalid_args")
		}
		amount = v
	}
	pixels, given, ok := flagNumber(p, "pixels")
	if !ok || given && !(pixels > 0) {
		return nil, invalid("--pixels is a positive number of points", "invalid_args")
	}
	if s.viewport == [2]float64{} {
		st, err := a.status(ctx)
		if err != nil {
			return nil, err
		}
		s.viewport = st.viewport()
	}
	w, h := s.viewport[0], s.viewport[1]
	if w <= 0 || h <= 0 {
		return nil, &rpcError{Code: codeFailed, Message: "the device's screen size is not known; open an app first"}
	}
	switch p.Positionals[0] {
	case "up", "down", "left", "right":
	default:
		return nil, invalid("scroll takes up, down, left or right (top, bottom and refresh are not supported)", "invalid_args")
	}
	before, started := s.nodes, a.now()
	x1, y1, x2, y2 := scrollPoints(p.Positionals[0], w, h, amount, pixels)
	s.focus = focusUnknown
	if _, err := a.call(ctx, "swipe", map[string]any{"x1": x1, "y1": y1, "x2": x2, "y2": y2}); err != nil {
		return nil, err
	}
	return a.withSettle(ctx, s, p, map[string]any{"direction": p.Positionals[0], "message": "Scrolled " + p.Positionals[0]}, before, started)
}

func cmdBack(ctx context.Context, a *Adapter, s *session, p *commandParams) (any, error) {
	if len(p.Positionals) > 0 {
		return nil, invalid("back takes no positionals", "invalid_args")
	}
	before, started := s.nodes, a.now()
	s.focus = focusUnknown
	if _, err := a.call(ctx, "key", map[string]any{"name": "back"}); err != nil {
		return nil, err
	}
	return a.withSettle(ctx, s, p, map[string]any{"action": "back", "mode": "in-app", "message": "Navigated back"}, before, started)
}

// cmdScreenshot reads the screen as a PNG into memory and names it by a one-shot id; a path positional is ignored.
func cmdScreenshot(ctx context.Context, a *Adapter, _ *session, _ *commandParams) (any, error) {
	out, err := a.call(ctx, "look", map[string]any{"image": true, "labels": 0})
	if err != nil {
		return nil, err
	}
	var reply lookReply
	if json.Unmarshal(out, &reply) != nil || len(reply.Image) == 0 {
		return nil, &rpcError{Code: codeFailed, Message: "the device returned no screenshot"}
	}
	id, ok := a.artifacts.put(reply.Image)
	if !ok {
		return nil, &rpcError{Code: codeFailed, Message: "the screenshot is larger than 8 MiB"}
	}
	return map[string]any{"path": "screenshot.png", "artifacts": []any{map[string]any{"field": "path", "artifactId": id,
		"fileName": "screenshot.png", "artifactType": "screenshot"}}}, nil
}

func clip(s string, n int) string {
	if len(s) <= n {
		return s
	}
	return s[:n]
}
