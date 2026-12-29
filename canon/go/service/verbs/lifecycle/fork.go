package lifecycleverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"slices"
	"strconv"
	"strings"
	"time"

	"frostline/api/wire"
	"frostline/domain/appdata"
	"frostline/domain/lifecycle"
	"frostline/domain/model"
	"frostline/domain/nextstep"
	"frostline/domain/status"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
	"frostline/service/authz"
	agentsession "frostline/session"
)

// Fork serves `frostline fork` (DESIGN-multidev 2b, FROM-multidev-03 R1): new devices that start the parent's app with the
// parent's app data as of now. The parent's launch unit is frozen for the copy (about 60 ms), never stopped; memory is never
// copied, so each fork starts the app fresh, as if the app were killed at that instant and opened on another phone.
//
// Order, and why: (0) check everything that can refuse the call (name, parent, run, target) before the parent is touched; (1) have
// the parent's preferences written: cfprefsd writes them only on its 10 s tick, at device-clock multiples of 10 s (MEASURED lab 4:
// 15 writes, 13-29 ms after the boundary), so its flusher is asked to write them now (#2034); written, or nothing to write (no
// preference changed since cfprefsd started), the copy goes at once. A parent whose flusher cannot be asked waits until 150 ms
// past the next boundary; a held clock (a freeze, a frame-step take) reaches no boundary in host time, so that copy goes at once
// and says so; (1b) record the fork as the calling agent session's before it exists (custody: no window in which it is no
// session's), after the wait, so a core that ends in it leaves no claim (REVIEW-2028b H1); (2) hold the parent and clone its
// live home into the fork's own store, under a hold with a bound, thawed by a deferred release, by the hold's own watchdog, and
// by the next core when this one ends during the hold (ForkSource.Recover); a copy that outlives the hold is torn and never used;
// (3) start the fork with up; (4) open the deep link and compare the fork's screen with the parent's.
type Fork struct {
	Source ports.ForkSource
	Saved  ports.SavedData
	// Up and Down are the launch verbs' own handlers, lent (as test lends them): a fork is an up of an owned, seeded device, and a
	// run's forks are downed when the run ends.
	Up, Down service.Handler
	// Records are the devices' session records (the parent's, and whether a fork name is free).
	Records DownSessions
	// Copies holds the parent's copy of its app until the fork has started from it (nil: nothing cleans up).
	Copies ports.AppCopies
	// DecodeUp and DecodeDown make the typed arguments of each fork's up and down.
	DecodeUp, DecodeDown service.ArgsDecoder
	// Owners is the account's agent session book as the core reads it, for a call's ctx (claims that still hold,
	// session.Store.WithCurrent): who owns a device, and what a core that starts reads for the run forks an ended core left. Nil
	// reads nothing (a box without sessions).
	Owners func(ctx context.Context) SessionOwners
	// OpenURL opens a deep link on a device; nil refuses --url.
	OpenURL func(ctx context.Context, c *service.Request, device, url string) error
	// FirstUp is closed when this core's first up has answered: what can wait for that waits (nil: it never does).
	FirstUp <-chan struct{}
	// Sleep waits (a test's returns at once).
	Sleep func(ctx context.Context, d time.Duration) error
	names namedLocks // one fork at a time to a target name, from its name check to its launch (REVIEW-2028b G3)
	Reads
}

// newFork is the core's fork: up's arguments from the built-in catalog, the account's session book, and open-url as observe lent it.
func newFork(source ports.ForkSource, saved ports.SavedData, up, down service.Handler, lend *service.Lent, records DownSessions, reads *Reads) *Fork {
	f := &Fork{Source: source, Saved: saved, Up: up, Down: down, Records: records, Reads: *reads, Sleep: sleepCtx}
	if cat, err := schema.Commands(); err == nil {
		f.DecodeUp, f.DecodeDown = service.SchemaDecoder(&cat, "up"), service.SchemaDecoder(&cat, "down")
		if decode := service.SchemaDecoder(&cat, "device open-url"); decode != nil && lend != nil {
			f.OpenURL = func(ctx context.Context, c *service.Request, device, url string) error {
				return openLent(ctx, c, lend.OpenURL(), decode, device, url)
			}
		}
	}
	book := agentsession.AccountBook() // nil when the store cannot be opened: its view's owners are unreadable, so reachable and
	// relaunch's owner check refuse every device not an a-ID, never skip the check
	f.Owners = func(ctx context.Context) SessionOwners {
		return book.WithCurrent(func(device string) (string, bool) {
			doc := f.record(ctx, device)
			return str(doc, "id"), doc != nil && !recordOver(str(doc, "state"))
		})
	}
	return f
}

