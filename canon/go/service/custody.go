package service

import (
	"encoding/json"
	"errors"
	"fmt"
	"maps"
	"path"
	"regexp"
	"slices"
	"sync"
	"time"

	"frostline/api/wire"
	"frostline/domain/nextstep"
	"frostline/ports"
	"frostline/private"
	"frostline/schema"
	"frostline/service/authz"
	"frostline/session"
)

// AgentSessions is the account's agent session book (session.Store): the sessions that own a device, by the a-ID name or by
// the device their record names.
type AgentSessions interface {
	Owners(device string) []session.ID
	// Holding says how session id holds device: its role ("session", "started") and what ends it; "" for a device it does not hold.
	Holding(id session.ID, device string) (role, ends string)
	// ClaimStarted records a device session id's run started (session.Store.ClaimStarted): session.ErrOwned when another session
	// owns it.
	ClaimStarted(id session.ID, started *session.Started) error
	// MarkUsed marks used the sessions a launch of device starts something of (session.Store.MarkUsed).
	MarkUsed(device string, caller session.ID) error
	// Launched settles that claim with the run the launch made, "" for a failed launch (session.Store.Launched).
	Launched(id session.ID, device, run string) error
	// Release ends every session's ended claim of device after a person wrote its saved data (session.Store.Release).
	Release(device string) error
	// WithCurrent is the book that asks current which run a device runs now (session.Store.WithCurrent).
	WithCurrent(current session.Current) *session.Store
	// Client is the MCP client of the agent session that owns device, nil for none (session.Store.Client).
	Client(device string) *session.Client
}

// ArgReach is one catalog argument of a verb that names something besides the call's own device: its name, its spelling and its
// reach (schema.Argument.Reach). The manifest keeps them for every verb (ManifestFromSchema); the custody check reads only them.
type ArgReach struct {
	Arg, Flag string
	Reach     schema.Reach
}

// custodyRule is the refused_by a custody refusal carries: the Code Mode broker and the MCP server show its words as said.
const custodyRule = "custody"

