package domain_test

// The oracle replays every distinct call the Python core v2 suites made into the domain (testdata/oracle/calls.jsonl.gz,
// recorded by testdata/oracle/record.py) and requires the Go port to return the same outputs, field for field, or to
// fail with the same error class. The records cover test_core_v2_domain, test_core_v2_machines, the #1374 tap-shadow
// wiring in test_core_v2_shadow, and a seeded random settle explorer.

import (
	"bytes"
	"compress/gzip"
	_ "embed"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"math"
	"reflect"
	"slices"
	"sort"
	"strconv"
	"strings"
	"testing"

	"frostline/domain/budget"
	"frostline/domain/lifecycle"
	"frostline/domain/machine"
	"frostline/domain/model"
	"frostline/domain/readiness"
	"frostline/domain/request"
	"frostline/domain/settle"
	"frostline/domain/tap"
)

type obj = map[string]any

//go:embed testdata/oracle/calls.jsonl.gz
var oracleCalls []byte

type record struct {
	Out   any    `json:"out"`
	Fn    string `json:"fn"`
	Src   string `json:"src"`
	Raise string `json:"raise"`
	Msg   string `json:"msg"`
	In    []any  `json:"in"`
}

func TestOracleReplaysPythonDecisions(t *testing.T) {
	reader, err := gzip.NewReader(bytes.NewReader(oracleCalls))
	if err != nil {
		t.Fatal(err)
	}
	dec := json.NewDecoder(reader)
	dec.UseNumber()
	counts := map[string]int{}
	failures := 0
	for {
		var r record
		if err := dec.Decode(&r); err != nil {
			if errors.Is(err, io.EOF) {
				break
			}
			t.Fatal(err)
		}
		counts[r.Fn+" "+strings.SplitN(r.Src, ".", 2)[0]]++
		if msg := replay(&r); msg != "" {
			failures++
			if failures <= 10 {
				t.Errorf("%s from %s: %s\ninput: %s", r.Fn, r.Src, msg, compact(r.In))
			}
		}
	}
	if failures > 0 {
		t.Fatalf("%d records disagree with Python", failures)
	}
	keys := make([]string, 0, len(counts))
	total := 0
	for k, n := range counts {
		keys = append(keys, k)
		total += n
	}
	sort.Strings(keys)
	for _, k := range keys {
		t.Logf("%6d %s", counts[k], k)
	}
	// Per-family coverage: a re-record that silently drops a family fails here.
	for family, least := range map[string]int{
		"settle.transition test_core_v2_shadow": 100, "settle.transition explorer": 10000,
		"settle.transition test_core_v2_domain": 1000, "settle.chain explorer": 2000,
		"tap.plan_tap tap boundaries": 400, "tap.plan_tap test_core_v2_domain": 10, "budget.bound test_core_v2_domain": 4000,
		"lifecycle.transition test_core_v2_machines": 1000, "lifecycle.vacant_after test_core_v2_machines": 10,
		"request.transition test_core_v2_machines": 500, "readiness.transition test_core_v2_machines": 100,
		"validate validation": 60, "cas.snapshot cas": 3000, "cas.operation cas": 100,
		"diagrams core_state_diagrams": 1,
	} {
		if counts[family] < least {
			t.Errorf("oracle family %q has %d records, want at least %d", family, counts[family], least)
		}
	}
	t.Logf("%d records agree", total)
}

func compact(v any) string {
	raw, _ := json.Marshal(v)
	if len(raw) > 600 {
		return string(raw[:600]) + "..."
	}
	return string(raw)
}

// replay runs one record and returns "" when Go agrees with Python.
func replay(r *record) (msg string) {
	defer func() {
		if p := recover(); p != nil {
			msg = fmt.Sprintf("decode or replay panicked: %v", p)
		}
	}()
	var out any
	var err error
	switch r.Fn {
	case "tap.plan_tap":
		var plan model.InputPlan
		plan, err = tap.Plan(tapArgs(r.In[0]), slot(r.In[1]), geometry(r.In[2]), deviceMode(r.In[3]))
		var refused model.CommandError
		switch {
		case errors.As(err, &refused):
			out, err = encCommandError(refused), nil
		case err == nil:
			out = encPlan(&plan)
		}
	case "budget.bound":
		snap := snapshot(r.In[3])
		var b model.Budget
		b, err = budget.Bound(budgetOf(r.In[0]), model.MonotonicNS(integer(r.In[1])),
			appMS(r.In[2]), &snap)
		out = obj{"$": "model.Budget", "deadline": int64(b.Deadline)}
	case "settle.transition":
		var state settle.State
		var decision settle.Decision
		state, decision, err = settle.Advance(settleState(r.In[0]), settleEvent(r.In[1]))
		if err == nil {
			out = []any{encSettleState(state), encDecision(decision)}
		}
	case "lifecycle.transition":
		var snap model.Snapshot
		var effects []lifecycle.Effect
		snap, effects, err = lifecycle.Transition(slot(r.In[0]), lifecycleEvent(r.In[1]))
		if err == nil {
			list := []any{}
			for _, e := range effects {
				list = append(list, obj{"$": "lifecycle.Effect", "kind": strings.ToUpper(e.Kind.String()),
					"session_key": encKey(e.Session), "app_epoch": int64(e.AppEpoch)})
			}
			out = []any{encSnapshot(&snap), list}
		}
	case "lifecycle.vacant_after":
		snap := snapshot(r.In[0])
		var v model.Vacant
		v, err = lifecycle.VacantAfter(&snap)
		out = encVacant(v)
	case "request.transition":
		var state request.State
		var effects []request.Effect
		prior, event := requestState(r.In[0]), requestEvent(r.In[1])
		state, effects, err = request.Transition(prior, event)
		if err == nil && r.Raise == "IllegalTransition" && directIntentResult(prior.Phase(), state.Phase()) {
			// Ruling 16 commits the terminal record directly over the durable intent.
			return ""
		}
		if err == nil {
			list := []any{}
			for _, e := range effects {
				list = append(list, encRequestEffect(e))
			}
			out = []any{encRequestState(state), list}
		}
	case "readiness.transition":
		var state readiness.State
		var effects []readiness.Effect
		state, effects, err = readiness.Transition(readinessState(r.In[0]), readinessEvent(r.In[1]))
		if err == nil {
			list := []any{}
			for _, e := range effects {
				list = append(list, encReadinessEffect(e))
			}
			out = []any{encReadinessState(state), list}
		}
	case "settle.chain":
		return replayChain(r)
	case "validate":
		return validateRecord(r)
	case "cas.snapshot":
		var expected *model.Snapshot
		if r.In[0] != nil {
			snap := snapshot(r.In[0])
			expected = &snap
		}
		replacement := snapshot(r.In[1])
		out = lifecycle.CanReplace(expected, &replacement)
	case "cas.operation":
		return operationCAS(r)
	case "diagrams":
		// The Python rendering of the four tables (canon/ci/core_state_diagrams.py). Equal text means equal rows.
		out = renderDiagrams()
	default:
		return "unknown function"
	}
	return compare(r, out, err)
}

