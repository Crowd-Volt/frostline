package service

import (
	"bytes"
	"context"
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"strconv"
	"strings"
	"time"
	"unicode"

	"frostline/api/wire"
	"frostline/domain/locator"
	"frostline/domain/model"
	"frostline/domain/observe"
	tapservice "frostline/service/tap"
)

// What the Python tap leaves in the run besides its input, and that other verbs read: last-action.json (frostline_core.
// remember_action: wait-for --new and the typed-echo filter read it) and the answer for a device whose app has exited
// (frostline_core._raise_if_app_exited). The tap handler calls tapAppExited before it injects and tapKeepAction after. The
// run's call record, agent-calls.jsonl, is the call log's (service/calllog): one row per tap, from the reply the handler sets
// in Call.LogResult.

// tapAppExited answers a tap on a device whose app has exited, before anything is sent. It is nil while the app runs, and when the
// target bound no records.
func tapAppExited(ctx context.Context, call *Call, start time.Time, device *tapservice.Call) *Outcome {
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
const tapGoneNext = "frostline doctor --last   (why it exited; frostline logs --native --tail 40 shows its last lines), then frostline relaunch"

// tapWatchdogNext is the way on for an exit by the render watchdog (frostline_runs.WATCHDOG_NEXT).
const tapWatchdogNext = "frostline ps   (fewer devices, takes or builds at once on this host), then frostline relaunch; " +
	"frostline doctor --last shows the evidence"

// tapGoneReply is the reply Python's Fail('gone', ...) makes: the answer's own keys first, then ok, cmd, error, message, ms.
//
//nolint:govet // field order is part of the recorded CLI JSON stream.
type tapGoneReply struct {
	Why      string          `json:"why"`
	KilledBy string          `json:"killed_by,omitempty"`
	PID      int64           `json:"pid"`
	AppExit  json.RawMessage `json:"app_exit"`
	Next     string          `json:"next"`
	OK       bool            `json:"ok"`
	Command  string          `json:"cmd"`
	Error    string          `json:"error"`
	Message  string          `json:"message"`
	Millis   float64         `json:"ms"`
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
func tapGone(call *Call, start time.Time, exit *tapservice.AppExit) Outcome {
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
	reply := tapGoneReply{Why: "app-exited", PID: exit.PID, AppExit: record, Next: tapGoneNext, Command: "tap", Error: "gone",
		Message: fmt.Sprintf("the app (pid %d) exited while the session stayed up%s", exit.PID, detail),
		Millis:  float64(time.Since(start)) / float64(time.Millisecond)}
	if account.KilledBy == "render-watchdog" && account.Watchdog != nil {
		budget := int64(25) // the calm budget, when the log named none
		if account.Watchdog.Budget != nil {
			budget = *account.Watchdog.Budget
		}
		stall := ""
		if account.Watchdog.Stall != nil {
			stall = fmt.Sprintf(" (host stall %d%% when it was armed)", *account.Watchdog.Stall)
		}
		reply.KilledBy, reply.Next = "render-watchdog", tapWatchdogNext
		reply.Message += fmt.Sprintf(": Frostline's render watchdog killed the device's DisplayHost, not your app: no frame finished within its "+
			"%d s budget%s. The host was too busy (or a render hung)", budget, stall)
	}
	if raw, err := json.Marshal(&reply); err == nil {
		call.LogResult = raw // the call log keeps the reply the Python tap prints
		if call.Reply == wire.ReplyText {
			_, _ = fmt.Fprintln(call.Stdout, string(raw))
		}
	}
	id, _ := json.Marshal(struct {
		ID model.RequestID `json:"id"`
	}{call.RequestID})
	return Outcome{Code: 6, Err: &wire.Error{Code: wire.CodeStaleSession, Message: reply.Message,
		Phase: model.StagePlan.String(), Effect: wire.EffectNone, Data: id}}
}

// tapKeepAction writes the run's last-action record for the tap that was just sent (frostline_core.remember_action with
// carry_echo and kind "tap"). before is the screen the tap read before it sent the input, nil when it read none. It is best
// effort: a record that cannot be kept never fails the tap.
func tapKeepAction(ctx context.Context, device *tapservice.Call, input *model.TapArgs, before *tapservice.Screen) {
	if device.Records == nil {
		return
	}
	var names []locator.Named
	if before != nil {
		names = before.Named
	}
	target := tapTarget(input.Point, device.Geometry)
	body := actionRecord(names, before != nil, device.Records.LastAction(ctx), target, "tap", randomSalt)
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
func actionRecord(named []locator.Named, known bool, previous []byte, target [2]float64, kind string, newSalt func() string) []byte {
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
	writePyString(&out, salt)
	if echo != "" {
		out.WriteString(`, "echo": ` + echo)
	}
	x, _ := json.Marshal(observe.PyFloat(target[0]))
	y, _ := json.Marshal(observe.PyFloat(target[1]))
	out.WriteString(`, "target": [` + string(x) + ", " + string(y) + `], "kind": `)
	writePyString(&out, kind)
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
		key := evidenceNodeKey(&named[i], salt)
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

// evidenceNodeKey is Python's evidence_node_key: the salted digest of [folded name, class, identifier] as json.dumps writes it.
func evidenceNodeKey(node *locator.Named, salt string) string {
	var key bytes.Buffer
	key.WriteByte('[')
	writePyString(&key, foldLabel(node.Name))
	key.WriteString(", ")
	writePyOptional(&key, node.Class)
	key.WriteString(", ")
	writePyOptional(&key, node.ID)
	key.WriteByte(']')
	sum := sha256.Sum256(append([]byte(salt), key.Bytes()...))
	return hex.EncodeToString(sum[:])
}

func writePyOptional(out *bytes.Buffer, text string) {
	if text == "" {
		out.WriteString("null")
		return
	}
	writePyString(out, text)
}

// writePyString writes a string as json.dumps does with ensure_ascii: everything outside space..~ is a \u escape (a surrogate pair
// above the BMP), with the short escapes for quote, backslash and the control characters Python names.
func writePyString(out *bytes.Buffer, text string) {
	out.WriteByte('"')
	for _, r := range text {
		switch {
		case r == '"' || r == '\\':
			out.WriteByte('\\')
			out.WriteRune(r)
		case r == '\n':
			out.WriteString(`\n`)
		case r == '\r':
			out.WriteString(`\r`)
		case r == '\t':
			out.WriteString(`\t`)
		case r == '\b':
			out.WriteString(`\b`)
		case r == '\f':
			out.WriteString(`\f`)
		case r >= ' ' && r <= '~':
			out.WriteRune(r)
		case r > 0xFFFF:
			r -= 0x10000
			_, _ = fmt.Fprintf(out, `\u%04x\u%04x`, 0xD800+(r>>10), 0xDC00+(r&0x3FF))
		default:
			_, _ = fmt.Fprintf(out, `\u%04x`, r)
		}
	}
	out.WriteByte('"')
}

// foldLabel is Python's fold_label: the label with typographic quotes and spaces made plain, case-folded (full folding: sharp s is ss),
// and stripped of the whitespace str.strip removes.
func foldLabel(label string) string {
	var out strings.Builder
	for _, r := range label {
		switch r {
		case 0x2018, 0x2019, 0x201a, 0x201b, 0x2032, 0x02bc: // typographic single quotes
			out.WriteByte('\'')
		case 0x201c, 0x201d, 0x201e, 0x201f, 0x2033: // typographic double quotes
			out.WriteByte('"')
		case 0x00a0, 0x2007, 0x2009, 0x202f: // no-break, figure, thin and narrow no-break spaces
			out.WriteByte(' ')
		default:
			if folded, ok := foldExceptions[r]; ok {
				out.WriteString(folded)
			} else {
				out.WriteRune(unicode.ToLower(r))
			}
		}
	}
	return strings.TrimFunc(out.String(), isPySpace)
}

// isPySpace is str.isspace for one character: the Unicode white space, and the four separators Python adds.
func isPySpace(r rune) bool { return unicode.IsSpace(r) || r >= 0x1c && r <= 0x1f }
