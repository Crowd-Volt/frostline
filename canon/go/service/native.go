package service

import (
	"context"
	"errors"
	"fmt"
	"slices"
	"sort"

	"frostline/service/authz"
)

// Handler serves one Go verb. The Reply is what the caller hears: its exit code, its typed result and the error object of
// a refusal or failure the handler renders in the CLI's words. A returned error is what the handler could not turn into a
// reply: the pipeline answers it as a device failure with a fixed message and logs the cause (a *wire.Error is answered
// as it is). A panic is answered the same way.
type Handler func(ctx context.Context, req *Request) (Reply, error)

// Repeat declares what sending the same call twice does. Every Go verb declares one, because the core adds no repeat
// refusal of its own: a call id is minted per call, so a repeat reaches the handler, and the verb is what makes it safe.
type Repeat uint8

// The repeat semantics. The zero value is not one: a verb that declares none cannot register.
const (
	// RepeatNone is a verb that has not declared its repeat semantics.
	RepeatNone Repeat = iota
	// ReadOnly changes nothing: a repeat reads again.
	ReadOnly
	// Converges changes state to a value that repeating the call leaves as it is (a set, a clear, an upload resumed by digest
	// and offset, an invitation redeemed once in the store).
	Converges
	// Journaled injects at most once: the tap's journal answers a repeated call with the first call's receipt.
	Journaled
)

func (r Repeat) String() string {
	switch r {
	case RepeatNone:
	case ReadOnly:
		return "read-only"
	case Converges:
		return "converges"
	case Journaled:
		return "journaled"
	}
	return "none"
}

// Gate says how the permission stage lets a call reach the verb's handler.
type Gate uint8

// The gates. The zero value is not one.
const (
	// GateNone is a verb that has not declared its gate.
	GateNone Gate = iota
	// GrantRequired runs the handler only on a positive grant from authz.Decide (and again at commit time). A deferral is the
	// Python CLI's to decide, never a Go allowance.
	GrantRequired
	// LateRead is a device read whose gate depends on the session's own records (authz.LateReadGate): authz defers it, and the
	// handler applies the read gate itself against the host records. It may run on a deferral.
	LateRead
	// LateWrite is a verb that starts or restarts an app (up, relaunch): authz decides what it can and defers what needs the
	// device's live state (a device nobody has started, a slot another account may claim). The handler runs on a deferral too,
	// and its first host step is the Python CLI's own device check as the caller (frostline_users.device_check), before anything
	// is changed: it refuses what authz would have, with the same words. A denial stays a denial.
	LateWrite
)

func (g Gate) String() string {
	switch g {
	case GateNone:
	case GrantRequired:
		return "grant"
	case LateWrite:
		return "late-write"
	case LateRead:
		return "late-read"
	}
	return "none"
}

// Route decides, per call and after the caller is authorised, which implementation serves a verb whose manifest says go:
// ImplLegacy sends this call to the Python CLI (class, deadline and the commit check follow the route). An error refuses the
// call as a usage error. granted is true only for a positive grant, not a deferral.
type Route func(args Args, granted bool, env map[string]string) (Impl, error)

