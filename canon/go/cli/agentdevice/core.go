package agentdevice

import (
	"context"
	"encoding/json"
	"errors"
	"strings"

	"frostline/domain/nextstep"
)

// Core runs one Frostline verb on the device this launch is bound to, through the caller the front uses for any call (the
// core on this machine, or serve through the launch's context). args is the verb's JSON arguments; the reply is the verb's
// JSON output and exit code. stdin, when not nil, is the call's standard input: the only way a secret reaches the core
// (type --secret reads its text there), so it is never in args, a reply or a log line.
type Core interface {
	Call(ctx context.Context, verb string, args json.RawMessage, stdin []byte) (Reply, error)
}

// Reply is a verb's exit code and the JSON it printed.
type Reply struct {
	JSON []byte
	Code int
}

// ErrFatal marks a Core error after which this launch must end: the box refused the token, the token is out of scope or
// revoked, the context was removed, or the front must update. Every lease ends and the adapter exits; no verdict is cached.
var ErrFatal = errors.New("the box no longer accepts this caller")

// coreFailure is a verb that ran and failed, as its JSON output says.
type coreFailure struct {
	Error   string `json:"error"`
	Message string `json:"message"`
	nextstep.Said
}

// hint is the failure's way on in the one line that agent-device's protocol has for it: the command, the other commands, the words for a person.
func (f *coreFailure) hint() string {
	var parts []string
	if f.Next != "" {
		parts = append(parts, f.Next)
	}
	for _, other := range f.Or {
		parts = append(parts, "or: "+other)
	}
	if f.Hint != "" {
		parts = append(parts, f.Hint)
	}
	return strings.Join(parts, "\n")
}

func failureOf(r Reply) coreFailure {
	var f coreFailure
	_ = json.Unmarshal(r.JSON, &f)
	if f.Message == "" {
		f.Message = "the device refused the command"
	}
	return f
}