// custodyRefusal is why an agent's call may not run, or nil. The check is keyed on the call being an agent's (RunOwnerOnly: every
// process under `frostline mcp` and every Code Mode inner call, whatever origin marker also came with it; REVIEW-2006 G1, G2), not
// on the origin label. Such a call acts for one agent session (wire.Call.Session; none for a run started outside one). It may reach
// its own session's devices and any named device of the account no other agent session owns (the skill's d.on("b"): another
// device of yours), never a device another agent session owns, and never every device at once. The session started without
// --device (named "", "solo" or its store key @solo, by the call or by an argument) is the person's: an agent session's call
// reaches it only while that session names it (frostline mcp --device solo), and so never starts it either; a call of no agent
// session (the person's own `frostline run` from a shell) reaches it while no agent session names it, as any device no agent
// session owns (soloRefusal). That check runs for every verb but the few that never touch a device (deviceFree). The agent book
// keeps the session under its reserved name, solo (bookName). The check reads the call's device and every device its arguments
// name, for every verb: no verb opts out, and a handler never runs on a call it refuses.
//
// Threat model: this confines an agent limited to MCP execute, which sets no environment and starts no process. The session and
// the markers come from the caller's environment, so a shell-capable agent of the same account is not isolated by it; that is
// the tenancy model's job.
//
// A shell of an agent is told by its process (session.Store.ShellOf: the kernel's word on who started it), and its calls carry that
// agent's session: a script it runs (`frostline run`) reaches the session's devices as an execute does, and what it starts is the
// session's (Caller.Claims). Its plain commands stay a person's to every device: nothing they reached is closed to them.
//
// Before that, and for every caller: a private device (frostline up --private) is reached with its key alone (privateRefusal).
func (s *Server) custodyRefusal(c *Caller, w *wire.Call, verb *Verb) *Denied {
	if d := privateRefusal(c, w, verb); d != nil {
		return d
	}
	if !c.RunOwnerOnly {
		return nil
	}
	devices := []string{}
	// callSolo: the call's own device is the session started without --device ("solo" itself reaches here only on up, which the
	// device name check then refuses); argSolo: an argument names it; byArgument: the verb names the device it touches by an argument.
	callSolo, argSolo, byArgument := false, false, false
	if soloName(string(w.Device)) {
		callSolo = !DeviceFree(verb.Name)
	} else {
		devices = append(devices, string(w.Device))
	}
	if len(verb.Reaches) > 0 {
		var args map[string]json.RawMessage
		if err := json.Unmarshal(w.Args, &args); err != nil {
			return deniedByCustody("an agent's call could not be read for its device check", nextstep.Help(string(w.Verb)))
		}
		for _, reach := range verb.Reaches {
			flag := string(w.Verb) + " " + reach.Flag
			raw, given := args[reach.Arg]
			if !given || string(raw) == "null" || string(raw) == "false" {
				continue
			}
			var value string
			if reach.Reach != schema.ReachEvery && json.Unmarshal(raw, &value) != nil { // fail closed: a name is a string (REVIEW-2006b H3)
				return deniedByCustody("an agent's call gives "+flag+" a value that is not a name", nextstep.Help(string(w.Verb)))
			}
			switch reach.Reach {
			case schema.ReachEvery:
				return deniedByCustody("an agent session's call cannot use "+flag+": it reaches every device, other agent sessions' too",
					nextstep.Words("stop your own device with d.down(): the others are not yours to stop"))
			case schema.ReachRun:
				return deniedByCustody("an agent session's call cannot use "+flag+": it names a run, which may be another agent session's",
					nextstep.Words("run it by its name from a shell"))
			case schema.ReachSession:
				devices = append(devices, session.DeviceOf(session.ID(value)))
			case schema.ReachDevice: // a fork's new device too (fork NAME)
				byArgument = byArgument || namesByArgument(verb.Name, reach.Arg, args)
				if soloName(value) {
					argSolo = true
				} else {
					devices = append(devices, value)
				}
			case schema.ReachNone, schema.ReachSnapshot:
			}
		}
	}
	if argSolo || callSolo && !byArgument {
		if d := s.soloRefusal(c, w); d != nil {
			return d
		}
	}
	for _, device := range devices {
		if s.foreign(device, w.Session) {
			if s.unreadable(device) {
				return unreadableDenial(device)
			}
			mine := "this call belongs to no agent session"
			if w.Session != "" {
				mine = "this call is agent session " + w.Session + "'s"
			}
			next := nextstep.Words("use d for your own device, or d.on(\"NAME\") with a device no other agent session owns")
			if s.startedByAnother(device) { // a person frees what a run started, never an a-ID or a device a record names (REVIEW-2180 F2)
				next = next.Hint("one that another session started stays that session's until it ends (with --keep: about 7 days after it left). " +
					"Only a person can free it sooner: ask the person to start an app on device " + device +
					" in a shell, which makes its saved data theirs, or to clear that data there with state clear")
			}
			return deniedByCustody(fmt.Sprintf("device %s belongs to another agent session and %s: an agent acts only on its own session's devices", device, mine), next)
		}
	}
	return nil
}

// deviceFree are the verbs that never touch a device, the only ones an agent's call naming no device runs without the check of
// the session started without --device: every other verb, a new one too, is checked. Each says why it is free.
var deviceFree = map[string]bool{ //nolint:gochecknoglobals // a fixed table
	"version":      true, // the kit's own version and licence
	"device types": true, // the catalog of device types the kit can start
	"device list":  true, // a listing an agent's call sees only its own session's rows of (Caller.Holds)
	"device claim": true, // names its device by session (reach: session), which the check above reads
	"app add":      true, // the account's app library, not a device
	"app list":     true, // the account's app library
	"app remove":   true, // the account's app library
	"_blob":        true, // the content-addressed upload store
	"_enroll":      true, // the account's enrolment
}

// deviceArgument are the verbs that, in the actions listed, name the device they touch by an argument, not by the call's device:
// such a call naming no device reaches the device its argument names, which the check reads (solo names included), not the
// session started without --device. A Code Mode step's own store call reads its device's record this way (`device appearance`).
// Their other actions use that argument for something else (a run, a count, a cursor), so they keep the call device's check.
var deviceArgument = map[string]struct { //nolint:gochecknoglobals // a fixed table
	arg     string
	actions []string
}{"_session": {arg: "device", actions: []string{"get", "put", "merge", "prepared-take", "prepared-refill"}}}

// namesByArgument says whether verb's argument arg names the device the call touches, for the action args give (deviceArgument).
func namesByArgument(verb, arg string, args map[string]json.RawMessage) bool {
	by, ok := deviceArgument[verb]
	if !ok || by.arg != arg {
		return false
	}
	var action string
	return json.Unmarshal(args["action"], &action) == nil && slices.Contains(by.actions, action)
}

