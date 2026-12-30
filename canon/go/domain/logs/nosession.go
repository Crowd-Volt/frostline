package logs

import (
	"encoding/json"
	"fmt"
	"frostline/domain/lifecycle"
	"frostline/domain/nextstep"
	"frostline/domain/observe"
	"math"
	"path"
	"strconv"
	"strings"
	"time"
)

// The words of a call that needs a running session when none runs (frostline_errors.no_session): why nothing is running, and the
// line to run next. The session limit the Python words mention (a kit whose DNS daemon refuses sessions of 61 to 1439 minutes) does
// not exist in a kit that has this verb: its daemon takes any length.

// sessionFacts are the fields of a session record the words read.
type sessionFacts struct {
	App        map[string]json.RawMessage `json:"app"`
	ID         json.RawMessage            `json:"id"`
	State      json.RawMessage            `json:"state"`
	Reason     json.RawMessage            `json:"reason"`
	Ended      json.RawMessage            `json:"ended"`
	Run        json.RawMessage            `json:"run"`
	AppSeconds json.RawMessage            `json:"app_seconds"`
	Abandoned  json.RawMessage            `json:"relaunch_abandoned"`
	AppExit    json.RawMessage            `json:"app_exit"`
	Standby    json.RawMessage            `json:"standby"`
	Variant    json.RawMessage            `json:"variant"`
}

// spare is a phone of the warm pool that no `up` has taken: it runs, and no app of the caller's is starting on it.
func (s *sessionFacts) spare() bool {
	var pool struct {
		ClaimedAt float64 `json:"claimed_at"`
	}
	return strings.HasPrefix(strings.TrimSpace(string(s.Standby)), "{") && json.Unmarshal(s.Standby, &pool) == nil && pool.ClaimedAt == 0
}

// appExited is the reason of a session that was put away after its app had ended by itself (frostline_runs.end_reason).
const appExited = "app exited"

// afterItsApp says how the app of such a session ended, when, and how long after it the device was put away: nobody had started the
// app again. The supervisor's record of the exit (app_exit) says all of it; what it does not hold is left out.
func (s *sessionFacts) afterItsApp(named string) string {
	var exit struct {
		Seen string `json:"observed_at"`
	}
	_ = json.Unmarshal(s.AppExit, &exit)
	at, after := "", ""
	if seen, err := time.Parse("2006-01-02T15:04:05Z", exit.Seen); err == nil {
		at = " at " + seen.Format("15:04:05") + " UTC"
		if passed := rawNumber(s.Ended) - float64(seen.Unix()); passed >= 0 {
			after = fmt.Sprintf(" %d s later", int(math.RoundToEven(passed)))
		}
	}
	return observe.ReadAppEnd(s.AppExit).Text(named+" ended"+at) + "; nobody started it again, and its device was put away" + after
}

func rawText(raw json.RawMessage) string {
	var s string
	if json.Unmarshal(raw, &s) == nil {
		return s
	}
	return ""
}

func rawNumber(raw json.RawMessage) float64 {
	var f float64
	if json.Unmarshal(raw, &f) != nil {
		return 0
	}
	return f
}

func (s *sessionFacts) appName() string {
	source := strings.TrimRight(rawText(s.App["source"]), "/")
	if source != "" {
		source = path.Base(source)
	}
	name := source
	if !strings.HasSuffix(source, ".app") {
		if name = rawText(s.App["app_name"]); name == "" {
			name = rawText(s.App["display"])
		}
	}
	return strings.TrimSuffix(name, ".app")
}

func clockUTC(raw json.RawMessage) string {
	var t float64
	if json.Unmarshal(raw, &t) != nil || math.IsNaN(t) || math.IsInf(t, 0) {
		return ""
	}
	whole, frac := math.Modf(t)
	return time.Unix(int64(whole), int64(frac*1e9)).UTC().Format("15:04") + " UTC"
}