func diagram[S, E machine.Tag](name string, rows []machine.Row[S, E]) string {
	lines := []string{"## " + name, "", "```mermaid", "stateDiagram-v2"}
	for _, row := range rows {
		lines = append(lines, fmt.Sprintf("    %s --> %s: %s", row.From, row.To, row.On))
	}
	return strings.Join(append(lines, "```"), "\n")
}

// renderDiagrams reproduces core_state_diagrams.render() from the Go tables.
func renderDiagrams() string {
	header := "# Core state machines\n\nRegenerate from the repository root with\n```sh\n" +
		"PYTHONPATH=canon/stack/tools python3 canon/ci/core_state_diagrams.py > canon/docs/agent/core-state-machines.md\n```"
	// Lifecycle renders only the core v2 rows: the reset and unit-exit rows are Go additions (review finding 8).
	return strings.Join([]string{header, diagram("Settle", settle.Table().Rows()),
		diagram("Lifecycle", lifecycle.CoreV2Rows()), diagram("Request delivery", requestOracleRows()),
		diagram("Readiness", readiness.Table().Rows())}, "\n\n") + "\n"
}

func directIntentResult(from, to request.Phase) bool {
	return from == request.IntentRecorded && (to == request.Queued || to == request.Delivered || to == request.OutcomeUnknown)
}

func requestOracleRows() []machine.Row[request.Phase, request.EventKind] {
	return slices.DeleteFunc(request.Table().Rows(), func(row machine.Row[request.Phase, request.EventKind]) bool {
		return directIntentResult(row.From, row.To)
	})
}

func TestTablesAreWellFormed(t *testing.T) {
	for name, err := range map[string]error{
		"settle": settle.Table().Err(), "lifecycle": lifecycle.Table().Err(), "request": request.Table().Err(),
		"readiness": readiness.Table().Err(),
	} {
		if err != nil {
			t.Errorf("%s: %v", name, err)
		}
	}
}

func compare(r *record, out any, err error) string {
	if r.Raise != "" {
		var illegal *machine.IllegalTransition
		var invalid *model.InvalidValue
		switch {
		case r.Raise == "IllegalTransition" && errors.As(err, &illegal):
			// Python names states in upper case; the state and event must match.
			if err != nil && r.Msg != "" && !strings.EqualFold(err.Error(), r.Msg) {
				return fmt.Sprintf("illegal transition %q, Python %q", err.Error(), r.Msg)
			}
			return ""
		case r.Raise == "InvalidValue" && errors.As(err, &invalid):
			return ""
		}
		return fmt.Sprintf("Python raised %s, Go returned err=%v out=%s", r.Raise, err, compact(out))
	}
	if err != nil {
		return fmt.Sprintf("Go failed with %v, Python returned %s", err, compact(r.Out))
	}
	if !same(normalize(out), r.Out) {
		return fmt.Sprintf("outputs differ\n python: %s\n     go: %s", compact(r.Out), compact(out))
	}
	return ""
}

// normalize re-decodes a Go output with json.Number, the form the records are decoded in.
func normalize(v any) any {
	raw, err := json.Marshal(v)
	if err != nil {
		panic(err)
	}
	dec := json.NewDecoder(bytes.NewReader(raw))
	dec.UseNumber()
	var out any
	if err := dec.Decode(&out); err != nil {
		panic(err)
	}
	return out
}

// same compares decoded trees exactly. Two integers compare as int64, never through float64, so values above 2^53
// stay distinct. A Python float such as 302.0 equals the integer 302 only when it is exactly that integer.
func same(a, b any) bool {
	switch a := a.(type) {
	case json.Number:
		n, ok := b.(json.Number)
		return ok && sameNumber(a, n)
	case map[string]any:
		m, ok := b.(map[string]any)
		if !ok || len(a) != len(m) {
			return false
		}
		for k, v := range a {
			w, ok := m[k]
			if !ok || !same(v, w) {
				return false
			}
		}
		return true
	case []any:
		l, ok := b.([]any)
		if !ok || len(a) != len(l) {
			return false
		}
		for i := range a {
			if !same(a[i], l[i]) {
				return false
			}
		}
		return true
	}
	return reflect.DeepEqual(a, b)
}

func sameNumber(a, b json.Number) bool {
	ai, aerr := a.Int64()
	bi, berr := b.Int64()
	if aerr == nil && berr == nil {
		return ai == bi
	}
	af, afErr := a.Float64()
	bf, bfErr := b.Float64()
	if afErr != nil || bfErr != nil || af != bf {
		return false
	}
	// One side is an integer literal: the float must be exactly that integer, so 2^53+1 never equals 2^53.
	switch {
	case aerr == nil:
		return float64(ai) == af && int64(bf) == ai
	case berr == nil:
		return float64(bi) == bf && int64(af) == bi
	}
	return true
}