// DeviceFree says whether verb never touches a device (deviceFree): the custody tests read the same table.
func DeviceFree(verb string) bool { return deviceFree[verb] }

// DeviceFreeVerbs are deviceFree's verbs, sorted: a test holds each to be a verb the core serves.
func DeviceFreeVerbs() []string { return slices.Sorted(maps.Keys(deviceFree)) }

// privateRule is the refused_by of a call that lacks the key of a private device.
const privateRule = "private"

// privateRefusal is why a call may not reach a private device, or nil: the device it is sent to, and each device, agent session's
// device and run its arguments name, is reached with that device's key alone, whoever calls and whatever the verb (keyFree names the
// few that need none). One more call goes without it: a shell's `state clear --all --private`, which ends the word with the data it
// guards, so a lost key never leaves a name and its room taken for good; a page or an agent's script needs the key for that too. A word
// that cannot be read refuses, as a wrong key does.
func privateRefusal(c *Caller, w *wire.Call, verb *Verb) *Denied {
	if c.private == nil || KeyFree(verb.Name) {
		return nil
	}
	var args map[string]json.RawMessage
	_ = json.Unmarshal(w.Args, &args) // not an object: the decoder refuses the call, and no argument names a device
	ends := verb.Name == "state clear" && string(args["all"]) == "true" && string(args["private"]) == "true" &&
		!w.Origin.Restricted() && !c.RunOwnerOnly
	device := string(w.Device)
	if why := c.reach(device); why != nil && !ends {
		return shutDevice(why, device, "device "+device)
	}
	if d := leavesPrivate(verb.Name, args, device); d != nil && c.Private(device) {
		return d
	}
	for _, reach := range verb.Reaches {
		var value string
		if json.Unmarshal(args[reach.Arg], &value) != nil || value == "" {
			continue // not given, or no name: every reader of these takes a string alone
		}
		flag := string(w.Verb) + " " + reach.Flag
		switch reach.Reach {
		case schema.ReachDevice:
			if why := c.reach(value); why != nil {
				return shutDevice(why, value, "the device "+flag+" names")
			}
		case schema.ReachSession:
			its := session.DeviceOf(session.ID(value))
			if why := c.reach(its); why != nil {
				return shutDevice(why, its, "the device of the agent session "+flag+" names")
			}
		case schema.ReachRun:
			if why := c.reachRun(value); why != nil {
				return shutRun(why, "the run "+flag+" names")
			}
		case schema.ReachEvery, schema.ReachNone, schema.ReachSnapshot: // every: down's alone, which needs no key; no snapshot holds a private device's data
		}
	}
	return nil
}

// leavesPrivate is why a call may not run on a private device, with its key too: it would leave what the device saved, or the device
// itself, where no key is asked for (nil for every other call).
func leavesPrivate(verb string, args map[string]json.RawMessage, device string) *Denied {
	why, next := "", nextstep.Frostline("--device", device, "fork").Hint("a copy of the running device, private under the same key")
	switch {
	case verb == "state save":
		why = "a snapshot is open to every call of the account"
	case verb == "up" && args["state"] != nil && string(args["state"]) != "null":
		why = "--state starts from a flow's copies, which are open to every call of the account"
	case verb == "up" && string(args["exec_host"]) == "true":
		why, next = ExecHostIsOpen, nextstep.Words("start the tools' device under another name")
	default:
		return nil
	}
	return deniedPrivate("device "+device+" is private, and "+why, next)
}

func deniedPrivate(message string, step nextstep.Step) *Denied {
	return &Denied{Denial: authz.Denial{Rule: privateRule, Message: message}, Step: step}
}

// ExecHostIsOpen is why no private device is a tool device.
const ExecHostIsOpen = "--exec-host makes a device that every tool started without --device may take"

// Why a call does not reach a private device or its run: it lacks the key, or the word the run was made under has ended. A word that is
// damaged (private.ErrDamaged) and one that could not be read (any other error) are reasons of their own.
var (
	errKeyless = errors.New("private")
	errOver    = errors.New("the word has ended")
)

