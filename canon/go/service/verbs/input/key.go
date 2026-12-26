package inputverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"slices"
	"strconv"
	"strings"

	"frostline/domain/gesture"
	"frostline/domain/model"
	"frostline/domain/nextstep"
	"frostline/schema"
	"frostline/service"
)

// Key serves `key NAME` (a key or a chord, ctrl+left), with --count, --gap and --hold-ms; `key back` goes back one screen (Back); `key dismiss` hides the keyboard; `key --down NAME` and `--up NAME|all`;
// and `key --timeline` for overlapping holds. Times are the app's.
type Key struct{ verbs *Verbs }

// Key returns the key handler.
func (v *Verbs) Key() *Key { return &Key{verbs: v} }

// keyCall is a key call's arguments after every check that needs no device.
type keyCall struct { //nolint:govet // read order
	args     *schema.KeyArgs
	name     string
	timeline string
	chord    []gesture.Key // empty for --timeline and --up all
	options  common
	count    int64
	down, up bool
	upAll    bool
	// back is `key back`: one navigation step back, which the Back handler serves.
	back bool
	// dismiss is `key dismiss`: the software keyboard hidden through the app's observer.
	dismiss bool
	// allowOccluded is --allow-occluded: back taps its preferred control even when the hit test says it is covered.
	allowOccluded bool
}

func parseKey(call *service.Request) (keyCall, error) {
	args, ok := typedArgs[schema.KeyArgs](call.Args)
	if !ok {
		return keyCall{}, &model.InvalidValue{Field: "key arguments"}
	}
	if err := supported("key", call.Args.Flags(), "--count", "--hold-ms", "--down", "--up", "--timeline", "--allow-occluded"); err != nil {
		return keyCall{}, err
	}
	out := keyCall{args: args, count: 1, down: set(args.Down), up: set(args.Up), options: common{
		hard: args.Deadline, settle: set(args.Settle),
		expect: conditionsOf(args.ExpectVisible, nil, nil, nil, args.ExpectTimeout, nil)}}
	if args.Name != nil {
		out.name = *args.Name
	}
	if args.Timeline != nil {
		out.timeline = *args.Timeline
	}
	if args.Count != nil {
		out.count = *args.Count
	}
	out.allowOccluded = set(args.AllowOccluded)
	if out.allowOccluded && (out.timeline != "" || !strings.EqualFold(out.name, "back")) {
		return out, refusal(nextstep.Step{}, "--allow-occluded goes with key back")
	}
	if out.timeline != "" {
		if out.name != "" || out.down || out.up {
			return out, refusal(nextstep.Step{}, "--timeline replaces NAME, --down and --up")
		}
		return out, nil
	}
	if out.name == "" {
		return out, refusal(nextstep.Step{}, "key needs NAME (or --timeline)")
	}
	if word := strings.ToLower(out.name); word == "back" || word == "dismiss" {
		if out.down || out.up || out.count != 1 || args.HoldMs != nil {
			return out, refusal(nextstep.Step{}, "key %s takes no --count, --hold-ms, --down or --up", word)
		}
		out.back, out.dismiss = word == "back", word == "dismiss"
		return out, nil
	}
	switch {
	case out.down && out.up:
		return out, refusal(nextstep.Step{}, "--down and --up together: use --hold-ms")
	case (out.down || out.up) && (out.count != 1 || args.HoldMs != nil):
		return out, refusal(nextstep.Step{}, "--down/--up take no --count or --hold-ms")
	case out.up && strings.EqualFold(out.name, "all"):
		out.upAll = true
		return out, nil
	}
	chord, err := gesture.Chord(out.name)
	if err != nil {
		return out, asRefusal(err)
	}
	out.chord = chord
	if out.count < 1 || out.count > int64(gesture.MaxSteps/(2*len(chord))) {
		return out, refusal(nextstep.Step{}, "--count takes 1..%d for %s", gesture.MaxSteps/(2*len(chord)), out.name)
	}
	return out, nil
}

func usages(chord []gesture.Key) []uint32 {
	out := make([]uint32, len(chord))
	for i, key := range chord {
		out[i] = key.Usage
	}
	return out
}

// readHeld is the held-key record, in the order the keys went down. A record that cannot be read holds nothing.
func readHeld(record []byte) []gesture.Key {
	decoder := json.NewDecoder(bytes.NewReader(record))
	if open, err := decoder.Token(); err != nil || open != json.Delim('{') {
		return nil
	}
	var out []gesture.Key
	for decoder.More() && len(out) < 256 {
		token, err := decoder.Token()
		name, ok := token.(string)
		var usage uint32
		if err != nil || !ok || decoder.Decode(&usage) != nil {
			return nil
		}
		out = append(out, gesture.Key{Name: name, Usage: usage})
	}
	return out
}

