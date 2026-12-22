package callerio

import (
	"crypto/rand"
	"encoding/json"

	"frostline/api/wire"
	"frostline/domain/lifecycle"
)

// Receipt is the front's part in letting go of a recording its caller waited for. The box names the recording in an event and keeps it
// until this front says, in a call of its own, that the files are written: bytes in a pipe, or an output that was announced, prove
// nothing about the caller's disk. A core that names none (an older one) is told nothing.
type Receipt struct{ instance string }

// Event reads the name out of a call's events.
func (r *Receipt) Event(event wire.Event) error {
	var said struct {
		Instance string `json:"instance"`
	}
	if event.Kind == wire.EventTake && json.Unmarshal(event.Data, &said) == nil {
		r.instance = said.Instance
	}
	return nil
}

// Settle ends the call that recorded. With the files written it tells the box so (send makes the call; when that fails the box only keeps
// the recording longer). Without them it answers the next step that returns the recording, "" when the box named none. contextName is
// the context the call went through, "" for the core on this machine.
func (r *Receipt) Settle(call *wire.Call, written bool, contextName string, send func(*wire.Call)) string {
	var args struct {
		Out string `json:"out"`
	}
	if r.instance == "" || json.Unmarshal(call.Args, &args) != nil || args.Out == "" {
		return ""
	}
	if !written {
		command := "frostline "
		if contextName != "" {
			command += "--context " + lifecycle.ShellQuote(contextName) + " "
		}
		command += "record --stop " + lifecycle.ShellQuote(args.Out)
		if call.Device != "" {
			command += " --device " + string(call.Device)
		}
		return command + "   (returns what the box has of the recording, until the device starts again)"
	}
	word, err := json.Marshal(map[string]string{"out": args.Out, "received": r.instance})
	if err != nil {
		return ""
	}
	say := *call
	say.ID, say.Args, say.Output = wire.CallID(rand.Text()), word, wire.OutputJSON
	say.FDs, say.FlowEnv, say.LaunchSecrets = nil, nil, nil
	send(&say)
	return ""
}