// shutDevice is the refusal of a call that does not reach device, for the reason reach gave; subject is the device as the call named it.
// Only a device that is private is told how its data can be thrown away: of one whose word could not be read nothing is known, and an
// ordinary device's data must not go for it.
func shutDevice(why error, device, subject string) *Denied {
	erase := "only its saved data can be thrown away, with `state clear --all --private` on device " + device // no command to run: it erases for good
	switch {
	case errors.Is(why, errKeyless):
		return deniedPrivate(subject+" is private: only a call with its key reaches it", nextstep.Words(withKey+"; without the key "+erase))
	case errors.Is(why, private.ErrDamaged):
		return deniedPrivate(subject+" is private, and the file that says which key opens it is damaged, so none does", nextstep.Words(erase))
	}
	return unreadPrivate(subject + " is private")
}

// shutRun is shutDevice for a run.
func shutRun(why error, subject string) *Denied {
	switch {
	case errors.Is(why, errKeyless):
		return deniedPrivate(subject+" is a private device's: only a call with its key reaches it", nextstep.Words(withKey))
	case errors.Is(why, errOver), errors.Is(why, private.ErrDamaged):
		return deniedPrivate(subject+" is a private device's whose word has ended or is damaged: no key opens its records", nextstep.Frostline("run", "list"))
	}
	return unreadPrivate(subject + " is a private device's")
}

// unreadPrivate is the refusal of what may be private: the check fails closed, and says that it does not know (as unreadableDenial).
func unreadPrivate(what string) *Denied {
	return deniedPrivate("whether "+what+" could not be read, so every call on it is refused until it can be",
		nextstep.Words("try the call again; if it repeats, the account cannot read its Frostline state's private folder (its open file limit, or the folder's permissions)"))
}

const withKey = "put " + private.KeyEnv + "=FILE before the command, FILE being the key's file it was started with"

// ShutRun is privateRefusal's answer from a handler that found the run itself, nil for a run the call reaches; subject is the run as the
// call named it.
func (c *Caller) ShutRun(run, subject string) *Failure {
	if why := c.reachRun(run); why != nil {
		return refusedPrivate(shutRun(why, subject))
	}
	return nil
}

func (c *Caller) shutDevice(device string) *Failure {
	if why := c.reach(device); why != nil {
		return refusedPrivate(shutDevice(why, device, "device "+device))
	}
	return nil
}

func refusedPrivate(d *Denied) *Failure {
	return Fail(ClassPermission, d.Message).WithStep(d.Step).WithText("refused_by", privateRule)
}

// keyring is what a call can do with private devices: the account's book of them, and whether the call's key opens a word. The key
// itself is in no field a reply, a log or a record could print.
type keyring struct {
	book  *private.Book
	opens func(*private.Word) bool
	key   func() string
}

// SetKey gives the call the key it was sent with ("" for none) and the account's book of private devices (nil for none).
func (c *Caller) SetKey(book *private.Book, key string) {
	if book != nil {
		c.private = &keyring{book: book, opens: func(w *private.Word) bool { return w.Opens(key) }, key: func() string { return key }}
	}
}

// Private says whether device is private, whether or not the call holds its key. A word that cannot be read counts as one.
func (c *Caller) Private(device string) bool {
	if c.private == nil || soloName(device) {
		return false
	}
	w, err := c.private.book.Word(device)
	return err != nil || w != nil
}

// Reaches says whether the call may reach device as far as privacy goes: the device is not private, or the call holds its key.
// Handlers that list devices leave out the ones it does not reach.
func (c *Caller) Reaches(device string) bool { return c.reach(device) == nil }

// reach is why the call does not reach device, nil when it does.
func (c *Caller) reach(device string) error {
	if c.private == nil || soloName(device) {
		return nil
	}
	w, err := c.private.book.Word(device)
	switch {
	case err != nil:
		return err //nolint:wrapcheck // the refusals ask which error it is
	case w != nil && !c.private.opens(w):
		return errKeyless
	}
	return nil
}

// MaybePrivate says whether nothing is known of device, because its word could not be read. No call reaches it until it can be.
func (c *Caller) MaybePrivate(device string) bool {
	why := c.reach(device)
	return why != nil && !errors.Is(why, errKeyless) && !errors.Is(why, private.ErrDamaged)
}

// ReachesRun says whether the call may read the record of run (its name, or a path to its folder): one a private device made needs
// that device's key, and after that device's word ended no key opens it. The mark is the run's own, so it holds for every way to the
// run, a session record that still names it too, whatever the device is by now.
func (c *Caller) ReachesRun(run string) bool { return c.reachRun(run) == nil }