func writeHeld(held []gesture.Key) []byte {
	var out bytes.Buffer
	out.WriteByte('{')
	for i, key := range held {
		if i > 0 {
			out.WriteString(", ")
		}
		name, _ := json.Marshal(key.Name)
		_, _ = fmt.Fprintf(&out, "%s: %d", name, key.Usage)
	}
	out.WriteByte('}')
	return out.Bytes()
}

// heldNames is the sorted names of the keys still down.
func heldNames(held []gesture.Key) []string {
	out := make([]string, len(held))
	for i, key := range held {
		out[i] = key.Name
	}
	slices.Sort(out)
	return out
}

// The four shapes of a key reply, each in the Python reply's key order.
type (
	tapsReply struct { //nolint:govet // wire key order
		OK       bool         `json:"ok"`
		Key      string       `json:"key"`
		Count    int64        `json:"count"`
		Plan     model.PlanID `json:"plan"`
		Injector string       `json:"injector"`
		*Watched
		footer
	}
	chordReply struct { //nolint:govet // wire key order
		OK       bool         `json:"ok"`
		Key      string       `json:"key"`
		Count    int64        `json:"count"`
		Hold     int64        `json:"hold_ms"`
		Plan     model.PlanID `json:"plan"`
		Injector string       `json:"injector"`
		Held     []string     `json:"held,omitempty"`
		*Watched
		footer
	}
	edgeReply struct { //nolint:govet // wire key order
		OK       bool         `json:"ok"`
		Key      string       `json:"key"`
		State    string       `json:"state"`
		Held     []string     `json:"held"`
		Plan     model.PlanID `json:"plan"`
		Injector string       `json:"injector"`
		*Watched
		footer
	}
	timelineReply struct { //nolint:govet // wire key order
		OK       bool           `json:"ok"`
		Timeline []gesture.Held `json:"timeline"`
		Total    int64          `json:"total_ms"`
		Plan     model.PlanID   `json:"plan"`
		Injector string         `json:"injector"`
		*Watched
		footer
	}
	releasedReply struct { //nolint:govet // wire key order
		OK       bool     `json:"ok"`
		Released []string `json:"released"`
		Held     []string `json:"held"`
		footer
	}
)

// keyPlan is one key call's steps and the reply they make.
type keyPlan struct { //nolint:govet // read order
	body  func(sent) Body
	keep  []gesture.Key // the held-key record to write after the input, when set is true
	steps []gesture.Step
	set   bool
	text  string
}

// plan builds the steps. held is the keys down before this call.
func plan(o *opened, parsed *keyCall, held []gesture.Key) (keyPlan, error) {
	if parsed.timeline != "" {
		return timelinePlan(o, parsed)
	}
	chord := parsed.chord
	if parsed.upAll {
		chord = held
	}
	holdMS, gapMS := int64(0), int64(gesture.DefaultGapMS)
	var err error
	if parsed.args.HoldMs != nil {
		if holdMS, err = o.millis(strconv.FormatInt(*parsed.args.HoldMs, 10)+"ms", "--hold-ms", "hold"); err != nil {
			return keyPlan{}, err
		}
	}
	name := gesture.ChordName(chord)
	if parsed.down || parsed.up {
		return edgePlan(parsed.down, name, chord, held), nil
	}
	if len(chord) == 1 && parsed.args.HoldMs == nil {
		return keyPlan{steps: gesture.Taps(usagesTimes(chord, parsed.count), 0, gapMS), text: "✓ key " + parsed.name,
			body: func(s sent) Body {
				body := &tapsReply{OK: true, Key: parsed.name, Count: parsed.count, Plan: s.plan, Injector: s.injector(), Watched: s.watched}
				return body
			}}, nil
	}
	// The whole schedule must fit a plan's delays.
	if holdMS > gesture.PathMaxMS || gapMS > gesture.PathMaxMS || parsed.count*(holdMS+gapMS) > gesture.PathMaxMS {
		return keyPlan{}, refusal(gesture.TimeHelp(), "a key plan takes at most %d s of app time; split it", gesture.PathMaxMS/1000)
	}
	steps, _ := gesture.PlanEdges(gesture.ChordEdges(usages(chord), parsed.count, holdMS, gapMS))
	var stillDown []string
	if len(held) != 0 {
		stillDown = heldNames(held)
	}
	return keyPlan{steps: steps, text: "✓ key " + name, body: func(s sent) Body {
		body := &chordReply{OK: true, Key: name, Count: parsed.count, Hold: holdMS, Plan: s.plan, Injector: s.injector(),
			Held: stillDown, Watched: s.watched}
		return body
	}}, nil
}