func sleepCtx(ctx context.Context, d time.Duration) error {
	if d <= 0 {
		return nil
	}
	t := time.NewTimer(d)
	defer t.Stop()
	select {
	case <-t.C:
		return nil
	case <-ctx.Done():
		return ctx.Err() //nolint:wrapcheck // the call's own end
	}
}

// openLent runs the lent `device open-url` on a fork as the caller's own call, and says why it did not open.
func openLent(ctx context.Context, c *service.Request, handle service.Handler, decode service.ArgsDecoder, device, url string) error {
	if handle == nil {
		return errors.New("this core cannot open a deep link")
	}
	raw, _ := json.Marshal(map[string]any{"url": url}) //nolint:errchkjson // a string
	args, err := decode(raw)
	if err != nil {
		return err
	}
	sub := lentCall(c, device, "device open-url", args)
	reply, err := handle(ctx, sub)
	switch {
	case err != nil:
		return err
	case reply.Err != nil:
		return errors.New(reply.Err.Message)
	case reply.Code != 0:
		return fmt.Errorf("device open-url answered exit %d", reply.Code)
	}
	return nil
}

// lentCall is the caller's call made again on device as verb with args: its answer is the fork's to read, never the caller's
// output, and nothing of the caller's input, secrets or verdict goes with it.
func lentCall(c *service.Request, device, verb string, args service.Args) *service.Request {
	sub := *c
	sub.Device, sub.Verb, sub.Args = wire.DeviceID(device), wire.VerbName(verb), args
	sub.Stdout, sub.Stderr, sub.Stdin = io.Discard, io.Discard, bytes.NewReader(nil)
	sub.Output, sub.Reply, sub.TTY = wire.OutputJSON, wire.ReplyText, wire.TTY{}
	sub.Read, sub.Reads = nil, nil
	sub.Track, sub.Previous, sub.InputFile, sub.InputApp, sub.LaunchSecrets = nil, nil, nil, nil, nil
	return &sub
}

// SessionOwners is the part of session.Store a fork reads (claims that still hold): who owns a device, and every session's started
// devices (what a core that starts reads).
type SessionOwners interface {
	Owners(device string) []agentsession.ID
	AllStarted() map[agentsession.ID][]agentsession.Started
}

const (
	// prefsTick is cfprefsd's write period in device time; prefsMargin is how long after the boundary the copy starts.
	prefsTick   = 10 * time.Second
	prefsMargin = 150 * time.Millisecond
	// forkHoldMax bounds the parent's freeze; forkCopyMax ends the copy before it, so a copy never outlives its hold.
	forkHoldMax = 2 * time.Second
	forkCopyMax = 1500 * time.Millisecond
	forkMaxWait = prefsTick + time.Second
)

// Native is `fork`, ready to register: a state change, concurrent like up (its forks' launches wait on the runtime).
func (h *Fork) Native() service.Native {
	return service.Native{Name: "fork", Handle: h.Handle, Repeat: service.Converges, Concurrent: true}
}

type forkOut struct {
	Landed  map[string]any `json:"landed,omitempty"`
	Error   string         `json:"error,omitempty"`
	Message string         `json:"message,omitempty"`
	Device  string         `json:"device"`
	UpS     float64        `json:"up_s,omitempty"`
	OK      bool           `json:"ok"`
	already bool           // the lent up found the name running (a person's up that won it during the copy): it launched nothing
}