func (c *Caller) reachRun(run string) error {
	if c.private == nil || run == "" {
		return nil
	}
	run = path.Base(path.Clean(run))
	mark, err := c.private.book.Run(run)
	if err != nil {
		return err //nolint:wrapcheck // the refusals ask which error it is
	}
	if mark != nil {
		w, err := c.private.book.Word(mark.Device)
		switch {
		case err != nil:
			return err //nolint:wrapcheck // as above
		case w == nil || w.ID != mark.ID:
			return errOver
		case !c.private.opens(w):
			return errKeyless
		}
		return nil
	}
	device, at, named := private.RunOf(run) // a launch's folder is there a moment before its record, which marks it
	if !named {
		return nil
	}
	why := c.reach(device)
	if why == nil || !errors.Is(why, errKeyless) {
		return why
	}
	if w, err := c.private.book.Word(device); err == nil && w != nil && at.Before(w.Since) {
		return nil // what it made before it was private is as open as it was
	}
	return why
}

// KeepsPrivate says whether device is private under the call's key now, and run, the one it is in, marked as made under that word: what
// `up --private` asks last, before it says ok.
func (c *Caller) KeepsPrivate(device, run string) bool {
	if c.private == nil || soloName(device) {
		return false
	}
	w, err := c.private.book.Word(device)
	if err != nil || w == nil || !c.private.opens(w) {
		return false
	}
	mark, err := c.private.book.Run(path.Base(path.Clean(run)))
	return err == nil && mark != nil && mark.ID == w.ID
}

// PrivateDevices are the names of the account's private devices; a handler shows only their number to a call without the key.
func (c *Caller) PrivateDevices() ([]string, error) {
	if c.private == nil {
		return nil, nil
	}
	return c.private.book.Devices() //nolint:wrapcheck // the book's own words
}

// StartsPrivate holds what device is, private or not, until its start has answered: `state clear --all --private` never ends the word
// of a device that is starting, which would then be open, and none is given to it. The device may have become private since the call was
// let through, so the key is asked for again.
func (c *Caller) StartsPrivate(device string) (done func(), f *Failure) {
	if c.private == nil || soloName(device) {
		return func() {}, nil
	}
	done, err := c.private.book.Starting(device)
	return c.held(device, done, err)
}

// MakesPrivate is StartsPrivate of a device that is private under the call's key from here on, before anything of its launch starts. The
// word goes again with the last start of the device when no run was made under it (private.Book.StartingUnder).
func (c *Caller) MakesPrivate(device string, now time.Time) (done func(), f *Failure) {
	switch {
	case c.private == nil:
		return nil, Fail(ClassUsage, "this core keeps no private devices")
	case c.RunOwnerOnly:
		return nil, Fail(ClassPermission, "a private device is a person's to start: an agent's call cannot make one")
	case c.private.key() == "":
		return nil, Fail(ClassUsage, "--private needs the file of a key, which came with no key: update the frostline this was typed at")
	case !ownName(device):
		return nil, Fail(ClassUsage, "a private device has "+ownNameIs).WithStep(
			nextstep.Help("up").Hint("name the device before the verb: --device NAME"))
	}
	done, err := c.private.book.StartingUnder(device, c.private.key(), now)
	return c.held(device, done, err)
}

// SharePrivate is StartsPrivate of device, a copy of from (a fork), which gets the word of from before anything is copied: a copy of a
// private device is as private as it is. The word it gave stays until loosen: called when nothing of the copy is saved, it lets the word
// go with the last start of the device, unless a run was made under it.
func (c *Caller) SharePrivate(from, device string, now time.Time) (loosen, done func(), f *Failure) {
	if !c.Private(from) {
		done, f = c.StartsPrivate(device)
		return func() {}, done, f
	}
	if !ownName(device) {
		return nil, nil, Fail(ClassUsage, "a copy of a private device is private, so it has "+ownNameIs)
	}
	gave, done, err := c.private.book.StartingAs(from, device, now)
	done, f = c.held(device, done, err)
	return func() { c.private.book.Loosen(device, gave) }, done, f
}