// upAgain starts the app of the last session on the iOS it ran, or lists the added apps when its record names none that a command can take.
func (s *sessionFacts) upAgain(minutes int) nextstep.Step {
	name := s.appName()
	if !nextstep.IsName(name) {
		return anApp()
	}
	words := append([]string{"up", name}, lifecycle.RuntimeWords(rawText(s.Variant))...)
	if minutes != 0 {
		words = append(words, "--minutes", strconv.Itoa(minutes))
	}
	return nextstep.Frostline(words...)
}

func anApp() nextstep.Step {
	return nextstep.Frostline("app", "list").Hint("the list has the names that `up` starts")
}

// NotNamed is NoSession for a call that names no device where no phone without a name runs, while devices with names are up: which, and how a
// call reaches one. up is never empty; raw is the last session without a name (nil for none), in state, which is over: it is told too, but
// starting its app again without a name is no way on, for such a phone needs the machine alone.
func NotNamed(up []string, raw []byte, state string, alive bool) (message string, fields []Field) {
	first := observe.TerminalText(up[0])
	way := nextstep.Frostline("--device", first, "look").Hint("every command takes --device " + first)
	said := make([]string, 0, namesSaid)
	for _, name := range up[:min(len(up), namesSaid)] {
		said = append(said, observe.TerminalText(name))
	}
	names, verb := strings.Join(said, ", "), " is up"
	if len(up) > 1 {
		way, verb = nextstep.Frostline("device", "list").Hint("it says what runs on each; every command takes --device NAME"), " are up"
	}
	if more := len(up) - len(said); more > 0 {
		names += fmt.Sprintf(" and %d more", more)
	}
	message = "no app is running without a device name: " + names + verb
	next := way.Said("")
	add := func(key string, value any) {
		encoded, _ := json.Marshal(value)
		fields = append(fields, Field{Key: key, Value: encoded})
	}
	last, facts := NoSession(raw, state, alive, "")
	for _, f := range facts {
		if f.Key != "next" && f.Key != "hint" && f.Key != "or" {
			fields = append(fields, f)
		}
	}
	add("devices", up)
	add("next", next.Next)
	add("hint", next.Hint)
	if raw != nil {
		message += ". Without a name, " + strings.TrimPrefix(last, "no app is running: ")
	}
	return message, fields
}

const namesSaid = 4 // how many names a sentence takes; the field has all