// Handle answers one fork call. Everything that can refuse it is checked before the parent is touched: the fork's name, the
// parent (an agent session forks only its own devices), the run, the target (no live device, no saved data for the app) and the
// claim. A refusal changes nothing; a failure after the claim drops only what this call made.
func (h *Fork) Handle(ctx context.Context, c *service.Request) (service.Reply, error) {
	started := h.now()
	args, ok := typedArgs[schema.ForkArgs](c.Args)
	if !ok {
		return service.Reply{}, failure(wire.CodeUsage, "fork takes no arguments of that kind")
	}
	parent := string(c.Device)
	refuse := func(kind, message string, next nextstep.Step) service.Reply {
		return h.refuseLaunch(c, "fork", started, cliFail(kind, message, map[string]any{"next": next}))
	}
	if parent == "" || parent == "auto" {
		return refuse("usage", "fork copies a running device: name it", nextstep.Frostline("device", "list").Hint("it has the names: give the fork the one to copy, with --device")), nil
	}
	given := deref(args.Name)
	if problem := forkNameProblem(given, parent); problem != "" {
		return refuse("usage", problem, nextstep.Step{}), nil
	}
	rec := h.readUp(ctx, parent)
	if rec == nil {
		return refuse("no-session", "device "+parent+" is not running an app to fork", nextstep.Frostline("app", "list").Hint("start one of them on "+parent+" first, then fork it")), nil
	}
	app, bundle := forkApp(rec)
	if app == "" || bundle == "" {
		return refuse("no-session", "device "+parent+"'s record names no app to fork", nextstep.Frostline("--device", parent, "status")), nil
	}
	own := recordedBuild(rec)
	isOwn := own.filedIn(h.AppsDir)
	if isOwn && h.Copies != nil {
		letCopy, there := h.Copies.HoldCopy(ctx, own.Copy, own.Receipt)
		if !there {
			return refuse("not-found", "the build that device "+parent+" runs is not on this machine any more",
				nextstep.Words("start what is filed as "+app+" now on a device of another name")), nil
		}
		defer letCopy()
	}
	if !h.mayFork(c, parent) { // DESIGN-multidev 4a.2: a person's device, or one no session owns, is not an agent's to copy
		return refuse("permission", "an agent session forks only its own devices: "+parent+" is not agent session "+c.Session+"'s",
			nextstep.Words("fork a device this session started: d.fork()")), nil
	}
	ends := agentsession.EndsSession
	if c.FromShell() {
		ends = agentsession.EndsDown
	}
	if args.Ends != nil {
		ends = *args.Ends
	}
	run := deref(args.ForRun)
	if ends == agentsession.EndsRun && run == "" {
		return refuse("usage", "--ends run is a script's: a fork from a shell ends with the session",
			nextstep.Help("fork").Hint("the same fork without --ends run ends with the session")), nil
	}
	var runEnd <-chan struct{}
	if ends == agentsession.EndsRun { // the core stops the fork when the run ends, however it ends
		var err error
		if runEnd, err = h.Source.RunEnd(ctx, run, c.Session); err != nil {
			return refuse("usage", err.Error(), nextstep.Step{}), nil
		}
	}
	if args.Url != nil && h.OpenURL == nil {
		return refuse("unsupported", "this core cannot open a deep link on a fork", nextstep.Step{}), nil
	}
	name, kind, refused, release := h.forkName(ctx, c, parent, bundle, given)
	if refused != "" { // before the claim: nothing was copied or started
		return h.refuseUnstarted(c, "fork", started, cliFail(kind, refused, nil)), nil
	}
	defer release() // no other fork to this name until this one has launched or failed (REVIEW-2028b G3)
	waited, recentMissing, err := h.awaitPrefs(ctx, model.DeviceID(parent), args.Wait)
	if err != nil {
		return service.Reply{}, err
	}
	// claimed after the preferences wait, just before the hold: a core that ends during the wait leaves no claim on the name
	// (REVIEW-2028b H1), so the claim's unsettled window is a plain up's. The name lock does not stop a person's up of the name
	// during the wait, so the target is checked again first: a claim never marks a live device as this fork's (REVIEW-2028b N3).
	if h.busy(ctx, name) {
		return h.refuseLaunch(c, "fork", started, cliFail("busy", "device "+name+" is starting or running: a fork needs a device that is stopped", nil)), nil
	}
	claim := &agentsession.Started{Name: name, Ends: ends, Parent: parent, Script: run}
	if failed := c.Claim(claim); failed != nil && (c.RunOwnerOnly || !c.FromShell()) { // as up (claimStarted): a plain command forks unclaimed
		return h.refuseLaunch(c, "fork", started, failed), nil
	}
	// the lent up's claim is this one: one launch
	c.JoinClaim(claim.Launch)
	undo := func() { // a claim no launch settled goes; one the session held from an earlier run of the name stays (#2017)
		_ = c.Launched(name, "")
	}
	loosen, settled, failed := c.SharePrivate(parent, name, h.now()) // before the copy: no moment in which the copy is open
	if failed != nil {
		undo()
		return h.refuseLaunch(c, "fork", started, failed), nil
	}
	defer settled()
	before, _ := h.Source.Labels(ctx, model.DeviceID(parent))                                  // the landing check's reference; a fork without it reports no match
	into := ports.StoreRef{Key: lifecycle.StoreKey(name, str(rec, "variant")), Bundle: bundle} // the copy starts on the parent's iOS (launch)
	copied, held, copyErr := h.copyLive(ctx, parent, into)
	if copyErr != nil {
		h.dropPrivate(ctx, name, loosen)
		undo()
		return h.forkFailed(c, started, copyErr)
	}
	start := ctx
	if isOwn { // the parent's very build, whatever is filed under its name now
		start = startingOwn(ctx, &own)
	}
	out := h.launch(start, c, app, name, ends == agentsession.EndsRun, str(rec, "variant"))
	if !out.OK || out.already { // a fork that did not start is no device: the store this call made goes, unless a device came up under the name since
		if h.readUp(ctx, name) == nil {
			h.dropStore(ctx, into)
			h.dropPrivate(ctx, name, loosen)
		}
		undo() // a lent up that found the name running settled nothing: the claim never marks that device this fork's
		if out.already {
			return h.refuseLaunch(c, "fork", started, cliFail("busy", "device "+name+" is starting or running: a fork needs a device that is stopped", nil)), nil
		}
		return h.refuseLaunch(c, "fork", started, cliFail(out.Error, "no fork started: "+out.Message, nil)), nil // up's own class (full, busy)
	}
	instance := str(h.readUp(ctx, name), "id") // this up's session id: the run's end downs this device only, never a later one of the name
	if args.Url != nil {
		if err := h.OpenURL(ctx, c, name, *args.Url); err != nil {
			out.Landed = map[string]any{"on": "url", "matches_parent": false, "error": err.Error()}
		}
	}
	if out.Landed == nil {
		out.Landed = h.landing(ctx, name, before, args.Url != nil)
	}
	if runEnd != nil && instance != "" {
		go h.downAtRunEnd(context.WithoutCancel(ctx), c, runEnd, name, instance)
	}
	res := map[string]any{"ok": true, "action": "fork", "parent": parent, "app": app, "ends": ends, "device": name,
		"paused_ms": held.Milliseconds(), "waited_ms": waited.Milliseconds(), "bytes": copied.Bytes, "method": copied.Method,
		"copied":     []string{"container", "keychain", "defaults", "group-containers"},
		"not_copied": []string{"memory", "navigation", "clock", "forwards", "motion", "logs"},
		"devices":    []forkOut{out}}
	if recentMissing {
		res["recent_writes_may_be_missing"] = true
	}
	return h.reply(c, "fork", started, res, func(m status.Marks) []string { return forkLines(res) })
}