func asObj(v any) obj {
	o, ok := v.(obj)
	if !ok {
		panic(fmt.Sprintf("want object, got %T", v))
	}
	return o
}

// Decoding. Every helper panics on a malformed record, which replay turns into a failure.

func field(v any, name string) any {
	o, ok := v.(obj)
	if !ok {
		panic(fmt.Sprintf("want object for %s, got %T", name, v))
	}
	value, ok := o[name]
	if !ok {
		panic(fmt.Sprintf("missing field %s in %v", name, o["$"]))
	}
	return value
}

func tag(v any) string {
	o, ok := v.(obj)
	if !ok {
		panic(fmt.Sprintf("want tagged object, got %T", v))
	}
	s, _ := o["$"].(string)
	return s
}

func integer(v any) int64 {
	n, ok := v.(json.Number)
	if !ok {
		panic(fmt.Sprintf("want integer, got %T %v", v, v))
	}
	i, err := n.Int64()
	if err != nil {
		panic(fmt.Sprintf("want integer, got %s", n))
	}
	return i
}

func float(v any) float64 {
	if special, ok := v.(obj); ok {
		if f, ok := special["$float"].(string); ok {
			return map[string]float64{"nan": math.NaN(), "inf": math.Inf(1), "-inf": math.Inf(-1)}[f]
		}
		if big, ok := special["$bigint"].(string); ok {
			f, err := strconv.ParseFloat(big, 64)
			if err != nil && !errors.Is(err, strconv.ErrRange) {
				panic(err)
			}
			return f
		}
	}
	n, ok := v.(json.Number)
	if !ok {
		panic(fmt.Sprintf("want number, got %T", v))
	}
	f, err := n.Float64()
	if err != nil {
		panic(err)
	}
	return f
}

func str(v any) string {
	s, ok := v.(string)
	if !ok {
		panic(fmt.Sprintf("want string, got %T", v))
	}
	return s
}

func boolean(v any) bool {
	b, ok := v.(bool)
	if !ok {
		panic(fmt.Sprintf("want bool, got %T", v))
	}
	return b
}

func list(v any) []any {
	l, ok := v.([]any)
	if !ok {
		panic(fmt.Sprintf("want list, got %T", v))
	}
	return l
}

func optInstant(v any) *model.MonotonicNS {
	if v == nil {
		return nil
	}
	at := model.MonotonicNS(integer(v))
	return &at
}

func key(v any) model.SessionKey {
	return model.SessionKey{DeviceID: model.DeviceID(str(field(v, "device_id"))),
		Generation: model.Generation(integer(field(v, "generation")))}
}

var sessionPhases = map[string]model.SessionPhase{
	"CLAIMED": model.PhaseClaimed, "BOOTING": model.PhaseBooting, "READY": model.PhaseReady,
	"STOPPING": model.PhaseStopping, "FAILED": model.PhaseFailed, "CLEANING": model.PhaseCleaning,
	"ENDED": model.PhaseEnded, "CLEANED": model.PhaseCleaned,
}

func snapshot(v any) model.Snapshot {
	return model.Snapshot{
		Revision: model.Revision(integer(field(v, "revision"))), Session: key(field(v, "session_key")),
		Owner: model.Owner(str(field(v, "owner"))), Phase: sessionPhases[str(field(v, "phase"))],
		AppEpoch: model.AppEpoch(integer(field(v, "app_epoch"))), TimeScale: model.TimeScale(integer(field(v, "time_scale"))),
	}
}

func slot(v any) model.Slot {
	switch tag(v) {
	case "lifecycle.Vacant":
		return model.Vacant{DeviceID: model.DeviceID(str(field(v, "device_id"))),
			Revision: model.Revision(integer(field(v, "revision"))), Generation: model.Generation(integer(field(v, "generation")))}
	case "model.Snapshot":
		return snapshot(v)
	}
	panic("unknown slot " + tag(v))
}

func space(v any) model.Space {
	return map[string]model.Space{"INTERFACE": model.SpaceInterface, "DISPLAY": model.SpaceDisplay}[str(v)]
}

func point(v any) model.Point {
	return model.Point{X: float(field(v, "x")), Y: float(field(v, "y")), Space: space(field(v, "space"))}
}

func geometry(v any) model.Geometry {
	orientation := map[string]model.Orientation{"PORTRAIT": model.Portrait, "UPSIDE_DOWN": model.UpsideDown,
		"LANDSCAPE_RIGHT": model.LandscapeRight, "LANDSCAPE_LEFT": model.LandscapeLeft}[str(field(v, "orientation"))]
	return model.Geometry{Width: integer(field(v, "width")), Height: integer(field(v, "height")), Orientation: orientation}
}

var expectationNames = map[string]model.Expectation{
	"VISIBLE": model.ExpectVisible, "GONE": model.ExpectGone, "CHANGE": model.ExpectChange,
	"NAVIGATED": model.ExpectNavigated,
}

func expected(v any) model.Expected {
	if name, ok := v.(string); ok {
		if name == "NONE" {
			return model.ExpectNothing
		}
		return model.Expect(expectationNames[name])
	}
	var set model.Expected
	for _, name := range list(field(v, "requirements")) {
		set |= model.Expect(expectationNames[str(name)])
	}
	return set
}

func waitMode(v any) model.WaitMode {
	return map[string]model.WaitMode{"SETTLE": model.WaitSettle, "IMMEDIATE": model.WaitImmediate}[str(v)]
}

func deviceMode(v any) model.DeviceMode {
	return map[string]model.DeviceMode{"CONTROL": model.ModeControl, "MAILBOX": model.ModeMailbox,
		"FRAME_STEP": model.ModeFrameStep}[str(v)]
}

func route(v any) model.Route {
	return map[string]model.Route{"CONTROL": model.RouteControl, "MAILBOX": model.RouteMailbox}[str(v)]
}

func ptr[T any](v T) *T { return &v }