// NoSession is the message and the fields (why, the next step, and the last session) of a refusal for lack of a running session. raw is the
// stored session record (nil when the device never had one), state its state as the CLI sees it (an orphaned record reads failed),
// alive whether its supervisor lives.
func NoSession(raw []byte, state string, alive bool, device string) (message string, fields []Field) {
	add := func(key string, value any) {
		encoded, _ := json.Marshal(value)
		fields = append(fields, Field{Key: key, Value: encoded})
	}
	way := func(step nextstep.Step) {
		said := step.Said(device)
		if said.Next != "" {
			add("next", said.Next)
		}
		if said.Hint != "" {
			add("hint", said.Hint)
		}
		if len(said.Or) != 0 {
			add("or", said.Or)
		}
	}
	if raw == nil {
		where := "this box"
		if device != "" {
			where = "device " + device
		}
		add("why", "never-started")
		way(anApp())
		return "no app is running: nothing has been started on " + where, fields
	}
	var s sessionFacts
	_ = json.Unmarshal(raw, &s)
	reason, app := rawText(s.Reason), s.appName()
	named := app
	if named == "" {
		named = "the app"
	}
	ended := clockUTC(s.Ended)
	last := &orderedMap{}
	for _, kv := range []struct {
		key   string
		value string
	}{{"session", rawText(s.ID)}, {"app", app}, {"state", state}, {"reason", reason}, {"ended", ended}, {"run", rawText(s.Run)}} {
		if kv.value != "" {
			last.set(kv.key, kv.value)
		}
	}
	add("state", state)
	add("last_session", last)
	when := ""
	if ended != "" {
		when = " at " + ended
	}
	minutes := int(math.RoundToEven(rawNumber(s.AppSeconds) / 60))
	switch {
	case state == "ended" && reason == "down":
		add("why", "down")
		way(s.upAgain(0))
		return fmt.Sprintf("no app is running: %s was stopped (down)%s", named, when), fields
	case s.spare() && (!alive || state == "ended" || state == "failed"): // it was kept for its time, or something ended it: no app of the caller's did
		add("why", "standby")
		way(anApp())
		return "no app is running: the spare phone that was kept here for the next up has ended", fields
	case state == "ended" && reason == "app bound reached":
		count := ""
		if minutes != 0 {
			count = fmt.Sprintf(" (%d)", minutes)
		}
		add("why", "minutes")
		way(s.upAgain(max(60, minutes*2)).Hint("a longer session"))
		return fmt.Sprintf("no app is running: the session of %s ended%s because its --minutes%s ran out", named, when, count), fields
	case state == "ended" && reason == appExited && strings.HasPrefix(string(s.AppExit), "{"):
		add("why", "app-ended")
		add("app_exit", s.AppExit)
		way(nextstep.Frostline("autopsy").Hint("it says why the app ended").Or(s.upAgain(0)))
		return "no app is running: " + s.afterItsApp(named), fields
	case state == "failed":
		detail := ""
		if reason != "" {
			detail = ": " + reason
		}
		add("why", "launch-failed")
		way(nextstep.Frostline("autopsy").Hint("autopsy explains it from the run record").Or(s.upAgain(0)))
		return fmt.Sprintf("no app is running: the launch of %s failed%s", named, detail), fields
	case state == "ended":
		detail := ""
		if reason != "" {
			detail = " (" + reason + ")"
		}
		add("why", "ended")
		way(nextstep.Frostline("autopsy").Hint("autopsy says why it ended").Or(s.upAgain(0)))
		return fmt.Sprintf("no app is running: the session of %s ended%s%s", named, when, detail), fields
	case !alive:
		add("why", "supervisor-gone")
		way(s.upAgain(0).Hint("the new start cleans up what is left of this one"))
		return fmt.Sprintf("no app is running: the session of %s (state %s) lost its supervisor, so the launch crashed or was killed; its run record is %s",
			named, state, rawText(s.Run)), fields
	case s.spare():
		add("why", "standby")
		way(anApp())
		return "no app is running: the phone here is a spare that the next up takes", fields
	case state == "relaunching" && strings.HasPrefix(strings.TrimSpace(string(s.Abandoned)), "{"):
		add("why", "relaunch-abandoned")
		way(observe.RelaunchLeftStep())
		return observe.RelaunchLeftText, fields
	case state == "relaunching":
		add("why", "relaunching")
		way(observe.RelaunchingStep())
		return observe.RelaunchingText, fields
	case state != "ready":
		add("why", "starting")
		way(observe.RelaunchingStep())
		return fmt.Sprintf("the start of %s is not done yet (state %s)", named, state), fields
	}
	way(observe.RelaunchingStep()) // it became ready between the look that refused the call and this one: an up would be refused
	return "the device was not ready a moment ago", fields
}

// orderedMap is a JSON object that keeps the order its keys were set in.
type orderedMap struct {
	keys   []string
	values []any
}

func (m *orderedMap) set(key string, value any) {
	m.keys, m.values = append(m.keys, key), append(m.values, value)
}

// MarshalJSON writes the keys in the order they were set.
func (m *orderedMap) MarshalJSON() ([]byte, error) {
	var out strings.Builder
	out.WriteByte('{')
	for i, key := range m.keys {
		if i != 0 {
			out.WriteByte(',')
		}
		k, _ := json.Marshal(key)
		v, err := json.Marshal(m.values[i])
		if err != nil {
			return nil, fmt.Errorf("encode %s: %w", key, err)
		}
		out.Write(k)
		out.WriteByte(':')
		out.Write(v)
	}
	out.WriteByte('}')
	return []byte(out.String()), nil
}
