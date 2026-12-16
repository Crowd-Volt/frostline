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

// Route decides, per call, which implementation serves a verb whose manifest says go:
// ImplLegacy sends this call to the Python CLI (class, deadline and the commit check follow the route). An error refuses the
// call as a usage error.
type Route func(args Args, env map[string]string) (Impl, error)

// Native is the one contract of a Go verb: its name, what a repeated call does, how a call reaches it and the handler.
// Every Go verb is registered once, in a Natives; the pipeline (pipeline.go) is the only caller of Handle.
type Native struct {
	// Handle serves one call.
	Handle Handler
	// Route, when set, lets one call choose the Python CLI (the tap's fallbacks). Without it the Go handler serves every call.
	Route Route
	// Usage is the verb's check of its own arguments that needs no device state (a range, a conflict of options, a malformed value): it
	// returns the usage refusal in the verb's own words, or nil. The server runs it right after the arguments are decoded, before the
	// read stage and the queue, so a wrong call is a usage error on a device nobody has started too. A verb that reads a device's
	// screen declares one; NoUsage is the declaration of a verb with nothing to check before the device.
	Usage func(Args) *Failure
	// Name is the verb, as the manifest names it.
	Name string
	// Repeat is what the same call sent twice does.
	Repeat Repeat
	// ReadsSession makes the pipeline read the session record of the device the call names (the solo session when it names none) before the
	// handler, and hand it over as Request.Read (status).
	ReadsSession bool
	// Concurrent lets the verb's calls share their device with the others, as the legacy verbs do: it keeps its own locks, and a
	// `down` must be able to stop a launch in the middle of its wait.
	Concurrent bool
	// Stream says the verb writes its own records to stdout, bytes among them (`live`): a --json caller's lines are not stamped
	// with the reply schema, so no record is held back waiting for a newline.
	Stream bool
}

// Part is the share of one verb that another family serves: the calls Is says yes to go to Handle, and Usage is that share's check of
// its own arguments (nil: none). It is how a verb whose forms live in different families is one verb to the caller (wait: the
// host conditions are the lifecycle family's, the label and --still forms the observe family's). Is must fail closed: a call it
// cannot classify is the part's, whose handler words the refusal.
type Part struct {
	Is     func(Args) bool
	Handle Handler
	Usage  func(Args) *Failure
}

// NoUsage is the Usage of a verb whose arguments are all judged against the device (nothing to refuse before the read stage).
func NoUsage(Args) *Failure { return nil }

// ErrNative is a registration the pipeline refuses to build.
var ErrNative = errors.New("native verb")

// Natives is the registry of the Go verbs. It is built once at start and read only after.
type Natives struct {
	verbs  map[string]Native
	starts []func(ctx context.Context)
}

// Start runs, one after another, the work every family asked to do before the core serves (Family.Start). ctx is the core's own:
// work a start leaves running (in its own goroutine) ends with it.
func (n *Natives) Start(ctx context.Context) {
	for _, start := range n.starts {
		start(ctx)
	}
}

// NewNatives builds the registry. It refuses a verb that is registered twice or has no handler or repeat semantics, and a
// read-only declaration that disagrees with authz.IsRead: a verb that changes state cannot register as read-only, and a read cannot declare it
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
	// Start is work the family does once, before the core serves (what a core that ended may have left: a frozen device, a run's
	// device). It returns quickly: what takes longer runs in its own goroutine. Nil for none.
	Start func(ctx context.Context)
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
	var starts []func(context.Context)
	owner := map[string]string{}
	for _, f := range families {
		if f.Start != nil {
			starts = append(starts, f.Start)
		}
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
	natives, err := NewNatives(verbs...)
	if err != nil {
		return nil, err
	}
	natives.starts = starts
	return natives, nil
}