// held is a start of device the book let in, or why it did not.
func (c *Caller) held(device string, done func(), err error) (func(), *Failure) {
	switch {
	case errors.Is(err, private.ErrEnding):
		return nil, Fail(ClassBusy, "the saved data of device "+device+" is being erased: try again in a moment")
	case errors.Is(err, private.ErrStarting):
		return nil, Fail(ClassBusy, "device "+device+" is starting already, and not as a private device").WithStep(
			nextstep.Frostline("device", "list").Hint("give this start a name that no device has"))
	case err != nil:
		return nil, Fail(ClassDeviceFailed, "device "+device+" could not be made private, so it was not started: "+err.Error())
	}
	if f := c.shutDevice(device); f != nil {
		done()
		return nil, f
	}
	return done, nil
}

// ownName says whether device is a name a private device may have: none the runtime gives a device by itself, which a later call would
// be handed with what the private one saved.
func ownName(device string) bool {
	return !soloName(device) && device != "auto" && device != "default" && !session.IsSessionDevice(device) && !givenName.MatchString(device)
}

const ownNameIs = "a name of its own: not the device without --device, not an agent session's, and not one Frostline gives a device by itself (d1, t1, NAME-p1)"

// givenName are the names the runtime gives devices by itself: --device auto and app add take dN, a hosted test tN, a prepared device
// NAME-pN, and the two background steps of the kit theirs.
var givenName = regexp.MustCompile(`^([dt][0-9]+|.*-p[0-9]|bgcache|bgls)$`)

// EndsPrivate keeps every start of device out while its data is erased and its word ends. A device whose word could not be read is
// refused: it may be an ordinary one, whose data nobody meant.
func (c *Caller) EndsPrivate(device string) (done func(), f *Failure) {
	if c.private == nil {
		return func() {}, nil
	}
	if c.MaybePrivate(device) {
		return nil, c.shutDevice(device)
	}
	done, err := c.private.book.Ending(device)
	switch {
	case errors.Is(err, private.ErrStarting):
		return nil, Fail(ClassBusy, "device "+device+" is starting: end it first").WithStep(
			nextstep.Frostline("--device", device, "status").Hint("take it down once nobody works on it, then give the same command again"))
	case err != nil:
		return nil, Fail(ClassBusy, "the saved data of device "+device+" is being erased by another call")
	}
	return done, nil
}

// EndPrivate ends device's word: its saved data is gone.
func (c *Caller) EndPrivate(device string) error {
	if c.private == nil {
		return nil
	}
	w, err := c.private.book.Word(device)
	switch {
	case errors.Is(err, private.ErrDamaged):
		return c.private.book.Drop(device) //nolint:wrapcheck // it guards nothing any more: the data is gone
	case err != nil:
		return err //nolint:wrapcheck // the book's own words
	case w == nil:
		return nil
	}
	return c.private.book.End(device, w.ID) //nolint:wrapcheck // the book's own words
}

// MarkPrivateRun marks run as one of device's when device is private, before the run's record can be read.
func (c *Caller) MarkPrivateRun(device, run string) error {
	if c.private == nil || soloName(device) {
		return nil
	}
	w, err := c.private.book.Word(device)
	if err != nil {
		return err //nolint:wrapcheck // the book's own words
	}
	if w == nil {
		return nil
	}
	return c.private.book.MarkRun(run, private.Mark{Device: device, ID: w.ID}) //nolint:wrapcheck // the book's own words
}

// keyFree are the verbs that run on a private device without its key. Each says why.
var keyFree = map[string]string{ //nolint:gochecknoglobals // a fixed table
	"down":         "ends it, and its saved data stays private: a phone that takes the machine's memory can be ended by whoever needs it",
	"version":      "no device: the kit's own version",
	"device types": "no device: the kit's types",
	"device list":  "says how many there are, and shows the rows of those whose key it was given",
	"app add":      "no device: the account's app library",
	"app list":     "no device: the account's app library",
	"app remove":   "no device: the account's app library",
	"_blob":        "no device: the upload store",
	"_enroll":      "no device: the account's enrolment",
	"_session":     "the runtime's own steps keep the session records with it, and gc keeps the folders it names",
	"_ps":          "the runtime's own steps read the process table with it",
	"_admit":       "the runtime's own start asks for room with it, which counts devices",
}

// KeyFree says whether verb runs on a private device without its key (keyFree): the test over every verb reads the same table.
func KeyFree(verb string) bool { return keyFree[verb] != "" }

// soloName says whether a device name names the session started without --device: none, its reserved name, or its store key.
func soloName(device string) bool {
	return device == "" || device == ports.SoloDevice || device == soloStoreKey
}