// forkNameProblem is why a fork name the caller gave cannot be a fork's: the device-name grammar, never the parent's own name, and
// never auto or default (both are the default device's saved data). "" for an acceptable name, and for none (one is made).
func forkNameProblem(name, parent string) string {
	switch {
	case name == "":
		return ""
	case name == parent:
		return "a fork needs a new device name, not its parent's"
	case name == "auto" || dataKey(name) == dataKey("auto"):
		return "a fork needs a device name of its own: " + name + " is the default device's"
	}
	if problem := authz.DeviceNameError(name, false); problem != "" {
		return problem
	}
	if _, named := agentsession.NamedOwner(name); named {
		return "a fork cannot take an agent session's own device name (a-ID): name it otherwise"
	}
	return ""
}

// readUp is the device's session record when its app is up.
func (h *Fork) readUp(ctx context.Context, device string) map[string]any {
	if doc := h.record(ctx, device); str(doc, "state") == "ready" {
		return doc
	}
	return nil
}

// record is the device's session record in any state, or nil.
func (h *Fork) record(ctx context.Context, device string) map[string]any {
	raw, found, err := h.Records.Get(ctx, device)
	if err != nil || !found {
		return nil
	}
	var doc map[string]any
	if json.Unmarshal(raw, &doc) != nil {
		return nil
	}
	return doc
}

// forkApp is the added app a parent runs (the name up takes) and its bundle id, from the session record.
func forkApp(doc map[string]any) (app, bundle string) {
	a, _ := doc["app"].(map[string]any)
	if a == nil {
		return "", ""
	}
	bundle = str(a, "bundle_id")
	for _, key := range []string{"name", "target"} {
		if v := str(a, key); v != "" {
			return v, bundle
		}
	}
	if src := str(a, "source"); src != "" { // the registry's folder: NAME.app
		base := src[strings.LastIndex(src, "/")+1:]
		return strings.TrimSuffix(base, ".app"), bundle
	}
	return "", bundle
}

