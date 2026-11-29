package ports

import (
	"context"
	"encoding/json"
	"time"

	"frostline/domain/model"
	"frostline/domain/observe"
)

// TypingTree is one read of the screen's tree through the observer's text channel, hosted view services' nodes after the
// app's, in display points. Caps is what the observer says it can do.
type TypingTree struct {
	Caps      []string
	Nodes     []observe.Node
	Truncated bool
}

// Typist is what `type` asks one device's in-app observer, and what only the host can say while it types. It is opened for
// one call. A read that fails is a *ReadError.
type Typist interface {
	// Ask sends one text command (query, caret, type) and returns its answer. forget removes the command and its answer once
	// read, so a field's text does not stay in the guest's mailbox.
	Ask(ctx context.Context, verb, argument string, wait time.Duration, forget bool) (json.RawMessage, error)
	// Tree reads the tree through the text channel: argument is the observer's tree options. With pid above zero only that
	// hosted process is read.
	Tree(ctx context.Context, argument string, pid int, forget bool) (TypingTree, error)
	// ForgetPlan removes the files of an input plan that typed a secret; zero removes every plan's.
	ForgetPlan(ctx context.Context, plan model.PlanID)
	// MainThreadWait is how long the app's main thread has waited for a CPU so far, false when that cannot be read.
	MainThreadWait(ctx context.Context) (time.Duration, bool)
	// DevicesUp is how many sessions on this host have not ended and have a live supervisor, the host's own aside.
	DevicesUp(ctx context.Context) (int, error)
	Close()
}

// TypistOpener opens the typist of a device (empty: the caller's default).
type TypistOpener func(ctx context.Context, device model.DeviceID) (Typist, error)
