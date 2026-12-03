package sqlite_test

// The rollback rule for the journal. A core decodes every stored payload strictly when it opens the store: one key or value
// the older core does not know, in one row, and it does not start after a rollback. `frostline update --rollback` must work,
// so every row this core writes has to read in the release it would roll back to.
//
// What follows is a FROZEN copy of that release's decoder (alpha-4.38.6, canon/go/adapters/sqlite/store.go and the names in
// domain/model). It uses plain types and literal names on purpose: it must not move when this tree does. Change it only when
// the rollback target moves, by copying the new target's decoder (REVIEW-1764 S4).

import (
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"path/filepath"
	"slices"
	"strings"
	"testing"

	"frostline/adapters/sqlite"
	"frostline/domain/domaintest"
	"frostline/domain/model"
	"frostline/domain/request"
)

const (
	rollbackTarget = "alpha-4.38.6"
	// rollbackSchema is the target's newest schema: it opens a database whose compatibility floor is at most this.
	rollbackSchema = 5
)

type rollbackPayload struct {
	ReceiptAt          *int64   `json:"receipt_at,omitempty"`
	Route              string   `json:"route"`
	Wait               string   `json:"wait"`
	ReceiverEpoch      string   `json:"receiver_epoch,omitempty"`
	Expectations       []string `json:"expectations"`
	Error              []string `json:"error,omitempty"`
	X                  float64  `json:"x"`
	Y                  float64  `json:"y"`
	Epoch              int64    `json:"epoch"`
	Hold               int64    `json:"hold"`
	InjectorPlan       int64    `json:"injector_plan,omitempty"`
	ReceiverGeneration uint64   `json:"receiver_generation,omitempty"`
	Settlement         uint8    `json:"settlement,omitempty"`
}

// rollbackReads is the target's decodeOperation: nil when it reads the row.
func rollbackReads(phase, raw string) error {
	if !slices.Contains([]string{"intent_recorded", "injected", "queued", "delivered", "rejected", "outcome_unknown"}, phase) {
		return fmt.Errorf("phase %q", phase)
	}
	var p rollbackPayload
	dec := json.NewDecoder(strings.NewReader(raw))
	dec.DisallowUnknownFields()
	if err := dec.Decode(&p); err != nil {
		return fmt.Errorf("payload: %w", err)
	}
	if _, err := dec.Token(); !errors.Is(err, io.EOF) {
		return errors.New("payload has trailing data")
	}
	receipt := phase == "queued" || phase == "delivered"
	switch {
	case (p.ReceiptAt != nil) != receipt, p.Settlement != 0 && phase != "delivered", p.InjectorPlan != 0 && !receipt,
		(p.Error != nil) != (phase == "rejected"):
		return fmt.Errorf("fields do not match phase %s", phase)
	case p.Route != "control" && p.Route != "mailbox":
		return fmt.Errorf("route %q", p.Route)
	case p.Wait != "settle" && p.Wait != "immediate":
		return fmt.Errorf("wait %q", p.Wait)
	case p.Settlement > 6 || p.Hold < 0:
		return fmt.Errorf("settlement %d, hold %d", p.Settlement, p.Hold)
	}
	for _, name := range p.Expectations {
		if !slices.Contains([]string{"visible", "gone", "change", "navigated"}, name) {
			return fmt.Errorf("expectation %q", name)
		}
	}
	if phase != "rejected" {
		return nil
	}
	codes := []string{"usage", "denied", "stale-session", "busy", "deadline", "evidence-unavailable", "device-failure",
		"outcome-unknown", "service-restarting"}
	if len(p.Error) != 4 || !slices.Contains(codes, p.Error[0]) || !slices.Contains([]string{"plan", "inject", "settle"}, p.Error[1]) ||
		p.Error[2] != "none" || p.Error[3] == "" {
		return fmt.Errorf("rejection %v", p.Error)
	}
	return nil
}