// forkName is the new device: NAME, else BASE-f1, -f2, ..., skipping a name that has a device that is not over (starting or up),
// is another agent session's, or holds saved data for the app. BASE is the parent's name without its a- (a-ID-f1 would be the
// a-ID of another session, whose custody the fork would then fall under), cut to fit the 16-character device name. A NAME the
// caller gave is refused for the same reasons: a fork never replaces or removes a device's data, and never takes a device that
// is starting (REVIEW-2028b G5). The name's lock is held from its check (release lets it go), so two forks to one name never run
// together (REVIEW-2028b G3). kind is the refusal's class.
func (h *Fork) forkName(ctx context.Context, c *service.Request, parent, bundle, name string) (fork, kind, refused string, release func()) {
	none := func() {}
	stores, err := h.Saved.Stores(ctx)
	if err != nil {
		return "", "device-failed", "the saved app data cannot be read: " + err.Error(), none
	}
	keeps := func(device string) bool {
		return slices.ContainsFunc(stores, func(s appdata.Store) bool { return ofDevice(s.Key, device) && s.Bundle == bundle && s.Saved })
	}
	busy := func(device string) bool { return h.busy(ctx, device) }
	if name != "" {
		unlock, err := h.names.lock(ctx, name, "the fork name "+name, holderOf(c))
		if err != nil {
			return "", "timeout", err.Error() + "; nothing was copied or started", none
		}
		if stores, err = h.Saved.Stores(ctx); err != nil { // read again under the lock: a fork that held it may have published
			unlock()
			return "", "device-failed", "the saved app data cannot be read: " + err.Error(), none
		}
		switch {
		case !h.reachable(ctx, c, name):
			unlock()
			return "", "permission", h.unreachable(ctx, name), none
		case busy(name):
			unlock()
			return "", "busy", "device " + name + " is starting or running: a fork needs a device that is stopped", none
		case keeps(name):
			unlock()
			return "", "usage", "device " + name + " already keeps data for this app, and a fork never replaces it: name another fork device, " +
				"or clear that device's data first (frostline --device " + name + " state clear APP)", none
		}
		return name, "", "", unlock
	}
	base := parent
	if _, named := agentsession.NamedOwner(parent); named {
		base = strings.TrimPrefix(parent, "a-")
	}
	prefix := base[:min(len(base), forkNameMax-len("-f64"))] + "-f"
	for i := 1; i <= 64; i++ {
		candidate := prefix + strconv.Itoa(i)
		if _, named := agentsession.NamedOwner(candidate); named || busy(candidate) || !h.reachable(ctx, c, candidate) || keeps(candidate) || c.Private(candidate) {
			continue
		}
		unlock, err := h.names.lock(ctx, candidate, "the fork name "+candidate, holderOf(c))
		if err != nil {
			return "", "timeout", err.Error() + "; nothing was copied or started", none
		}
		if stores, err = h.Saved.Stores(ctx); err != nil || busy(candidate) || keeps(candidate) { // taken while this one waited
			unlock()
			continue
		}
		return candidate, "", "", unlock
	}
	return "", "usage", "no free fork names under " + prefix + ": give the fork a name, or clear the data of an earlier fork (frostline --device " +
		prefix + "1 state clear APP)", none
}

// busy says whether device is starting or running: a fork needs a stopped device.
func (h *Fork) busy(ctx context.Context, device string) bool {
	doc := h.record(ctx, device)
	return doc != nil && !recordOver(str(doc, "state"))
}

// mayFork says whether the caller may copy parent: an agent session only its own device (its a-ID, or one its runs started whose
// run is still the device's newest: a later up under the name, a person's, is not the session's, REVIEW-2028b G1); a script of
// no session only a device no session owns; one that the agent's own shell runs, both; a person any device of the account.
func (h *Fork) mayFork(c *service.Request, parent string) bool {
	role, _, mine := c.Holds(parent)
	if c.RunOwnerOnly && c.Session != "" && !c.FromShell() {
		return role != ""
	}
	return mine
}

// reachable says whether the caller may make device its fork: one no other agent session owns (the claim, made under the account's
// claims lock, is the last word).
func (h *Fork) reachable(ctx context.Context, c *service.Request, device string) bool {
	if h.Owners == nil {
		return true
	}
	owners := h.Owners(ctx).Owners(device)
	return len(owners) == 0 || (c.Session != "" && slices.Contains(owners, agentsession.ID(c.Session)))
}

// unreachable is why a fork may not take device (reachable): its owners could not be read, or another agent session owns it.
func (h *Fork) unreachable(ctx context.Context, device string) string {
	if h.Owners != nil && slices.ContainsFunc(h.Owners(ctx).Owners(device), agentsession.IsUnreadable) {
		return unknownOwners(device)
	}
	return "device " + device + " belongs to another agent session"
}

// unknownOwners is the refusal of a device whose owners could not be read (agentsession.IsUnreadable): the check fails closed, and
// says why, never that another session owns it.
func unknownOwners(device string) string {
	return "the agent session records could not be read, so who owns device " + device + " is not known: try again; if it repeats, " +
		"the account cannot read its Frostline state's sessions folder (its open file limit, or the folder's permissions)"
}

// forkNameMax is a device name's length limit (frostline_names.DEVICE_NAME_LIMIT).
const forkNameMax = 16