func appMS(v any) model.AppMilliseconds {
	ms, err := model.NewAppMilliseconds(integer(v))
	if err != nil {
		panic(err)
	}
	return ms
}

func tapArgs(v any) model.TapArgs {
	hold, err := model.NewAppMilliseconds(integer(field(v, "hold")))
	if err != nil {
		panic(err)
	}
	return model.TapArgs{Point: point(field(v, "point")), Hold: hold, Expectation: expected(field(v, "expectation")),
		Wait: waitMode(field(v, "wait"))}
}

func plan(v any) model.InputPlan {
	return model.InputPlan{
		Session: key(field(v, "session_key")), AppEpoch: model.AppEpoch(integer(field(v, "app_epoch"))),
		Point: point(field(v, "point")), Hold: appMS(field(v, "hold")),
		Route: route(field(v, "route")), Wait: waitMode(field(v, "wait")), Expectation: expected(field(v, "expectation")),
	}
}

func receiptFields(v any) model.Receipt {
	r := model.Receipt{Session: key(field(v, "session_key")), AppEpoch: model.AppEpoch(integer(field(v, "app_epoch"))),
		RequestID: model.RequestID(str(field(v, "request_id"))), At: model.MonotonicNS(integer(field(v, "at")))}
	if plan, ok := v.(obj)["injector_plan"]; ok && plan != nil {
		r.InjectorPlan = model.PlanID(integer(plan))
	}
	return r
}

func actionReceipt(v any) model.ActionReceipt {
	switch tag(v) {
	case "model.QueuedReceipt":
		return model.QueuedReceipt{Receipt: receiptFields(v)}
	case "model.DeliveredReceipt":
		return model.DeliveredReceipt{Receipt: receiptFields(v)}
	}
	panic("unknown receipt " + tag(v))
}

func budgetOf(v any) model.Budget {
	return model.Budget{Deadline: model.MonotonicNS(integer(field(v, "deadline")))}
}

func rect(v any) *model.Rect {
	if v == nil {
		return nil
	}
	return &model.Rect{X: integer(field(v, "x")), Y: integer(field(v, "y")), Width: integer(field(v, "width")),
		Height: integer(field(v, "height")), Space: space(field(v, "space"))}
}

func tiles(v any) *model.TileDamage {
	if v == nil {
		return nil
	}
	var ids []int64
	for _, id := range list(field(v, "tiles")) {
		ids = append(ids, integer(id))
	}
	d, err := model.NewTileDamage(ids, integer(field(v, "total")))
	if err != nil {
		panic(err)
	}
	return &d
}

func axOf(v any) model.AX {
	ax := model.AX{TargetPresent: boolean(field(v, "target_present")), Hit: boolean(field(v, "hit")),
		Frame: rect(field(v, "frame")), StableReads: integer(field(v, "stable_reads"))}
	if id := field(v, "screen_id"); id != nil {
		ax.ScreenID = model.ScreenID(str(id))
	}
	if gone := field(v, "gone_target_present"); gone != nil {
		b := boolean(gone)
		ax.GoneTargetPresent = &b
	}
	return ax
}

func evidence(v any) model.Evidence {
	switch tag(v) {
	case "model.Activity":
		a := model.Activity{Count: integer(field(v, "count")), Damage: rect(field(v, "damage")),
			AnimationPending: boolean(field(v, "animation_pending"))}
		if demand := field(v, "demand_served"); demand != nil {
			a.DemandServed = model.RenderRequestID(str(demand))
		}
		return a
	case "model.LayerHash":
		return model.LayerHash{Value: str(field(v, "value")), Pinned: boolean(field(v, "pinned"))}
	case "model.LayerHashUnavailable":
		return model.LayerHashUnavailable{}
	case "model.AX":
		return axOf(v)
	case "model.PixelDiff":
		return model.PixelDiff{Changed: rect(field(v, "changed")), TileDamage: tiles(field(v, "tile_damage"))}
	}
	panic("unknown evidence " + tag(v))
}

func sample(v any) model.SampleIdentity {
	return model.SampleIdentity{Session: key(field(v, "session_key")), AppEpoch: model.AppEpoch(integer(field(v, "app_epoch"))),
		Sequence: model.Sequence(integer(field(v, "sequence"))), At: model.MonotonicNS(integer(field(v, "at")))}
}

func presented(v any) *model.Presented {
	if v == nil {
		return nil
	}
	p := model.Presented{Sample: sample(field(v, "sample")), PresentedAt: model.MonotonicNS(integer(field(v, "presented_at")))}
	for _, item := range list(field(v, "evidence")) {
		p.Evidence = append(p.Evidence, evidence(item))
	}
	return &p
}

func observation(v any) model.Observation {
	if v == nil {
		return nil
	}
	switch tag(v) {
	case "model.Presented":
		return *presented(v)
	case "model.ModelOnly":
		return model.AXOnly{Sample: sample(field(v, "sample")), Evidence: axOf(field(v, "evidence"))}
	case "model.Stale":
		return model.Stale{Sample: sample(field(v, "sample"))}
	case "model.Missing":
		return model.Missing{Sample: sample(field(v, "sample"))}
	}
	panic("unknown observation " + tag(v))
}

var motions = map[string]settle.Motion{"UNKNOWN": settle.MotionUnknown, "MOVING": settle.MotionMoving,
	"STILL": settle.MotionStill}

