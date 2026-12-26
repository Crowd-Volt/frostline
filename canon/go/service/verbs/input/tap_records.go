package inputverbs

import (
	"bytes"
	"context"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"slices"
	"strconv"
	"strings"
	"time"

	"frostline/api/wire"
	"frostline/domain/locator"
	"frostline/domain/model"
	"frostline/domain/nextstep"
	"frostline/domain/observe"
	"frostline/domain/status"
	"frostline/service"
	tapservice "frostline/service/tap"
)

// What the tap leaves in the run besides its input, and that other verbs read: the run's last-action record (a document of the
// store, ports.RunLastAction; it was Python's remember_action: wait --new and the typed-echo filter read it) and the answer
// for a device whose app has exited (frostline_core._raise_if_app_exited). The tap handler calls tapAppExited before it injects and tapKeepAction after. The
// run's call record, agent-calls.jsonl, is the call log's (service/calllog): one row per tap, from the reply the handler sets
// in service.Reply.Row.

// tapAppExited answers a tap on a device whose app has exited, before anything is sent. It is nil while the app runs, and when the
// target bound no records.
func tapAppExited(ctx context.Context, call *service.Request, start time.Time, device *tapservice.Call) *service.Reply {
	if device.Records == nil {
		return nil
	}
	exit := device.Records.AppExit(ctx)
	if exit == nil {
		return nil
	}
	out := tapGone(call, start, exit)
	return &out
}

// tapGoneNext is the way on for an exit nothing else explains (frostline_runs.app_gone).
func tapGoneNext() nextstep.Step {
	return nextstep.Frostline("autopsy").Hint("autopsy says why it exited, logs shows its last lines; then relaunch starts it again").
		Or(nextstep.Frostline("logs", "--native", "--tail", "40"), nextstep.Frostline("relaunch"))
}

// tapWatchdogNext is the way on for an exit by the render watchdog (frostline_runs.WATCHDOG_NEXT).
func tapWatchdogNext() nextstep.Step {
	return nextstep.Frostline("device", "list").Hint("run fewer devices, takes or builds at once on this machine, then relaunch; autopsy shows the evidence").
		Or(nextstep.Frostline("relaunch"), nextstep.Frostline("autopsy"))
}

// tapGoneReply is the reply Python's Fail('gone', ...) makes: the answer's own keys first, then ok, cmd, error, message, ms.
//
//nolint:govet // field order is part of the recorded CLI JSON stream.
type tapGoneReply struct {
	Why      string          `json:"why"`
	KilledBy string          `json:"killed_by,omitempty"`
	PID      int64           `json:"pid"`
	AppExit  json.RawMessage `json:"app_exit"`
	nextstep.Said
	OK      bool    `json:"ok"`
	Command string  `json:"cmd"`
	Error   string  `json:"error"`
	Message string  `json:"message"`
	Millis  float64 `json:"ms"`
}

// tapGoneExit is the part of the supervisor's account of an exit that the answer words.
type tapGoneExit struct {
	Status   *int64 `json:"exit_status"`
	Watchdog *struct {
		Budget *int64 `json:"budget_s"`
		Stall  *int64 `json:"stall_pct"`
	} `json:"watchdog"`
	Signal   string `json:"exit_signal"`
	KilledBy string `json:"killed_by"`
}

// tapGone is the `gone` answer: exit status 6, a stale-session error before anything was sent.
func tapGone(call *service.Request, start time.Time, exit *tapservice.AppExit) service.Reply {
	var account tapGoneExit
	record := exit.Record
	if len(record) == 0 || json.Unmarshal(record, &account) != nil {
		account = tapGoneExit{}
		record, _ = json.Marshal(struct {
			ObservedAt string `json:"observed_at"`
			PID        int64  `json:"pid"`
		}{time.Now().UTC().Format("2006-01-02T15:04:05Z"), exit.PID})
	}
	how := account.Signal
	if account.Status != nil {
		how = fmt.Sprintf("exit status %d", *account.Status)
	}
	detail := ""
	if how != "" {
		detail = " (" + how + ")"
	}
	reply := tapGoneReply{Why: "app-exited", PID: exit.PID, AppExit: record, Command: commandOf(call), Error: "gone",
		Message: fmt.Sprintf("the app (pid %d) exited while the session stayed up%s", exit.PID, detail),
		Millis:  float64(time.Since(start)) / float64(time.Millisecond)}
	next := tapGoneNext()
	reason := observe.AbortReason(record) // density-5: the abort's reason the supervisor recorded, said as Python's app_gone says it
	if account.KilledBy == "render-watchdog" && account.Watchdog != nil {
		budget := int64(25) // the calm budget, when the log named none
		if account.Watchdog.Budget != nil {
			budget = *account.Watchdog.Budget
		}
		stall := ""
		if account.Watchdog.Stall != nil {
			stall = fmt.Sprintf(" (host stall %d%% when it was armed)", *account.Watchdog.Stall)
		}
		reply.KilledBy, next = "render-watchdog", tapWatchdogNext()
		reply.Message += fmt.Sprintf(": Frostline's render watchdog killed the device's DisplayHost, not your app: no frame finished within its "+
			"%d s budget%s. The host was too busy (or a render hung)", budget, stall)
		if reason != "" {
			reply.Message += "; " + observe.AbortedAlsoText(reason)
		}
	} else if reason != "" {
		reply.Message += ": " + observe.AbortedText(reason)
	}
	id, _ := json.Marshal(struct {
		ID model.RequestID `json:"id"`
	}{call.RequestID})
	f := service.FailCode(wire.CodeStaleSession, reply.Message)
	f.Class, f.Phase, f.Data, f.Step = service.ClassGone, model.StagePlan.String(), id, next
	reply.Said = next.Said(string(call.Device))
	f.Body, _ = json.Marshal(&reply) // the reply the Python tap prints; the call log keeps it
	f.OnStdout = true
	return f.Reply(call, status.UnicodeMarks)
}