// awaitPrefs has the parent's last preference writes made before the copy (see Fork), and says how long it took (the flush
// included) and whether recent writes may be missing: wait seconds when the caller gave them; else the parent's flusher writes
// them (FlushPrefs) and the copy goes at once, as it does when the flusher had nothing to write (no preference changed since
// cfprefsd started). A flusher's answer is best effort, not proof: a process of the device can make it (REVIEW-2034 P3), so a copy
// after it still says recent writes may be missing (REVIEW-2028b N2). A flusher that could not be asked (an older runtime, a
// device starting) waits until prefsMargin past the next device-clock multiple of prefsTick, which no device process can
// shorten; a held clock then copies at once and reports it.
func (h *Fork) awaitPrefs(ctx context.Context, device model.DeviceID, wait *float64) (time.Duration, bool, error) {
	if wait != nil {
		d := time.Duration(min(max(*wait, 0), forkMaxWait.Seconds()) * float64(time.Second))
		return d, d < prefsTick, h.Sleep(ctx, d)
	}
	asked := h.now() // the handler's clock, as every other time it reports (a test's is fake: a real one here flaked, 12-07)
	flushErr := h.Source.FlushPrefs(ctx, device)
	flushed := h.now().Sub(asked)
	if flushErr == nil || errors.Is(flushErr, ports.ErrPrefsNotWritten) {
		return flushed, true, nil
	}
	if ctx.Err() != nil {
		return flushed, false, ctx.Err() //nolint:wrapcheck // the call's own end
	}
	held, clock, err := h.Source.Clock(ctx, device)
	if err != nil {
		return flushed, false, err
	}
	if held {
		return flushed, true, nil
	}
	d := untilTick(h.Source.Mono(), clock)
	return flushed + d, false, h.Sleep(ctx, d)
}

// untilTick is how long from host time now until prefsMargin past the next device-clock multiple of prefsTick. An unknown
// mapping counts as the host's own clock (a live device's).
func untilTick(now model.MonotonicNS, clock ports.DeviceClock) time.Duration {
	if clock.Rate() < 1 {
		clock = ports.HostClock()
	}
	dev, ok := clock.DeviceTime(now)
	if !ok {
		return forkMaxWait
	}
	next := (int64(dev)/int64(prefsTick) + 1) * int64(prefsTick)
	at, ok := clock.HostTime(model.MonotonicNS(next))
	if !ok {
		return forkMaxWait
	}
	// a slowed device clock (rate N host ns per device ns) ticks every N x prefsTick of host time
	return min(time.Duration(int64(at)-int64(now))+prefsMargin, time.Duration(clock.Rate())*prefsTick+time.Second)
}

// copyLive holds the parent and clones its live home into the fork's store; the hold is released on every path. The store is
// dropped only when this call published it and the copy then turned out torn: a refused clone (the store holds data) made nothing.
func (h *Fork) copyLive(ctx context.Context, parent string, into ports.StoreRef) (ports.CloneReport, time.Duration, error) {
	hold, err := h.Source.Hold(ctx, model.DeviceID(parent), forkHoldMax)
	if err != nil {
		return ports.CloneReport{}, 0, err
	}
	copyCtx, cancel := context.WithTimeout(ctx, forkCopyMax)
	defer cancel()
	var report ports.CloneReport
	var copyErr error
	func() {
		defer func() {
			if r := recover(); r != nil {
				copyErr = &ports.SavedError{Kind: "internal", Message: fmt.Sprintf("the copy failed: %v", r)}
			}
		}()
		report, copyErr = h.Saved.CloneLive(copyCtx, &ports.LiveClone{Home: hold.Home(), From: parent, Into: into})
	}()
	took, intact, releaseErr := hold.Release()
	switch {
	case copyErr != nil:
		return report, took, copyErr
	case !intact:
		h.dropStore(ctx, into) // published by this call, from a copy the hold did not cover
		return report, took, &ports.SavedError{Kind: "timeout", Message: fmt.Sprintf("the copy outlived the parent's %s hold, so it was dropped", forkHoldMax)}
	case releaseErr != nil:
		return report, took, fmt.Errorf("thaw the parent: %w", releaseErr)
	}
	return report, took, nil
}

// dropStore removes the store this call published for its fork (and nothing else: see Handle).
func (h *Fork) dropStore(ctx context.Context, store ports.StoreRef) {
	_, _ = h.Saved.Clear(context.WithoutCancel(ctx), store, false, false)
}

// dropPrivate lets the word this call gave a copy that did not start go (loosen, service.Caller.SharePrivate), once nothing of the copy
// is saved.
func (h *Fork) dropPrivate(ctx context.Context, name string, loosen func()) {
	stores, err := h.Saved.Stores(context.WithoutCancel(ctx))
	if err == nil && !slices.ContainsFunc(stores, func(s appdata.Store) bool { return ofDevice(s.Key, name) }) {
		loosen()
	}
}