// journalPaths walk one request into every durable phase, and into a rejection with every error code and stage.
func journalPaths() [][]request.Event {
	queued := domaintest.Queued()
	queued.InjectorPlan = 7
	delivered := domaintest.Receipt()
	delivered.InjectorPlan = 7
	sent := []request.Event{request.Persist{}, request.BeginInjection{}}
	paths := [][]request.Event{
		{request.Persist{}},
		sent,
		append(slices.Clone(sent), request.ReceiptArrived{Receipt: queued}),
		append(slices.Clone(sent), request.ReceiptArrived{Receipt: delivered}),
		// `type`'s observer insert: delivered with no injector plan, its digest keyed by a salt as a secret's plan's is.
		append(slices.Clone(sent), request.ReceiptArrived{Receipt: domaintest.Receipt()}),
		append(slices.Clone(sent), request.LostReceipt{}),
	}
	for _, code := range model.ErrorCodes() {
		for _, stage := range []model.ErrorPhase{model.StagePlan, model.StageInject, model.StageSettle} {
			paths = append(paths, []request.Event{request.Persist{}, request.InjectionRejected{Error: model.Fail(code, stage, model.EffectNone, "x")}})
		}
	}
	return paths
}

func readdressed(event request.Event, id model.RequestID) request.Event {
	arrived, ok := event.(request.ReceiptArrived)
	if !ok {
		return event
	}
	receipt, _ := model.ReceiptOf(arrived.Receipt)
	receipt.RequestID = id
	if _, queued := arrived.Receipt.(model.QueuedReceipt); queued {
		return request.ReceiptArrived{Receipt: model.QueuedReceipt{Receipt: receipt}}
	}
	return request.ReceiptArrived{Receipt: model.DeliveredReceipt{Receipt: receipt}}
}

func TestTheRollbackTargetReadsEveryRowThisCoreWrites(t *testing.T) {
	ctx := t.Context()
	path := filepath.Join(t.TempDir(), "state.sqlite")
	store := open(t, path, sqlite.Options{})
	snap := domaintest.Snapshot()
	if ok, err := store.CompareAndSwap(ctx, nil, &snap); !ok || err != nil {
		t.Fatalf("seed: %v %v", ok, err)
	}
	// A tap, a tap with every expectation, and a gesture (a swipe or keys); each waiting and not.
	var plans []model.InputPlan
	for _, wait := range []model.WaitMode{model.WaitSettle, model.WaitImmediate} {
		tapPlan := domaintest.Plan()
		tapPlan.Wait = wait
		expecting := tapPlan
		for _, one := range model.Expectations() {
			expecting.Expectation |= model.Expect(one)
		}
		gesture := tapPlan
		gesture.Point, gesture.Hold, gesture.Expectation = model.Point{Space: model.SpaceDisplay}, 0, 0
		gesture.Gesture = strings.Repeat("ab", 32)
		plans = append(plans, tapPlan, expecting, gesture)
	}
	written := 0
	for _, plan := range plans {
		for _, events := range journalPaths() {
			written++
			o := request.Operation{Owner: snap.Owner, RequestID: model.RequestID(fmt.Sprintf("r%d", written)), Plan: plan}
			var state, stored request.State = request.AdmittedState{Op: o}, nil
			for _, event := range events {
				next, _, err := request.Transition(state, readdressed(event, o.RequestID))
				if err != nil {
					t.Fatalf("row %d: %v", written, err)
				}
				if ok, err := store.CompareAndSwapOperation(ctx, stored, next); !ok || err != nil {
					t.Fatalf("row %d: %v %v", written, ok, err)
				}
				state, stored = next, next
				// Every intermediate row is one a crash can leave behind.
				var phase, payload string
				must(t, rawDB(t, path).QueryRowContext(ctx, `SELECT phase, payload FROM operations WHERE request_id = ?`,
					string(o.RequestID)).Scan(&phase, &payload))
				if err := rollbackReads(phase, payload); err != nil {
					t.Fatalf("%s cannot read a row this core writes, so it would not start after a rollback: %v\n%s", rollbackTarget, err, payload)
				}
			}
		}
	}
	must(t, store.Close())
	var floor int
	must(t, rawDB(t, path).QueryRowContext(ctx, `SELECT value FROM meta WHERE key = 'compat_floor'`).Scan(&floor))
	if floor > rollbackSchema {
		t.Fatalf("compatibility floor %d: %s (schema %d) refuses this database", floor, rollbackTarget, rollbackSchema)
	}
}