func usagesTimes(chord []gesture.Key, count int64) []uint32 {
	out := make([]uint32, 0, count)
	for range count {
		out = append(out, usages(chord)...)
	}
	return out
}

func edgePlan(down bool, name string, chord, held []gesture.Key) keyPlan {
	after := slices.Clone(held)
	for _, key := range chord {
		at := slices.IndexFunc(after, func(k gesture.Key) bool { return k.Name == key.Name })
		switch {
		case down && at < 0:
			after = append(after, key)
		case down:
			after[at] = key
		case at >= 0:
			after = slices.Delete(after, at, at+1)
		}
	}
	state := "up"
	if down {
		state = "down"
	}
	return keyPlan{steps: gesture.Presses(usages(chord), down), keep: after, set: true, text: "✓ key " + name + " " + state,
		body: func(s sent) Body {
			body := &edgeReply{OK: true, Key: name, State: state, Held: heldNames(after), Plan: s.plan, Injector: s.injector(),
				Watched: s.watched}
			return body
		}}
}

func timelinePlan(o *opened, parsed *keyCall) (keyPlan, error) {
	edges, names, err := gesture.Timeline(parsed.timeline, func(value, what string) (int64, error) {
		parsedTime, timeErr := gesture.ParseTime(value, what, "ms", o.scale())
		if timeErr != nil {
			return 0, timeErr
		}
		o.times[what] = service.Duration{Given: parsedTime.Given, AppMS: parsedTime.AppMS, WallMS: parsedTime.WallMS}
		return parsedTime.Millis(what)
	})
	if err != nil {
		return keyPlan{}, asRefusal(err)
	}
	steps, total := gesture.PlanEdges(edges)
	if total > gesture.PathMaxMS {
		return keyPlan{}, refusal(gesture.TimeHelp(), "a key plan takes at most %d s of app time; split it", gesture.PathMaxMS/1000)
	}
	return keyPlan{steps: steps, text: "✓ key --timeline", body: func(s sent) Body {
		body := &timelineReply{OK: true, Timeline: names, Total: total, Plan: s.plan, Injector: s.injector(), Watched: s.watched}
		return body
	}}, nil
}

// Handle plans the keys and sends them once.
func (h *Key) Handle(ctx context.Context, request Request) (Reply, error) {
	parsed, err := parseKey(request.Call)
	if err != nil {
		return Reply{}, err
	}
	if parsed.back {
		return h.verbs.Back().handle(ctx, request, parsed.options, parsed.allowOccluded)
	}
	if parsed.dismiss {
		return h.verbs.dismiss(ctx, request, parsed.options)
	}
	ctx, cancel := deadline(ctx, parsed.options)
	defer cancel()
	device, early, err := h.verbs.open(ctx, request, parsed.options)
	if err != nil || early != nil {
		return Reply{Early: early}, err
	}
	o := &device
	var held []gesture.Key
	if o.device.Keys != nil {
		held = readHeld(o.device.Keys.HeldKeys(ctx))
	}
	planned, err := plan(o, &parsed, held)
	if err != nil {
		return Reply{}, err
	}
	if len(planned.steps) == 0 { // --up all with nothing held: nothing to send
		body := &releasedReply{OK: true, Released: []string{}, Held: []string{}}
		body.end(o.footer(&sent{}))
		return Reply{Body: body, Text: "✓ key: nothing was held"}, nil
	}
	out, err := h.verbs.send(ctx, o, planned.steps)
	if err != nil {
		return Reply{}, err
	}
	if planned.set && o.device.Keys != nil {
		// Best effort, as the record always was: the keys are down or up whatever this write does.
		_ = o.device.Keys.KeepHeldKeys(ctx, writeHeld(planned.keep))
	}
	if o.device.Held == nil {
		keepAction(ctx, &o.device.Call, "key", nil, o.before)
	}
	body := planned.body(out)
	reply := Reply{Body: body, Text: planned.text, Watched: out.watched, DeviceNS: out.deviceNS}
	if err := o.strictly(&out, map[string]any{}); err != nil {
		return reply, err
	}
	body.end(o.footer(&out))
	return reply, nil
}