// downAtRunEnd stops a run's fork when the run has ended (DESIGN-multidev 2c): the device run its up made (run, its session
// record's id) and no other. A later device under the name (a person's up) has another id and is left alone, and down itself
// stops only that run (--session). A fork that is still starting (a core ended during its up) is waited for until it is ready or
// over, up to forkStartWait, then downed. Its up's --minutes is the backstop when no core lives to see the end (forkRunMinutes),
// and a core that starts downs the forks of runs that ended meanwhile (AtStart).
func (h *Fork) downAtRunEnd(ctx context.Context, c *service.Request, ended <-chan struct{}, name, run string) {
	<-ended
	if h.Down == nil || h.DecodeDown == nil || run == "" {
		return
	}
	ctx, cancel := context.WithTimeout(ctx, forkStartWait)
	defer cancel()
	for {
		changed := h.Records.Changed(storeKey(name)) // taken before the read: a write between the two is not missed
		doc := h.record(ctx, name)
		if doc == nil || str(doc, "id") != run || recordOver(str(doc, "state")) {
			return
		}
		if str(doc, "state") == "ready" {
			break
		}
		select {
		case <-changed:
			continue
		case <-ctx.Done():
		}
		break
	}
	raw, _ := json.Marshal(map[string]any{"session": run}) //nolint:errchkjson // a string
	if args, err := h.DecodeDown(raw); err == nil {
		_, _ = h.Down(context.WithoutCancel(ctx), lentCall(c, name, "down", args))
	}
}

// forkStartWait bounds how long a run's end waits for its fork's up to finish (an up's own wait is shorter).
const forkStartWait = 3 * time.Minute

// recordOver says whether a session record's state is one a device has no app in any more.
func recordOver(state string) bool {
	switch state {
	case "ended", "done", "failed", "missing", "stopping":
		return true
	}
	return false
}

// forkRunMinutes is a run's fork's own time limit: a script runs at most 10 minutes, so a fork of one that no core downed at the
// run's end ends by itself a minute after the longest run could have.
const forkRunMinutes = 11

// AtStart is what a core that starts does, before it serves, for forks a core that ended may have left: it thaws a parent frozen
// by a hold that core did not end and removes half-made fork copies (so no new hold can race either), then, in the background,
// looks for copies nothing wrote down some minutes after the first device is up, and downs each agent session's run fork whose run has ended (or
// watches the run that still runs). Only the run a fork's launch made is ever downed: a later device under the name, a person's, is
// not (REVIEW-2028b G2). A run fork of no session's, or one whose launch never settled, ends by its up's --minutes.
func (h *Fork) AtStart(ctx context.Context) {
	if n, err := h.Source.Recover(ctx); n > 0 || err != nil {
		slog.Warn("fork: thawed devices a hold of an earlier core left frozen", "thawed", n, "err", err)
	}
	if n, err := h.Saved.DropStages(ctx); n > 0 || err != nil {
		slog.Warn("fork: removed half-made copies", "removed", n, "err", err)
	}
	go h.dropLost(ctx)
	if h.Owners == nil {
		return
	}
	go h.sweepRuns(ctx)
}

// lookAfter is how long the look for copies nothing wrote down waits after the first up has answered: an `up --no-wait` answers
// before its app has started, and a second up often follows the first.
const lookAfter = 5 * time.Minute

// dropLost removes the half-made copies nothing wrote down, lookAfter the first up: nobody waits for it, and it reads every
// device's folder.
func (h *Fork) dropLost(ctx context.Context) {
	select {
	case <-h.FirstUp:
	case <-ctx.Done():
		return
	}
	if h.Sleep(ctx, lookAfter) != nil { // the core ends
		return
	}
	if n, err := h.Saved.DropLostStages(ctx); n > 0 || (err != nil && ctx.Err() == nil) {
		slog.Warn("fork: removed half-made copies nothing wrote down", "removed", n, "err", err)
	}
}

// sweepRuns downs each session's run fork whose run has ended, or watches the run, from the claims that still hold.
func (h *Fork) sweepRuns(ctx context.Context) {
	for id, devices := range h.Owners(ctx).AllStarted() { // claims that still hold: the device's newest run is the one its launch made
		caller := &service.Request{Caller: service.Caller{Session: string(id), RunOwnerOnly: true}}
		for i := range devices {
			d := &devices[i]
			if d.Ends != agentsession.EndsRun || d.Script == "" || d.Run == "" { // a launch that never settled is left to its --minutes
				continue
			}
			ended, err := h.Source.RunEnd(ctx, d.Script, string(id))
			if err != nil { // the run is over
				over := make(chan struct{})
				close(over)
				ended = over
			}
			go h.downAtRunEnd(ctx, caller, ended, d.Name, d.Run)
		}
	}
}

// sameLocalhost gives the words of an up the localhost of a device with this launch variant.
func sameLocalhost(words map[string]any, variant string) {
	if word := lifecycle.LocalhostWord(variant); word != "" {
		words[word] = true
	}
}