// Native is the one contract of a Go verb: its name, what a repeated call does, how a call reaches it and the handler.
// Every Go verb is registered once, in a Natives; the pipeline (pipeline.go) is the only caller of Handle.
type Native struct {
	// Handle serves one call.
	Handle Handler
	// Route, when set, lets one call choose the Python CLI (the tap's fallbacks). Without it the Go handler serves every call.
	Route Route
	// NothingRunning, when set, is the answer to a member's call on their default device when nothing was ever started there: the
	// device has no owner yet, so the call has no grant, and "no app is running" is what it needs to hear (the input verbs).
	NothingRunning func(*Request) Reply
	// Usage is the verb's check of its own arguments that needs no device state (a range, a conflict of options, a malformed value): it
	// returns the usage refusal in the verb's own words, or nil. The server runs it right after the arguments are decoded, before the
	// permission stage (authz), the read stage and the queue, so a wrong call is a usage error on a device nobody has started too (the
	// gates answer no-session or a permission refusal for that device otherwise). A verb the read stage refuses (ReadRefused) must
	// declare one; NoUsage is the declaration of a verb with nothing to check before the device.
	Usage func(Args) *Failure
	// EveryDevice reports a call that, when it names no device, means every device of the caller (`down --all`): the scope stage
	// picks no device for it, authz grants it without one (a Code Mode run is still refused), and the handler alone decides which
	// devices it touches, so it must scope them to the caller.
	EveryDevice func(Args) bool
	// LiveWhen makes a call of the verb act on the live device as OnLiveDevice does, for the calls it says yes to (a snapshot with no
	// action takes the session's threads; its actions on saved data act on the caller's own device).
	LiveWhen func(Args) bool
	// Name is the verb, as the manifest names it.
	Name string
	// Repeat is what the same call sent twice does.
	Repeat Repeat
	// Gate is how a call reaches Handle.
	Gate Gate
	// Read is how the pipeline's read stage treats the call before Handle (readgate.go). A LateRead verb must declare one; a verb
	// that is granted by authz.Decide may declare ReadRefused as a second check on the device's session.
	Read ReadPolicy
	// Concurrent lets the verb's calls share their device with the others, as the legacy verbs do: it keeps its own locks, and a
	// `down` must be able to stop a launch in the middle of its wait.
	Concurrent bool
	// OnLiveDevice marks the verbs frostline_core.ACTS_ON_LIVE_DEVICE names: a member's call that names no device runs on the
	// one device they have up, else on their default device (the scope stage).
	OnLiveDevice bool
	// OwnDevice marks a verb that, named no device, means the caller's own default device on a team box (stock `_DEV_ARG =
	// USERS.default_device(CALLER)`), and never the solo session: `up`. Unlike OnLiveDevice it does not follow the one device the
	// caller has up, and two devices up do not refuse it: a plain `up` takes the default device, as it always did.
	OwnDevice bool
	// NothingRunningNamed extends NothingRunning to a device the call names, not only the default one: a stop of a device that was
	// never started says there is no session there (as stock `down` did), for a member's own namespace and an admin's alike.
	NothingRunningNamed bool
	// StartScoped limits NothingRunning to a device the caller may start (their own names and namespace), as stock `forward` and
	// `up` did for a device nobody owns yet: a member's answer about a never-started device they could not start is a refusal.
	StartScoped bool
}

// NoUsage is the Usage of a verb whose arguments are all judged against the device (nothing to refuse before the read stage).
func NoUsage(Args) *Failure { return nil }

// ErrNative is a registration the pipeline refuses to build.
var ErrNative = errors.New("native verb")

// Natives is the registry of the Go verbs. It is built once at start and read only after.
type Natives struct {
	verbs map[string]Native
}