func settleState(v any) settle.State {
	switch tag(v) {
	case "settle.Sampling":
	case "settle.Settled":
		return settle.SettledOutcome{Observation: presented(field(v, "observation")),
			LocalizedMotion: rect(field(v, "localized_motion"))}
	case "settle.MovingAtDeadline":
		return settle.MovingAtDeadlineOutcome{LastMoving: presented(field(v, "last_moving"))}
	case "settle.EvidenceUnavailable":
		return settle.EvidenceUnavailableOutcome{}
	case "settle.NotDelivered":
		receipt, ok := actionReceipt(field(v, "receipt")).(model.QueuedReceipt)
		if !ok {
			panic("not delivered without a queued receipt")
		}
		return settle.NotDeliveredOutcome{Receipt: receipt}
	case "settle.Invalidated":
		return settle.InvalidatedOutcome{Session: key(field(v, "session_key")),
			AppEpoch: model.AppEpoch(integer(field(v, "app_epoch")))}
	default:
		panic("unknown settle state " + tag(v))
	}
	w := field(v, "windows")
	s := &settle.SamplingState{
		Receipt: actionReceipt(field(v, "receipt")), Budget: budgetOf(field(v, "budget")),
		Windows: settle.Windows{Interval: model.HostDurationNS(integer(field(w, "interval"))),
			Quiet: model.HostDurationNS(integer(field(w, "quiet"))), Unchanged: model.HostDurationNS(integer(field(w, "unchanged")))},
		Geometry: geometry(field(v, "geometry")), Expectation: expected(field(v, "expectation")),
		LastNow: model.MonotonicNS(integer(field(v, "last_now"))), Baseline: presented(field(v, "baseline")),
		Previous: presented(field(v, "previous")), QuietSince: optInstant(field(v, "quiet_since")),
		Changed: boolean(field(v, "changed")), Motion: motions[str(field(v, "motion"))],
		LastMoving: presented(field(v, "last_moving")), FirstSample: optInstant(field(v, "first_sample_at")),
		LastOutside: optInstant(field(v, "last_outside_at")),
	}
	if boolean(field(v, "$prev_is_moving")) {
		s.LastMoving = s.Previous
	}
	if loop := field(v, "loop"); loop != nil {
		s.Loop = &settle.LoopPolicy{MaxShare: float(field(loop, "max_share")),
			Hold: model.HostDurationNS(integer(field(loop, "hold")))}
	}
	if loc := field(v, "localized"); loc != nil {
		s.Localized = &settle.LocalizedMotion{Region: *rect(field(loc, "region")),
			Since: model.MonotonicNS(integer(field(loc, "since"))), Last: model.MonotonicNS(integer(field(loc, "last"))),
			Tiles: tiles(field(loc, "tiles"))}
	}
	return s
}

func settleEvent(v any) settle.Event {
	switch tag(v) {
	case "settle.Sample":
		return settle.Sample{At: model.MonotonicNS(integer(field(v, "now"))), Observation: observation(field(v, "observation"))}
	case "settle.SessionChanged":
		return settle.SessionChanged{At: model.MonotonicNS(integer(field(v, "now"))), Session: key(field(v, "session_key")),
			AppEpoch: model.AppEpoch(integer(field(v, "app_epoch")))}
	}
	panic("unknown settle event " + tag(v))
}

func lifecycleEvent(v any) lifecycle.Event {
	if tag(v) == "lifecycle.Claim" {
		return lifecycle.Claim{Owner: model.Owner(str(field(v, "owner"))), TimeScale: model.TimeScale(integer(field(v, "time_scale")))}
	}
	id := lifecycle.SessionEvent{Session: key(field(v, "session_key")), AppEpoch: model.AppEpoch(integer(field(v, "app_epoch")))}
	switch tag(v) {
	case "lifecycle.Start":
		return lifecycle.Start(id)
	case "lifecycle.Relaunch":
		return lifecycle.Relaunch(id)
	case "lifecycle.BecameReady":
		return lifecycle.BecameReady(id)
	case "lifecycle.Stop":
		return lifecycle.Stop(id)
	case "lifecycle.Fault":
		return lifecycle.Fault(id)
	case "lifecycle.BeginCleanup":
		return lifecycle.BeginCleanup(id)
	case "lifecycle.FinishedCleanup":
		return lifecycle.FinishedCleanup(id)
	}
	panic("unknown lifecycle event " + tag(v))
}

func commandError(v any) model.CommandError {
	code, _ := model.ParseErrorCode(str(field(v, "code")))
	phase, _ := model.ParseErrorPhase(str(field(v, "phase")))
	effect, _ := model.ParseEffectStatus(str(field(v, "effect")))
	return model.Fail(code, phase, effect, str(field(v, "reason")))
}

func operation(v any) request.Operation {
	return request.Operation{Owner: model.Owner(str(field(v, "owner"))),
		RequestID: model.RequestID(str(field(v, "request_id"))), Plan: plan(field(v, "plan"))}
}

func requestState(v any) request.State {
	op := operation(field(v, "operation"))
	switch tag(v) {
	case "request.Admitted":
		return request.AdmittedState{Op: op}
	case "request.IntentRecorded":
		return request.IntentRecordedState{Op: op}
	case "request.Injected":
		return request.InjectedState{Op: op}
	case "request.Queued":
		receipt, ok := actionReceipt(field(v, "receipt")).(model.QueuedReceipt)
		if !ok {
			panic("queued state without a queued receipt")
		}
		return request.QueuedState{Op: op, Receipt: receipt}
	case "request.Delivered":
		receipt, ok := actionReceipt(field(v, "receipt")).(model.DeliveredReceipt)
		if !ok {
			panic("delivered state without a delivered receipt")
		}
		return request.DeliveredState{Op: op, Receipt: receipt}
	case "request.Rejected":
		return request.RejectedState{Op: op, Error: commandError(field(v, "error"))}
	case "request.OutcomeUnknown":
		return request.OutcomeUnknownState{Op: op}
	}
	panic("unknown request state " + tag(v))
}

func requestEvent(v any) request.Event {
	switch tag(v) {
	case "request.Persist":
		return request.Persist{}
	case "request.BeginInjection":
		return request.BeginInjection{}
	case "request.LostReceipt":
		return request.LostReceipt{}
	case "request.InjectionRejected":
		return request.InjectionRejected{Error: commandError(field(v, "error"))}
	case "model.QueuedReceipt", "model.DeliveredReceipt":
		return request.ReceiptArrived{Receipt: actionReceipt(v)}
	}
	panic("unknown request event " + tag(v))
}