// soloStoreKey is the session store's key of the session started without --device (hostfacts.SoloSessionKey).
const soloStoreKey = "@solo"

// soloRefusal is why a call of an agent (RunOwnerOnly) may not reach the session started without --device, or nil. An agent
// session's call reaches it only while that session names it (frostline mcp --device solo: role "session" in the book; an agent
// never starts it, so it never holds it as started). A call of no agent session is the person's own script run from a shell (every
// MCP and serve path carries a session), which reaches it while no agent session names it, as on a device no session owns. So does a
// script the agent's own shell runs (Caller.FromShell): it reached it before the core knew whose shell it is.
func (s *Server) soloRefusal(c *Caller, w *wire.Call) *Denied {
	if (w.Session == "" || c.FromShell()) && s.ownerless(ports.SoloDevice) {
		return nil
	}
	if w.Session != "" && s.cfg.AgentSessions != nil {
		if role, _ := s.cfg.AgentSessions.Holding(session.ID(w.Session), ports.SoloDevice); role == "session" {
			return nil
		}
	}
	if s.unreadable(ports.SoloDevice) {
		return unreadableDenial(ports.SoloDevice)
	}
	mine := "this call belongs to no agent session, and an agent session names it"
	if w.Session != "" {
		mine = "this call is agent session " + w.Session + "'s, which does not name it"
	}
	return deniedByCustody("the device started without --device (solo) is the person's, and "+mine+": an agent acts only on its own session's devices",
		nextstep.Words("use d for your own device, or d.on(\"NAME\") with a named device no other agent session owns").Hint(soloToAgent))
}

// bookName is device's name in the agent session book: the session started without --device is kept under its reserved name,
// solo, which no device can take (authz.DeviceNameError) and which the session store reads as that session.
func bookName(device string) string {
	if device == "" {
		return ports.SoloDevice
	}
	return device
}

// startedByAnother says whether device is one an agent session's run started (a claim that holds), the kind a person frees.
func (s *Server) startedByAnother(device string) bool {
	if s.cfg.AgentSessions == nil || session.IsSessionDevice(device) {
		return false
	}
	for _, owner := range s.cfg.AgentSessions.Owners(device) {
		if role, _ := s.cfg.AgentSessions.Holding(owner, device); role == "started" {
			return true
		}
	}
	return false
}

// holding is how caller's session holds device (AgentSessions.Holding); a call of no session holds every device no session owns.
func (s *Server) holding(device, caller string) (role, ends string, mine bool) {
	return holdingIn(s.ownerBook(), device, caller)
}

// unreadable says whether who owns device could not be read (session.IsUnreadable): a refusal then says so, not that another
// session owns it. Asked only of a device the check already refuses, so it adds a read only to a refusal.
func (s *Server) unreadable(device string) bool {
	book := s.ownerBook()
	return book != nil && slices.ContainsFunc(book.Owners(device), session.IsUnreadable)
}

// unreadableDenial is the custody refusal of a device whose owners could not be read: the check fails closed.
func unreadableDenial(device string) *Denied {
	return deniedByCustody("the agent session records could not be read, so who owns device "+device+" is not known: an agent's call on it is refused until they can be",
		nextstep.Words("try the call again; if it repeats, the account cannot read its Frostline state's sessions folder (its open file limit, or the folder's permissions)"))
}

// Denied is an authz refusal and its way on.
type Denied struct {
	authz.Denial
	Step nextstep.Step
}

func deniedByCustody(message string, step nextstep.Step) *Denied {
	return &Denied{Denial: authz.Denial{Rule: custodyRule, Message: message}, Step: step}
}

// soloToAgent says who can give an agent the session started without --device.
const soloToAgent = "to give an agent that device, the person starts its server with mcp --device solo"

// ownerless says whether no agent session owns device.
func (s *Server) ownerless(device string) bool { return ownerlessIn(s.ownerBook(), device) }

// OwnerBook is what custody reads of who owns a device: the agent session book (AgentSessions), or one read of it for one call
// (session.Book).
type OwnerBook interface {
	Owners(device string) []session.ID
	Holding(id session.ID, device string) (role, ends string)
	Client(device string) *session.Client
}

// ownerBook is the server's agent session book, nil for none.
func (s *Server) ownerBook() OwnerBook {
	if s.cfg.AgentSessions == nil {
		return nil
	}
	return s.cfg.AgentSessions
}