// NewNatives builds the registry. It refuses a verb that is registered twice or has no handler, repeat semantics or gate,
// a gate that disagrees with authz (a late read is exactly authz.LateReadGate), and a read-only declaration that
// disagrees with authz.IsRead: a verb that changes state cannot register as read-only, and a read cannot declare it
// changes state.
func NewNatives(verbs ...Native) (*Natives, error) {
	n := &Natives{verbs: make(map[string]Native, len(verbs))}
	for _, v := range verbs {
		switch {
		case v.Name == "":
			return nil, fmt.Errorf("%w: a verb with no name", ErrNative)
		case n.verbs[v.Name].Name != "":
			return nil, fmt.Errorf("%w: %s is registered twice", ErrNative, v.Name)
		case v.Handle == nil:
			return nil, fmt.Errorf("%w: %s has no handler", ErrNative, v.Name)
		case v.Repeat == RepeatNone || v.Repeat > Journaled:
			return nil, fmt.Errorf("%w: %s declares no repeat semantics", ErrNative, v.Name)
		case v.Gate == GateNone || v.Gate > LateWrite:
			return nil, fmt.Errorf("%w: %s declares no gate", ErrNative, v.Name)
		case v.Gate == LateWrite && authz.LateReadGate(v.Name):
			return nil, fmt.Errorf("%w: %s is a read and cannot take the late write gate", ErrNative, v.Name)
		case v.Read > ReadOwn:
			return nil, fmt.Errorf("%w: %s declares an unknown read policy", ErrNative, v.Name)
		case v.Read == ReadRefused && v.Usage == nil:
			return nil, fmt.Errorf("%w: %s is a read the stage refuses and declares no usage check (the order is usage, then read)", ErrNative, v.Name)
		case v.Gate == LateRead && v.Read == ReadUndeclared:
			return nil, fmt.Errorf("%w: %s is a late read and declares no read policy", ErrNative, v.Name)
		case v.Gate != LateRead && v.Read != ReadUndeclared && v.Read != ReadRefused:
			return nil, fmt.Errorf("%w: %s declares read policy %s without the late read gate", ErrNative, v.Name, v.Read)
		case (v.Gate == LateRead) != authz.LateReadGate(v.Name):
			return nil, fmt.Errorf("%w: %s declares gate %s, which disagrees with authz.LateReadGate", ErrNative, v.Name, v.Gate)
		case (v.Repeat == ReadOnly) != authz.IsRead(v.Name):
			return nil, fmt.Errorf("%w: %s declares %s, which disagrees with authz.IsRead", ErrNative, v.Name, v.Repeat)
		}
		n.verbs[v.Name] = v
	}
	return n, nil
}

// Lookup is the registered verb. A nil registry holds none.
func (n *Natives) Lookup(name string) (Native, bool) {
	if n == nil {
		return Native{}, false
	}
	v, ok := n.verbs[name]
	return v, ok
}

// Names are the registered verbs, sorted.
func (n *Natives) Names() []string {
	if n == nil {
		return nil
	}
	names := make([]string, 0, len(n.verbs))
	for name := range n.verbs {
		names = append(names, name)
	}
	sort.Strings(names)
	return names
}

// Verbs are the registrations, sorted by name (a copy).
func (n *Natives) Verbs() []Native {
	out := make([]Native, 0, len(n.Names()))
	for _, name := range n.Names() {
		out = append(out, n.verbs[name])
	}
	return slices.Clone(out)
}

// Family is the verbs one package serves, registered together: a package builds its handlers from its own dependencies and declares
// every verb's policy (repeat, gate, read policy, scope) on the verb itself. NewFamilies is the one place they meet the registry, and
// it refuses a verb whose declaration is not valid, naming the family that declared it.
type Family struct {
	// Name is the package, in the words a refusal uses.
	Name  string
	Verbs []Native
}

// ErrFamily is a family the registry refuses to build.
var ErrFamily = errors.New("verb family")

// NewFamilies builds the registry of the Go verbs from the families that serve them. A verb served by two families, or by one that
// has no name, is refused as every invalid declaration is (NewNatives), and the refusal names the family.
func NewFamilies(families ...Family) (*Natives, error) {
	var verbs []Native
	owner := map[string]string{}
	for _, f := range families {
		if f.Name == "" {
			return nil, fmt.Errorf("%w: a family with no name", ErrFamily)
		}
		for _, v := range f.Verbs {
			if other, taken := owner[v.Name]; taken && v.Name != "" {
				return nil, fmt.Errorf("%w: %s is served by both %s and %s", ErrFamily, v.Name, other, f.Name)
			}
			owner[v.Name] = f.Name
			if _, err := NewNatives(v); err != nil {
				return nil, fmt.Errorf("%s: %w", f.Name, err)
			}
			verbs = append(verbs, v)
		}
	}
	return NewNatives(verbs...)
}