func markers(v any) readiness.Markers {
	var names []string
	for _, name := range list(v) {
		names = append(names, str(name))
	}
	return readiness.NewMarkers(names...)
}

func identity(v any) readiness.Identity {
	return readiness.Identity{Session: key(field(v, "session_key")), AppEpoch: model.AppEpoch(integer(field(v, "app_epoch")))}
}

func hostEvidence(v any) readiness.HostEvidence {
	return readiness.HostEvidence{Identity: identity(field(v, "identity")), AppAlive: boolean(field(v, "app_alive")),
		FirstUIPresented: boolean(field(v, "first_ui_presented")), AXPresent: boolean(field(v, "ax_present")),
		ExtensionMarkers: markers(field(v, "extension_markers"))}
}

func readinessState(v any) readiness.State {
	switch tag(v) {
	case "readiness.Waiting":
		return readiness.WaitingState{Identity: identity(field(v, "identity")),
			RequiredMarkers: markers(field(v, "required_markers"))}
	case "readiness.Ready":
		return readiness.ReadyState{Evidence: hostEvidence(field(v, "evidence"))}
	case "readiness.Failed":
		return readiness.FailedState{Identity: identity(field(v, "identity"))}
	}
	panic("unknown readiness state " + tag(v))
}

func readinessEvent(v any) readiness.Event {
	switch tag(v) {
	case "readiness.HostEvidence":
		return hostEvidence(v)
	case "readiness.Deadline":
		return readiness.Deadline{Identity: identity(field(v, "identity"))}
	}
	panic("unknown readiness event " + tag(v))
}

// Encoding into the recorder's form.

func encKey(k model.SessionKey) obj {
	return obj{"$": "model.SessionKey", "device_id": string(k.DeviceID), "generation": int64(k.Generation)}
}

func upper(s fmt.Stringer) string { return strings.ToUpper(s.String()) }

func encSnapshot(s *model.Snapshot) obj {
	return obj{"$": "model.Snapshot", "revision": int64(s.Revision), "session_key": encKey(s.Session),
		"owner": string(s.Owner), "phase": upper(s.Phase), "app_epoch": int64(s.AppEpoch), "time_scale": int64(s.TimeScale)}
}

func encVacant(v model.Vacant) obj {
	return obj{"$": "lifecycle.Vacant", "device_id": string(v.DeviceID), "revision": int64(v.Revision),
		"generation": int64(v.Generation)}
}

func encPoint(p model.Point) obj {
	return obj{"$": "model.Point", "x": p.X, "y": p.Y, "space": upper(p.Space)}
}

func encExpected(e model.Expected) any {
	reqs := e.Requirements()
	switch len(reqs) {
	case 0:
		return "NONE"
	case 1:
		return upper(reqs[0])
	}
	names := []string{}
	for _, r := range reqs {
		names = append(names, upper(r))
	}
	sort.Strings(names)
	return obj{"$": "model.CompositeExpectation", "requirements": names}
}

func encPlan(p *model.InputPlan) obj {
	return obj{"$": "model.InputPlan", "session_key": encKey(p.Session), "app_epoch": int64(p.AppEpoch),
		"point": encPoint(p.Point), "hold": int64(p.Hold), "route": upper(p.Route), "wait": upper(p.Wait),
		"expectation": encExpected(p.Expectation)}
}

func encCommandError(e model.CommandError) obj {
	return obj{"$": "model.CommandError", "code": e.Code.String(), "phase": e.Phase.String(), "effect": e.Effect.String(),
		"reason": e.Reason}
}

func encReceipt(r model.ActionReceipt) obj {
	f, _ := model.ReceiptOf(r)
	name := "model.DeliveredReceipt"
	if _, queued := r.(model.QueuedReceipt); queued {
		name = "model.QueuedReceipt"
	}
	out := obj{"$": name, "session_key": encKey(f.Session), "app_epoch": int64(f.AppEpoch),
		"request_id": string(f.RequestID), "at": int64(f.At)}
	if f.InjectorPlan != 0 {
		out["injector_plan"] = int64(f.InjectorPlan)
	}
	return out
}

func encRect(r *model.Rect) any {
	if r == nil {
		return nil
	}
	return obj{"$": "model.Rect", "x": r.X, "y": r.Y, "width": r.Width, "height": r.Height, "space": upper(r.Space)}
}

func encTiles(d *model.TileDamage) any {
	if d == nil {
		return nil
	}
	return obj{"$": "model.TileDamage", "tiles": d.Tiles, "total": d.Total}
}

func optString[T ~string](s T) any {
	if s == "" {
		return nil
	}
	return string(s)
}

func encAX(a *model.AX) obj {
	var gone any
	if a.GoneTargetPresent != nil {
		gone = *a.GoneTargetPresent
	}
	return obj{"$": "model.AX", "target_present": a.TargetPresent, "hit": a.Hit, "frame": encRect(a.Frame),
		"stable_reads": a.StableReads, "screen_id": optString(a.ScreenID), "gone_target_present": gone}
}

func encEvidence(e model.Evidence) obj {
	switch e := e.(type) {
	case model.Activity:
		return obj{"$": "model.Activity", "count": e.Count, "damage": encRect(e.Damage),
			"animation_pending": e.AnimationPending, "demand_served": optString(e.DemandServed)}
	case model.LayerHash:
		return obj{"$": "model.LayerHash", "value": e.Value, "pinned": e.Pinned}
	case model.LayerHashUnavailable:
		return obj{"$": "model.LayerHashUnavailable"}
	case model.AX:
		return encAX(&e)
	case model.PixelDiff:
		return obj{"$": "model.PixelDiff", "changed": encRect(e.Changed), "tile_damage": encTiles(e.TileDamage)}
	}
	panic(fmt.Sprintf("unknown evidence %T", e))
}

func encSample(s model.SampleIdentity) obj {
	return obj{"$": "model.SampleIdentity", "session_key": encKey(s.Session), "app_epoch": int64(s.AppEpoch),
		"sequence": int64(s.Sequence), "at": int64(s.At)}
}