// OwnerLookups are custody's device lookup (Caller.SetCustody's holding) and agent client (Request.AgentClient) read from book: the
// server's own, on its agent session book, or a test's.
func OwnerLookups(book OwnerBook) (holding func(device, caller string) (role, ends string, mine bool), client func(device string) *session.Client) {
	return func(device, caller string) (string, string, bool) { return holdingIn(book, device, caller) },
		func(device string) *session.Client { return clientIn(book, device) }
}

// ownerPass is OwnerLookups on one read of the server's agent session book (session.Book), for a call that asks of every row
// (Request.OwnersOnce); the book itself when it cannot be read once.
func (s *Server) ownerPass() (holding func(device, caller string) (role, ends string, mine bool), client func(device string) *session.Client) {
	book := s.ownerBook()
	if once, ok := book.(interface{ Book() *session.Book }); ok {
		book = once.Book()
	}
	return OwnerLookups(book)
}

func holdingIn(book OwnerBook, device, caller string) (role, ends string, mine bool) {
	device = bookName(device)
	if caller == "" {
		return "", "", ownerlessIn(book, device)
	}
	if book == nil {
		return "", "", !foreignIn(book, device, caller)
	}
	role, ends = book.Holding(session.ID(caller), device)
	return role, ends, role != ""
}

func ownerlessIn(book OwnerBook, device string) bool {
	if _, named := session.NamedOwner(device); named {
		return false
	}
	return book == nil || len(book.Owners(device)) == 0
}

func clientIn(book OwnerBook, device string) *session.Client {
	if book == nil {
		return nil
	}
	return book.Client(device)
}

// fromShell is the record of caller's session when its agent started process pid from a shell of its own, else nil. It is asked of /proc at
// most once a call, and only by the few checks that need it.
func (s *Server) fromShell(pid int32, caller string) func() *session.Record {
	return sync.OnceValue(func() *session.Record {
		if s.cfg.ShellOf == nil || caller == "" {
			return nil
		}
		if record := s.cfg.ShellOf(int(pid)); record != nil && string(record.ID) == caller {
			return record
		}
		return nil
	})
}

// claim records a device as started by caller's session (AgentSessions.ClaimStarted); nil without a book or a session.
func (s *Server) claim(caller string, started *session.Started) error {
	if s.cfg.AgentSessions == nil || caller == "" {
		return nil
	}
	started.Name = bookName(started.Name)
	started.Owned = started.Name == ports.SoloDevice                     // never an agent's started device: only re-checked as its session's (soloRefusal)
	return s.cfg.AgentSessions.ClaimStarted(session.ID(caller), started) //nolint:wrapcheck // the store's words are the refusal's
}

// markUsed marks used the sessions a launch of device starts something of (AgentSessions.MarkUsed); nil without a book.
func (s *Server) markUsed(device, caller string) error {
	if s.cfg.AgentSessions == nil {
		return nil
	}
	return s.cfg.AgentSessions.MarkUsed(bookName(device), session.ID(caller)) //nolint:wrapcheck // the store's own words
}

// launched settles caller's claim of device with the run its launch made (AgentSessions.Launched).
func (s *Server) launched(device, caller, run string) error {
	if s.cfg.AgentSessions == nil || caller == "" {
		return nil
	}
	return s.cfg.AgentSessions.Launched(session.ID(caller), bookName(device), run) //nolint:wrapcheck // the store's own words
}

// release ends every agent session's ended claim of device a person's call wrote (AgentSessions.Release).
func (s *Server) release(device string) error {
	if s.cfg.AgentSessions == nil {
		return nil
	}
	return s.cfg.AgentSessions.Release(bookName(device)) //nolint:wrapcheck // the store's own words
}

// foreign says whether an agent session other than caller owns device and caller does not own it too. An a-ID is its named
// session's alone (session.Store.Owners).
func (s *Server) foreign(device, caller string) bool { return foreignIn(s.ownerBook(), device, caller) }

func foreignIn(book OwnerBook, device, caller string) bool {
	owners := []session.ID{}
	if named, ok := session.NamedOwner(device); ok {
		owners = append(owners, named)
	} else if book != nil {
		owners = book.Owners(device)
	}
	return len(owners) > 0 && (caller == "" || !slices.Contains(owners, session.ID(caller)))
}