// The copy is as strict as the target: the row the first build of #1764 wrote, which stopped a 4.38.6 core on lab 4, fails.
func TestTheFrozenDecoderRefusesWhatStoppedTheOldCore(t *testing.T) {
	good := `{"route":"control","wait":"settle","expectations":[],"x":0,"y":0,"epoch":1,"hold":0}`
	if err := rollbackReads("intent_recorded", good); err != nil {
		t.Fatal(err)
	}
	for _, bad := range []string{
		strings.Replace(good, `"hold":0`, `"hold":0,"gesture":"ab"`, 1),
		strings.Replace(good, `"hold":0`, `"hold":0,"ext":{}`, 1),
		strings.Replace(good, `"control"`, `"frame_step"`, 1),
		good + `{}`,
	} {
		if rollbackReads("intent_recorded", bad) == nil {
			t.Errorf("accepted %s", bad)
		}
	}
}

// The target's own statements on the owners table, FROZEN (alpha-4.38.6, adapters/sqlite/owners.go): they must run against the
// database this core migrated, and they leave a run's launch, which they do not know of, as it was.
const (
	rollbackOwner    = `SELECT owner FROM owners WHERE kind = ? AND name = ?`
	rollbackSetOwner = `INSERT INTO owners (kind, name, owner, updated) VALUES (?, ?, ?, ?)
		ON CONFLICT (kind, name) DO UPDATE SET owner = excluded.owner, updated = excluded.updated`
	rollbackClaimOwner = `INSERT INTO owners (kind, name, owner, updated) VALUES (?, ?, ?, ?)
		ON CONFLICT (kind, name) DO UPDATE SET updated = excluded.updated WHERE owners.owner = excluded.owner`
	rollbackClearOwner    = `DELETE FROM owners WHERE kind = ? AND name = ?`
	rollbackListOwners    = `SELECT name, owner FROM owners WHERE kind = ? ORDER BY name`
	rollbackReleaseOwners = `SELECT kind, name, owner FROM owners ORDER BY kind, name`
)

func TestTheRollbackTargetKeepsOwnersOverARecordedLaunch(t *testing.T) {
	ctx := t.Context()
	path := filepath.Join(t.TempDir(), "state.sqlite")
	store := open(t, path, sqlite.Options{})
	for _, run := range []string{"r1", "r2", "r3"} {
		must(t, store.SetOwner(ctx, sqlite.OwnerRun, run, "alice"))
	}
	for i, run := range []string{"r1", "r2", "r3"} {
		launched(t, store, fmt.Sprintf("d%d", i), run, appRunOf("L"+run), boxState)
	}
	must(t, store.Close())

	old := rawDB(t, path)
	exec := func(statement string, args ...any) {
		t.Helper()
		if _, err := old.ExecContext(ctx, statement, args...); err != nil {
			t.Fatalf("%s cannot run on this core's database: %v\n%s", rollbackTarget, err, statement)
		}
	}
	exec(rollbackSetOwner, "run", "r1", "bob", 1)     // the old core gives the name to bob
	exec(rollbackClaimOwner, "run", "r2", "alice", 2) // and claims r2 for its owner again
	exec(rollbackSetOwner, "run", "r4", "bob", 3)
	exec(rollbackClearOwner, "run", "r3")
	var owner string
	must(t, old.QueryRowContext(ctx, rollbackOwner, "run", "r1").Scan(&owner))
	if owner != "bob" {
		t.Fatalf("owner %q", owner)
	}
	for _, query := range []struct {
		statement string
		args      []any
		rows      int
	}{{rollbackListOwners, []any{"run"}, 3}, {rollbackReleaseOwners, nil, 3}} {
		rows, err := old.QueryContext(ctx, query.statement, query.args...)
		must(t, err)
		n := 0
		for rows.Next() {
			n++
		}
		must(t, errors.Join(rows.Err(), rows.Close()))
		if n != query.rows {
			t.Fatalf("%d rows, want %d: %s", n, query.rows, query.statement)
		}
	}

	// back on this core: the launches are still there
	again := open(t, path, sqlite.Options{})
	for run, want := range map[string]string{"r1": "Lr1@d0", "r2": "Lr2@d1", "r3": "Lr3@d2", "r4": ""} {
		if got := recorded(t, again, run); got != want {
			t.Errorf("%s after a rollback and back: %q, want %q", run, got, want)
		}
	}
}