// tapKeepAction writes the run's last-action record for the tap that was just sent (frostline_core.remember_action with
// carry_echo and kind "tap"). before is the screen the tap read before it sent the input, nil when it read none. It is best
// effort: a record that cannot be kept never fails the tap.
func tapKeepAction(ctx context.Context, device *tapservice.Call, input *model.TapArgs, before *tapservice.Screen) {
	target := tapTarget(input.Point, device.Geometry)
	keepAction(ctx, device, "tap", &target, before)
}

// keepAction writes the run's last-action record for an input of the named kind. target is the point it ended at, in
// display points; nil for an input that has none (keys).
func keepAction(ctx context.Context, device *tapservice.Call, kind string, target *[2]float64, before *tapservice.Screen) {
	if device.Records == nil {
		return
	}
	var names []locator.Named
	if before != nil {
		names = before.Named
	}
	body := actionRecord(names, before != nil, device.Records.LastAction(ctx), target, kind, randomSalt)
	body = withUnread(body, before)
	_ = device.Records.KeepAction(ctx, body)
}

// tapTarget is Python's action_target for a tap: the point on the portrait display, where the verb works in interface points.
func tapTarget(point model.Point, geometry model.Geometry) [2]float64 {
	x, y := point.X, point.Y
	if point.Space == model.SpaceDisplay {
		return [2]float64{x, y}
	}
	width, height := float64(geometry.Width), float64(geometry.Height)
	switch geometry.Orientation {
	case model.LandscapeRight:
		return [2]float64{width - y, x}
	case model.LandscapeLeft:
		return [2]float64{y, height - x}
	case model.UpsideDown:
		return [2]float64{width - x, height - y}
	case model.Portrait:
		return [2]float64{x, y}
	}
	return [2]float64{x, y}
}

// randomSalt is os.urandom(16).hex().
func randomSalt() string {
	var salt [16]byte
	_, _ = rand.Read(salt[:])
	return hex.EncodeToString(salt[:])
}

// actionRecord is the bytes json.dump writes for remember_action's record. A tap carries the earlier record's typed-echo
// fingerprint (and its salt, which the fingerprint needs) forward; named is the screen before the input, and known is false
// when none was read (Python's `before: null`).
func actionRecord(named []locator.Named, known bool, previous []byte, target *[2]float64, kind string, newSalt func() string) []byte {
	var earlier struct {
		Salt string            `json:"salt"`
		Echo []json.RawMessage `json:"echo"`
	}
	echo := ""
	salt := ""
	if json.Unmarshal(previous, &earlier) == nil && len(earlier.Echo) != 0 && earlier.Salt != "" {
		echo, salt = "["+joinRaw(earlier.Echo)+"]", earlier.Salt
	}
	if salt == "" {
		salt = newSalt()
	}
	var out bytes.Buffer
	out.WriteString(`{"before": `)
	if known {
		writeCounts(&out, named, salt)
	} else {
		out.WriteString("null")
	}
	out.WriteString(`, "salt": `)
	observe.WritePyString(&out, salt)
	if echo != "" {
		out.WriteString(`, "echo": ` + echo)
	}
	at := "null"
	if target != nil {
		x, _ := json.Marshal(observe.PyFloat(target[0]))
		y, _ := json.Marshal(observe.PyFloat(target[1]))
		at = "[" + string(x) + ", " + string(y) + "]"
	}
	out.WriteString(`, "target": ` + at + `, "kind": `)
	observe.WritePyString(&out, kind)
	out.WriteString("}")
	return out.Bytes()
}

// withUnread adds to a record what was not read of the screen before the input: a label of that part is no new one (wait --new).
func withUnread(record []byte, before *tapservice.Screen) []byte {
	if before == nil || before.Cut == nil {
		return record
	}
	out := bytes.NewBuffer(slices.Clone(bytes.TrimSuffix(record, []byte("}"))))
	out.WriteString(`, "before_unread": `)
	observe.WritePyString(out, before.Cut.Unread())
	out.WriteString("}")
	return out.Bytes()
}

func joinRaw(parts []json.RawMessage) string {
	texts := make([]string, len(parts))
	for i, part := range parts {
		texts[i] = string(part)
	}
	return strings.Join(texts, ", ")
}

// writeCounts writes the Counter of evidence_node_key over the screen's named nodes, in the order its keys first appeared.
func writeCounts(out *bytes.Buffer, named []locator.Named, salt string) {
	counts := map[string]int{}
	var order []string
	for i := range named {
		key := observe.EvidenceKey(named[i].Name, named[i].Class, named[i].ID, salt)
		if counts[key] == 0 {
			order = append(order, key)
		}
		counts[key]++
	}
	out.WriteByte('{')
	for i, key := range order {
		if i != 0 {
			out.WriteString(", ")
		}
		out.WriteString(`"` + key + `": ` + strconv.Itoa(counts[key]))
	}
	out.WriteByte('}')
}