func encPresented(p *model.Presented) any {
	if p == nil {
		return nil
	}
	items := []any{}
	for _, e := range p.Evidence {
		items = append(items, encEvidence(e))
	}
	return obj{"$": "model.Presented", "sample": encSample(p.Sample), "presented_at": int64(p.PresentedAt),
		"evidence": items}
}

func encInstant(at *model.MonotonicNS) any {
	if at == nil {
		return nil
	}
	return int64(*at)
}

func encSettleState(s settle.State) obj {
	switch s := s.(type) {
	case *settle.SamplingState:
		var loop, loc any
		if s.Loop != nil {
			loop = obj{"$": "settle.LoopPolicy", "max_share": s.Loop.MaxShare, "hold": int64(s.Loop.Hold)}
		}
		if s.Localized != nil {
			loc = obj{"$": "settle.LocalizedMotion", "region": encRect(&s.Localized.Region), "since": int64(s.Localized.Since),
				"last": int64(s.Localized.Last), "tiles": encTiles(s.Localized.Tiles)}
		}
		return obj{
			"$": "settle.Sampling", "receipt": encReceipt(s.Receipt),
			"budget":  obj{"$": "model.Budget", "deadline": int64(s.Budget.Deadline)},
			"windows": obj{"$": "settle.Windows", "interval": int64(s.Windows.Interval), "quiet": int64(s.Windows.Quiet), "unchanged": int64(s.Windows.Unchanged)},
			"geometry": obj{"$": "model.Geometry", "width": s.Geometry.Width, "height": s.Geometry.Height,
				"orientation": upper(s.Geometry.Orientation)},
			"expectation": encExpected(s.Expectation), "last_now": int64(s.LastNow), "baseline": encPresented(s.Baseline),
			"previous": encPresented(s.Previous), "quiet_since": encInstant(s.QuietSince), "changed": s.Changed,
			"motion": upper(s.Motion), "last_moving": encPresented(s.LastMoving), "loop": loop, "localized": loc,
			"first_sample_at": encInstant(s.FirstSample), "last_outside_at": encInstant(s.LastOutside),
			"$prev_is_moving": s.Previous != nil && s.Previous == s.LastMoving,
		}
	case settle.SettledOutcome:
		return obj{"$": "settle.Settled", "observation": encPresented(s.Observation),
			"localized_motion": encRect(s.LocalizedMotion)}
	case settle.MovingAtDeadlineOutcome:
		return obj{"$": "settle.MovingAtDeadline", "last_moving": encPresented(s.LastMoving)}
	case settle.EvidenceUnavailableOutcome:
		return obj{"$": "settle.EvidenceUnavailable"}
	case settle.NotDeliveredOutcome:
		return obj{"$": "settle.NotDelivered", "receipt": encReceipt(s.Receipt)}
	case settle.InvalidatedOutcome:
		return obj{"$": "settle.Invalidated", "session_key": encKey(s.Session), "app_epoch": int64(s.AppEpoch)}
	}
	panic(fmt.Sprintf("unknown settle state %T", s))
}

func encDecision(d settle.Decision) obj {
	if at, ok := d.(settle.ObserveAt); ok {
		return obj{"$": "settle.ObserveAt", "at": int64(at.At)}
	}
	outcome, ok := d.(settle.Outcome)
	if !ok {
		panic(fmt.Sprintf("unknown decision %T", d))
	}
	return encSettleState(outcome)
}

func encOperation(op *request.Operation) obj {
	return obj{"$": "request.Operation", "owner": string(op.Owner), "request_id": string(op.RequestID),
		"plan": encPlan(&op.Plan)}
}

func encRequestState(s request.State) obj {
	names := map[request.Phase]string{request.Admitted: "Admitted", request.IntentRecorded: "IntentRecorded",
		request.Injected: "Injected", request.Queued: "Queued", request.Delivered: "Delivered",
		request.Rejected: "Rejected", request.OutcomeUnknown: "OutcomeUnknown"}
	out := obj{"$": "request." + names[s.Phase()], "operation": encOperation(ptr(request.OperationOf(s)))}
	switch s := s.(type) {
	case request.QueuedState:
		out["receipt"] = encReceipt(s.Receipt)
	case request.DeliveredState:
		out["receipt"] = encReceipt(s.Receipt)
	case request.RejectedState:
		out["error"] = encCommandError(s.Error)
	case request.AdmittedState, request.IntentRecordedState, request.InjectedState, request.OutcomeUnknownState:
	}
	return out
}

func encRequestEffect(e request.Effect) obj {
	switch e := e.(type) {
	case request.RecordIntent:
		return obj{"$": "request.RecordIntent", "state": encRequestState(e.State)}
	case request.Inject:
		return obj{"$": "request.Inject", "state": encRequestState(e.State)}
	case request.RecordResult:
		return obj{"$": "request.RecordResult", "state": encRequestState(e.State)}
	}
	panic(fmt.Sprintf("unknown request effect %T", e))
}

func encIdentity(i readiness.Identity) obj {
	return obj{"$": "readiness.Identity", "session_key": encKey(i.Session), "app_epoch": int64(i.AppEpoch)}
}

func encMarkers(m readiness.Markers) []string {
	if m == nil {
		return []string{}
	}
	return m
}

func encReadinessState(s readiness.State) obj {
	switch s := s.(type) {
	case readiness.WaitingState:
		return obj{"$": "readiness.Waiting", "identity": encIdentity(s.Identity),
			"required_markers": encMarkers(s.RequiredMarkers)}
	case readiness.ReadyState:
		e := s.Evidence
		return obj{"$": "readiness.Ready", "evidence": obj{"$": "readiness.HostEvidence",
			"identity": encIdentity(e.Identity), "app_alive": e.AppAlive, "first_ui_presented": e.FirstUIPresented,
			"ax_present": e.AXPresent, "extension_markers": encMarkers(e.ExtensionMarkers)}}
	case readiness.FailedState:
		return obj{"$": "readiness.Failed", "identity": encIdentity(s.Identity)}
	}
	panic(fmt.Sprintf("unknown readiness state %T", s))
}

