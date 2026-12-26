package inputverbs

// What the tap and the other input verbs share: the settle windows, the effect a reply reports, the run records and the CLI's
// failure objects.

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"frostline/api/wire"
	"frostline/domain/status"
	"frostline/service"
	"strconv"
	"time"
	"unicode/utf8"

	"frostline/domain/locator"
	"frostline/domain/model"
	"frostline/domain/nextstep"
	"frostline/domain/observe"
	"frostline/ports"
	"frostline/schema"
	tapservice "frostline/service/tap"
)

// inputFailure answers a failure of an input call: the object the Python tap prints (the call log keeps it), in a terminal the sentence and the
// next step, and the typed error that names the request, its error and its next step.
func inputFailure(call *service.Request, f *service.Failure, body json.RawMessage) service.Reply {
	f.Body, f.OnStdout = body, true
	f.Data, _ = json.Marshal(struct {
		ID    model.RequestID `json:"id"`
		Error string          `json:"error"`
		nextstep.Said
	}{call.RequestID, f.Public(), f.For(call.Device).Said()})
	return f.Reply(call, status.UnicodeMarks)
}

// sayNext writes a next step into a reply that is built key by key.
func sayNext(set func(key string, value any), said nextstep.Said) {
	if said.Next != "" {
		set("next", said.Next)
	}
	if said.Hint != "" {
		set("hint", said.Hint)
	}
	if len(said.Or) != 0 {
		set("or", said.Or)
	}
}

// notThere is the way on after a search for label that found nothing: see what is there, or wait for it.
func notThere(label string, contains bool) nextstep.Step {
	options := []string{"--timeout", "10"}
	if contains {
		options = append(options, "--contains")
	}
	return nextstep.OfKind("not-found", "").Or(observe.Asking("wait", label, options...))
}

// framesNext is the way on after a point that is not on the screen.
func framesNext() nextstep.Step {
	return nextstep.Frostline("look").Hint("the frames of what is on the screen, in points")
}

// inPoints is the call again after its numbers were read as pixels of a 3x picture.
func inPoints(verb string, numbers []string, scale int) nextstep.Step {
	return nextstep.Frostline(append([]string{verb}, numbers...)...).Hint(fmt.Sprintf("the pixels divided by %d; look gives points", scale))
}

// codeOf is the wire code of an input failure named kind: the few that are not a device failure.
func codeOf(kind string) wire.Code {
	switch kind {
	case "timeout":
		return wire.CodeDeadline
	case "no-session":
		return wire.CodeNoSession
	case "stale-session":
		return wire.CodeStaleSession
	case "usage":
		return wire.CodeUsage
	}
	return wire.CodeDeviceFailure
}

// commandOf is the verb a reply's "cmd" names.
func commandOf(call *service.Request) string {
	if call.Verb == "" {
		return "tap"
	}
	return string(call.Verb)
}

// typedArgs is a call's decoded arguments, as the verb's own type.
func typedArgs[T any, P interface {
	*T
	schema.Arguments
}](args service.Args) (P, bool) {
	typed, ok := service.TypedArguments(args).(P)
	return typed, ok && typed != nil
}

// arrived corrects an effect for a change that showed only after the settle had ended: the screen did change, the tree did,
// and it is another screen, so nothing the effect said about no effect or a stale screen holds.
func arrived(watched *Watched) {
	if watched == nil || watched.Effect == nil {
		return
	}
	effect, yes := watched.Effect, true
	effect.ScreenChanged, effect.TreeChanged, effect.Navigated = true, &yes, &yes
	effect.ScreenMayBeStale, effect.Note, effect.Check = false, "", ""
}

// screenBefore is the screen before the input: the one the target was just picked from, when the verb kept it, else a read.
func screenBefore(ctx context.Context, device *tapservice.Call) *tapservice.Screen {
	if kept := device.Before; kept != nil {
		device.Before = nil
		return kept
	}
	return readScreen(ctx, device)
}