// launch starts the fork with up (a run's fork with its own time limit, forkRunMinutes) and reads the answer. variant is its parent's:
// the fork is a device of the same type, since the copied data may hold what the app laid out for that screen, and runs the same iOS, which
// wrote that data.
func (h *Fork) launch(ctx context.Context, c *service.Request, app, name string, ofRun bool, variant string) forkOut {
	up := map[string]any{"app": app}
	sameLocalhost(up, variant)
	if kind := status.NamedDeviceType(variant); kind != "" {
		up["device_type"] = kind
	}
	if key := lifecycle.RuntimeOf(variant); key != "" {
		up["runtime"] = key
	}
	if ofRun {
		up["minutes"] = forkRunMinutes
	}
	raw, _ := json.Marshal(up) //nolint:errchkjson // plain values
	decoded, err := h.DecodeUp(raw)
	if err != nil {
		return upOutcome(name, &service.Reply{}, err)
	}
	sub := lentCall(c, name, "up", decoded)
	sub.StandsIn = true
	reply, err := h.Up(ctx, sub)
	return upOutcome(name, &reply, err)
}

func upOutcome(name string, reply *service.Reply, err error) forkOut {
	out := forkOut{Device: name}
	switch {
	case err != nil:
		out.Error, out.Message = "launch-failed", err.Error()
	case reply.Err != nil:
		out.Error, out.Message = string(reply.Err.Code), reply.Err.Message
	default:
		var res struct {
			OK      *bool   `json:"ok"`
			UpS     float64 `json:"up_s"`
			Already bool    `json:"already"`
		}
		_ = json.Unmarshal(reply.Result, &res)
		out.OK, out.UpS, out.already = res.OK == nil || *res.OK, res.UpS, res.Already
		if !out.OK {
			out.Error, out.Message = "launch-failed", "the fork's up did not answer ok"
		}
	}
	return out
}

// landing compares the fork's labels with the parent's before the copy: matches_parent when most of the parent's labels show.
func (h *Fork) landing(ctx context.Context, device string, before []string, viaURL bool) map[string]any {
	on := "first-screen"
	if viaURL {
		on = "url"
	}
	out := map[string]any{"on": on, "matches_parent": false}
	if len(before) == 0 {
		return out
	}
	after, err := h.Source.Labels(ctx, model.DeviceID(device))
	if err != nil {
		out["error"] = err.Error()
		return out
	}
	missing := []string{}
	for _, label := range before {
		if !slices.Contains(after, label) && !clockLabel(label) {
			missing = append(missing, label)
		}
	}
	compared := len(before) - countClock(before)
	out["missing"] = missing
	out["matches_parent"] = compared > 0 && len(missing)*5 <= compared // 80% of the parent's labels show on the fork
	return out
}

// clockLabel is the status bar's time ("10:19", "10:19 PM"): it changes between the two reads and says nothing of the screen.
func clockLabel(label string) bool {
	head, _, _ := strings.Cut(strings.TrimSpace(label), " ")
	head, _, _ = strings.Cut(head, " ")
	hh, mm, ok := strings.Cut(head, ":")
	_, errH := strconv.Atoi(hh)
	_, errM := strconv.Atoi(mm)
	return ok && errH == nil && errM == nil && len(mm) == 2
}

func countClock(labels []string) int {
	n := 0
	for _, l := range labels {
		if clockLabel(l) {
			n++
		}
	}
	return n
}

func (h *Fork) forkFailed(c *service.Request, started time.Time, err error) (service.Reply, error) {
	var source *ports.ErrForkSource
	var saved *ports.SavedError
	switch {
	case errors.As(err, &source):
		return h.refuseLaunch(c, "fork", started, cliFail("no-session", source.Why, map[string]any{"next": nextstep.Frostline("status")})), nil
	case errors.As(err, &saved):
		f := cliFail(saved.Kind, saved.Message, nil)
		if f.Step = saved.Step; saved.Kind == "timeout" { // a live home that cannot be copied within the hold
			f.Default(nextstep.Words("free some of the app's data, or copy it while the app is stopped: `state save` keeps it under a name, and up takes that name with --from"))
		}
		return h.refuseLaunch(c, "fork", started, f), nil
	}
	return service.Reply{}, err
}

func forkLines(res map[string]any) []string {
	lines := []string{fmt.Sprintf("forked %v: parent paused %v ms, waited %v ms for its writes", res["parent"], res["paused_ms"], res["waited_ms"])}
	if outs, ok := res["devices"].([]forkOut); ok {
		for _, o := range outs {
			if o.OK {
				lines = append(lines, fmt.Sprintf("  %s up in %.1f s, landed %v", o.Device, o.UpS, o.Landed["matches_parent"]))
			} else {
				lines = append(lines, fmt.Sprintf("  %s failed: %s", o.Device, o.Message))
			}
		}
	}
	return lines
}