func encReadinessEffect(e readiness.Effect) obj {
	switch e := e.(type) {
	case readiness.PublishReady:
		return obj{"$": "readiness.PublishReady", "identity": encIdentity(e.Identity)}
	case readiness.CollectEvidence:
		return obj{"$": "readiness.CollectEvidence", "identity": encIdentity(e.Identity)}
	}
	panic(fmt.Sprintf("unknown readiness effect %T", e))
}

// replayChain runs a recorded explorer sequence on Go's own states: each decision and the final state must match.
func replayChain(r *record) string {
	state := settleState(r.In[0])
	events := list(r.In[1])
	want := list(list(r.Out)[0])
	if len(events) != len(want) {
		return "chain record is malformed"
	}
	for i, raw := range events {
		next, decision, err := settle.Advance(state, settleEvent(raw))
		if err != nil {
			return fmt.Sprintf("step %d: Go failed with %v", i, err)
		}
		if !same(normalize(encDecision(decision)), want[i]) {
			return fmt.Sprintf("step %d decision differs\n python: %s\n     go: %s", i, compact(want[i]),
				compact(encDecision(decision)))
		}
		state = next
	}
	if !same(normalize(encSettleState(state)), list(r.Out)[1]) {
		return fmt.Sprintf("final state differs\n python: %s\n     go: %s", compact(list(r.Out)[1]),
			compact(encSettleState(state)))
	}
	return ""
}

// validateRecord checks that Go's validation accepts exactly the raw inputs Python's constructors accept.
func validateRecord(r *record) string {
	class, fields := str(r.In[0]), r.In[1]
	var err error
	switch class {
	case "model.Point":
		err = point(fields).Validate()
	case "model.SessionKey":
		err = key(fields).Validate()
	case "model.Snapshot":
		snap := snapshot(fields)
		err = snap.Validate()
	case "model.Geometry":
		err = geometry(fields).Validate()
	case "model.TapArgs":
		var hold model.AppMilliseconds
		if hold, err = model.NewAppMilliseconds(integer(field(fields, "hold"))); err == nil {
			err = model.TapArgs{Point: point(field(fields, "point")), Hold: hold, Wait: model.WaitSettle}.Validate()
		}
	case "model.Rect":
		err = rect(fields).Validate()
	case "model.Activity", "model.LayerHash", "model.AX", "model.PixelDiff":
		o := asObj(fields)
		o["$"] = class
		for _, name := range []string{"screen_id", "gone_target_present", "demand_served"} {
			if _, ok := o[name]; !ok {
				o[name] = nil
			}
		}
		err = model.ValidateEvidence(evidence(o))
	case "model.TileDamage":
		var ids []int64
		for _, id := range list(field(fields, "tiles")) {
			ids = append(ids, integer(id))
		}
		err = model.TileDamage{Tiles: ids, Total: integer(field(fields, "total"))}.Validate()
	case "model.SampleIdentity":
		err = sample(fields).Validate()
	case "model.Presented":
		err = model.ValidateObservation(*presented(fields))
	case "model.Budget":
		err = budgetOf(fields).Validate()
	case "settle.Windows":
		err = settle.Windows{Interval: model.HostDurationNS(integer(field(fields, "interval"))),
			Quiet:     model.HostDurationNS(integer(field(fields, "quiet"))),
			Unchanged: model.HostDurationNS(integer(field(fields, "unchanged")))}.Validate()
	case "settle.LoopPolicy":
		err = settle.LoopPolicy{MaxShare: float(field(fields, "max_share")),
			Hold: model.HostDurationNS(integer(field(fields, "hold")))}.Validate()
	case "model.DeliveredReceipt":
		o := asObj(fields)
		o["$"] = class
		err = model.ValidateReceipt(actionReceipt(o))
	case "model.InputPlan":
		err = plan(fields).Validate()
	case "request.Operation":
		op := operation(fields)
		err = op.Validate()
	default:
		return "unknown validation class " + class
	}
	if accepted, want := err == nil, boolean(r.Out); accepted != want {
		return fmt.Sprintf("%s: Go accepted=%v (%v), Python accepted=%v", class, accepted, err, want)
	}
	return ""
}

// operationCAS checks the operation policy against Python's. Go's policy is strictly tighter (review finding 5):
// whatever Go accepts Python accepts, and every pair only Python accepts is a receipt for another request, a
// rejection with an effect, or a delivery earlier than its queued receipt.
func operationCAS(r *record) string {
	var expected request.State
	if r.In[0] != nil {
		expected = requestState(r.In[0])
	}
	replacement := requestState(r.In[1])
	got, python := request.CanReplace(expected, replacement), boolean(r.Out)
	if got && !python && (expected == nil || !directIntentResult(expected.Phase(), replacement.Phase())) {
		return "Go accepted a swap Python refused"
	}
	if python && !got {
		tighter := request.ValidateState(replacement) != nil || (expected != nil && request.ValidateState(expected) != nil)
		if q, ok := expected.(request.QueuedState); ok {
			if d, ok := replacement.(request.DeliveredState); ok && d.Receipt.At < q.Receipt.At {
				tighter = true
			}
		}
		if !tighter {
			return "Go refused a swap Python accepted, outside the documented tighter cases"
		}
	}
	return ""
}

func TestExactNumberComparison(t *testing.T) {
	cases := []struct {
		a, b string
		want bool
	}{
		{"9007199254740992", "9007199254740993", false},
		{"9007199254740993", "9007199254740993", true},
		{"302", "302.0", true},
		{"302", "302.5", false},
		{"9007199254740993", "9007199254740992.0", false},
	}
	for _, c := range cases {
		if got := sameNumber(json.Number(c.a), json.Number(c.b)); got != c.want {
			t.Errorf("%s vs %s: %v", c.a, c.b, got)
		}
	}
}