// armSettle readies an admitted input that waits for the screen: it reads the screen before the input, sets the settle's
// windows and takes the baseline observation. The screen is nil when the tree cannot be read; the effect then says
// "unknown". It returns what the reads cost the device.
func armSettle(ctx context.Context, device *tapservice.Call) (*tapservice.Screen, model.HostDurationNS, error) {
	began := time.Now()
	if err := configureSettle(device); err != nil {
		return nil, 0, err
	}
	// The tree and the display baseline are read at once: they are different reads of the resident, and each is about 20-30 ms.
	screen := make(chan *tapservice.Screen, 1)
	go func() { screen <- screenBefore(ctx, device) }()
	probe := ports.EvidenceRequest{Session: device.Snapshot.Session, AppEpoch: device.Snapshot.AppEpoch,
		Channels: ports.ChannelSet(ports.ChannelActivity, ports.ChannelLayerHash), Render: device.Render}
	if evidence, err := device.Device.Observe(ctx, probe, device.Budget); err == nil {
		if presented, observed := evidence.(model.Presented); observed && model.ValidateObservation(presented) == nil {
			device.Baseline = &presented
		}
	}
	return <-screen, model.HostDurationNS(time.Since(began)), nil
}

// watchEffect builds what the reply says after the settle ended. explain adds effect.navigated_by.
func watchEffect(ctx context.Context, runner *tapservice.Runner, device *tapservice.Call, result *tapservice.Result,
	before *tapservice.Screen, explain bool) *Watched {
	input := model.TapArgs{} // a swipe or a key aims at no element
	return watchedEffect(ctx, runner, device, &input, result, before, explain)
}

// unchanged reports whether neither the screen nor the tree showed an effect.
func unchanged(watched *Watched) bool {
	return watched != nil && watched.Effect != nil && !watched.Effect.ScreenChanged && !is(watched.Effect.TreeChanged)
}

// setEffectNote replaces what the reply says about an input that showed no effect.
func setEffectNote(watched *Watched, note string) {
	if watched != nil && watched.Effect != nil {
		watched.Effect.Note = note
	}
}

// effectNote is the effect's note.
func effectNote(watched *Watched) string {
	if watched == nil || watched.Effect == nil {
		return ""
	}
	return watched.Effect.Note
}

// lateDrawOf is the part of the settle spent watching a screen that had not drawn yet.
func lateDrawOf(watched *Watched) time.Duration {
	if watched == nil {
		return 0
	}
	return watched.lateDraw
}

// TypedEcho is what the run's record keeps of a type: Text is the typed text, empty for a secret, and Scope finds the one
// surface it went into, given the record's salt (nil: the screen after it was not read).
type TypedEcho struct {
	Scope func(salt string) *observe.TypedScope
	Text  string
}

// KeepTypedAction is keepAction for `type`: the record also fingerprints the typed text (remember_action), and a type does
// not carry an earlier one's.
func KeepTypedAction(ctx context.Context, device *tapservice.Call, before *tapservice.Screen, echo *TypedEcho) {
	if device.Records == nil {
		return
	}
	var names []locator.Named
	if before != nil {
		names = before.Named
	}
	_ = device.Records.KeepAction(ctx, withUnread(typedRecord(names, before != nil, echo, randomSalt()), before))
}

// typedRecord is the bytes json.dump writes for a type's record.
func typedRecord(named []locator.Named, known bool, echo *TypedEcho, salt string) []byte {
	var out bytes.Buffer
	out.WriteString(`{"before": `)
	if known {
		writeCounts(&out, named, salt)
	} else {
		out.WriteString("null")
	}
	out.WriteString(`, "salt": `)
	observe.WritePyString(&out, salt)
	if echo.Text != "" {
		value := observe.FoldLabel(echo.Text)
		out.WriteString(`, "echo": [` + strconv.Itoa(utf8.RuneCountInString(value)) + `, "` +
			observe.EvidenceDigest(salt, value) + `"]`)
	}
	out.WriteString(`, "kind": "type"`)
	if echo.Scope != nil {
		if scope := echo.Scope(salt); scope != nil {
			if raw, err := json.Marshal(scope); err == nil {
				out.WriteString(`, "typed_scope": `)
				out.Write(raw)
			}
		}
	}
	out.WriteString("}")
	return out.Bytes()
}
