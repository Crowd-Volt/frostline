package callerio

import (
	"context"
	"crypto/rand"
	"encoding/json"
	"time"

	"frostline/api/wire"
	"frostline/domain/nextstep"
	"frostline/internal/sampler"
)

// receiptPause is how long the front waits before it repeats a word that found the recording in use.
const receiptPause = 100 * time.Millisecond

// Receipt is the front's part in letting go of a recording its caller waited for. The box names the recording in an event and keeps it
// until this front says, in a call of its own, that the files are on this machine's disk: bytes in a pipe, or an output that was
// announced, prove nothing about it. A core that names none (an older one) is told nothing.
type Receipt struct {
	// Transfer writes the recording: once the box named it, no sooner than its files are on the disk is it written.
	Transfer *Transfer
	instance string
	back     nextstep.Step
}

// Back is the next step where Settle says that the box kept the recording: the call that returns it.
func (r *Receipt) Back() nextstep.Step { return r.back }

// Event reads the name out of a call's events.
func (r *Receipt) Event(event wire.Event) error {
	var said struct {
		Instance string `json:"instance"`
	}
	if event.Kind == wire.EventTake && json.Unmarshal(event.Data, &said) == nil {
		r.instance, r.Transfer.disk = said.Instance, toDisk
	}
	return nil
}

// Settle ends the call that recorded, within ctx. With the files written it tells the box so (send makes the call), again while the
// box has the recording in use; kept is then "" and note, if any, says that the box still has its copy. Without them kept is the command
// that returns the recording (Back is the step). Both are "" when the box named none. contextName is the context the call went through, "" for the core on
// this machine.
func (r *Receipt) Settle(ctx context.Context, call *wire.Call, written bool, contextName string,
	send func(context.Context, *wire.Call) (wire.Exit, error)) (kept, note string) {
	var args struct {
		Out string `json:"out"`
	}
	if r.instance == "" || json.Unmarshal(call.Args, &args) != nil || args.Out == "" {
		return "", ""
	}
	var words []string
	if contextName != "" {
		words = append(words, "--context", contextName)
	}
	if call.Device != "" {
		words = append(words, "--device", string(call.Device))
	}
	r.back = nextstep.Frostline(append(words, "record", "--stop", args.Out)...).
		Hint("it returns what the box has of the recording, until the device starts again")
	command := r.back.Said("").Next
	if !written {
		return command, ""
	}
	word, err := json.Marshal(map[string]string{"out": args.Out, "received": r.instance})
	if err != nil {
		return "", ""
	}
	say := *call
	say.Args, say.Output = word, wire.OutputJSON
	say.FDs, say.FlowEnv, say.LaunchSecrets = nil, nil, nil
	note = "the recording is written, and the box keeps a copy until the device starts again: it could not be told. To free that room now: " + command
	_ = sampler.Until(ctx, sampler.Retry, receiptPause, func(ctx context.Context) (bool, error) {
		say.ID = wire.CallID(rand.Text()) // serve refuses an id it has seen
		exit, sendErr := send(ctx, &say)
		if sendErr == nil && (exit.Code == 0 || exit.Error != nil && exit.Error.Code == wire.CodeUsage) {
			note = "" // let go of, or not there any more
		}
		busy := sendErr == nil && exit.Error != nil && exit.Error.Code == wire.CodeBusy
		return !busy, nil //nolint:nilerr // a word that could not be said ends the tries: note says so
	})
	return "", note
}
