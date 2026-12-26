package sqlite_test

import (
	"context"
	"database/sql"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"reflect"
	"slices"
	"strings"
	"sync"
	"testing"
	"time"

	"frostline/adapters/sqlite"
	"frostline/domain/domaintest"
	"frostline/domain/lifecycle"
	"frostline/domain/model"
	"frostline/domain/request"
	"frostline/domain/settle"
	"frostline/ports"
	"frostline/ports/fake"
)

func open(t *testing.T, path string, opts sqlite.Options) *sqlite.Store {
	t.Helper()
	store, err := sqlite.Open(t.Context(), path, opts)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		if err := store.Close(); err != nil {
			t.Error(err)
		}
	})
	return store
}

func TestSQLiteStoreContract(t *testing.T) {
	fake.StateStoreContract(t, func(t *testing.T, opts fake.StoreOptions) ports.StateStore {
		return open(t, filepath.Join(t.TempDir(), "state.sqlite"),
			sqlite.Options{Capacity: opts.Capacity, MaxTombstones: opts.Tombstones})
	})
}

func op() request.Operation {
	plan := domaintest.Plan()
	plan.Wait = model.WaitImmediate
	return request.Operation{Owner: "owner", RequestID: "request", Plan: plan}
}

// TestInjectedIntentSurvivesRestart ports the SQLite half of test_injected_intent_survives_store_restart_without_
// replaying: an Injected record and the snapshot survive close and reopen, and reconciliation can then settle it.
func TestInjectedIntentSurvivesRestart(t *testing.T) {
	ctx := t.Context()
	path := filepath.Join(t.TempDir(), "state.sqlite")
	before, openErr := sqlite.Open(ctx, path, sqlite.Options{})
	if openErr != nil {
		t.Fatal(openErr)
	}
	snap := domaintest.Snapshot()
	intent := request.IntentRecordedState{Op: op()}
	injected := request.InjectedState{Op: op()}
	if ok, err := before.CompareAndSwap(ctx, nil, &snap); !ok || err != nil {
		t.Fatal(err)
	}
	for _, pair := range [][2]request.State{{nil, intent}, {intent, injected}} {
		if ok, err := before.CompareAndSwapOperation(ctx, pair[0], pair[1]); !ok || err != nil {
			t.Fatal(err)
		}
	}
	if err := before.Close(); err != nil {
		t.Fatal(err)
	}
	after := open(t, path, sqlite.Options{})
	o := op()
	got, found, readErr := after.Operation(ctx, ports.KeyOf(&o))
	if readErr != nil || !found || !reflect.DeepEqual(got, request.State(injected)) {
		t.Fatalf("after restart %#v %v %v", got, found, readErr)
	}
	if loaded, ok, err := after.Load(ctx, snap.Session.DeviceID); err != nil || !ok || loaded != snap {
		t.Fatalf("snapshot %+v %v %v", loaded, ok, err)
	}
	pending, err := after.PendingOperations(ctx)
	if err != nil || !reflect.DeepEqual(pending, []request.State{injected}) {
		t.Fatalf("pending %#v %v", pending, err)
	}
}

func TestEveryRequestStateRoundTrips(t *testing.T) {
	ctx := t.Context()
	store := open(t, filepath.Join(t.TempDir(), "state.sqlite"), sqlite.Options{})
	snap := domaintest.Snapshot()
	if ok, err := store.CompareAndSwap(ctx, nil, &snap); !ok || err != nil {
		t.Fatal(err)
	}
	queued := domaintest.Queued()
	queued.InjectorPlan = 7
	paths := [][]request.Event{
		{request.Persist{}, request.BeginInjection{}, request.ReceiptArrived{Receipt: queued},
			request.ReceiptArrived{Receipt: domaintest.Receipt()}},
		{request.Persist{}, request.BeginInjection{}, request.LostReceipt{}},
		{request.Persist{}, request.InjectionRejected{Error: model.Fail(model.CodeServiceRestarting, model.StagePlan,
			model.EffectNone, "service restarted before injection")}},
	}
	for i, path := range paths {
		o := op()
		o.RequestID = model.RequestID(fmt.Sprintf("request-%d", i))
		for j := range path {
			if r, ok := path[j].(request.ReceiptArrived); ok {
				f, _ := model.ReceiptOf(r.Receipt)
				f.RequestID = o.RequestID
				if _, queuedReceipt := r.Receipt.(model.QueuedReceipt); queuedReceipt {
					path[j] = request.ReceiptArrived{Receipt: model.QueuedReceipt{Receipt: f}}
				} else {
					path[j] = request.ReceiptArrived{Receipt: model.DeliveredReceipt{Receipt: f}}
				}
			}
		}
		var state request.State = request.AdmittedState{Op: o}
		var stored request.State
		for _, event := range path {
			next, _, transitionErr := request.Transition(state, event)
			if transitionErr != nil {
				t.Fatal(transitionErr)
			}
			if ok, err := store.CompareAndSwapOperation(ctx, stored, next); !ok || err != nil {
				t.Fatalf("store %#v: %v", next, err)
			}
			got, _, err := store.Operation(ctx, ports.KeyOf(&o))
			if err != nil || !reflect.DeepEqual(got, next) {
				t.Fatalf("round trip %#v != %#v (%v)", got, next, err)
			}
			state, stored = next, next
		}
	}
}

func TestTransitionsAreLoggedAndRetained(t *testing.T) {
	domaintest.NoneStarted(t)
	ctx := t.Context()
	wall := time.Unix(1_800_000_000, 0)
	store := open(t, filepath.Join(t.TempDir(), "state.sqlite"),
		sqlite.Options{Capacity: 1000, RetainTransitions: 300, Now: func() time.Time { return wall }})
	snap := domaintest.Snapshot()
	if ok, err := store.CompareAndSwap(ctx, nil, &snap); !ok || err != nil {
		t.Fatal(err)
	}
	for i := range 600 {
		o := op()
		o.RequestID = model.RequestID(fmt.Sprintf("r%d", i))
		if ok, err := store.CompareAndSwapOperation(ctx, nil, request.IntentRecordedState{Op: o}); !ok || err != nil {
			t.Fatalf("intent %d: %v", i, err)
		}
	}
	rows, err := store.Transitions(ctx, snap.Session.DeviceID, 10_000)
	if err != nil {
		t.Fatal(err)
	}
	// Retention runs every 256 appends, so the log holds between RetainTransitions and RetainTransitions+256 rows.
	if len(rows) < 300 || len(rows) > 300+256 {
		t.Fatalf("%d rows retained", len(rows))
	}
	newest := rows[0]
	if newest.Kind != "operation" || newest.RequestID != "r599" || newest.From != "" ||
		newest.To != request.IntentRecorded.String() || !newest.Wall.Equal(wall) {
		t.Fatalf("newest row %+v", newest)
	}
	for i := 1; i < len(rows); i++ {
		if rows[i].Seq >= rows[i-1].Seq {
			t.Fatal("log is not append-only")
		}
	}
}

// The schema only grows, so an older core still opens a newer database. The one data rewrite is inside session_docs, a
// table no core below its schema reads (the fence's own field, schema 7).
func TestMigrationsAreAdditive(t *testing.T) {
	for _, stmt := range sqlite.MigrationStatements() {
		normalized := strings.Join(strings.Fields(strings.ToUpper(stmt)), " ")
		additive := strings.HasPrefix(normalized, "CREATE TABLE ") || strings.HasPrefix(normalized, "CREATE INDEX ") ||
			(strings.HasPrefix(normalized, "ALTER TABLE ") && strings.Contains(normalized, " ADD COLUMN ")) ||
			strings.HasPrefix(normalized, "UPDATE SESSION_DOCS SET DOC = ")
		if !additive {
			t.Errorf("non-additive migration statement: %s", stmt)
		}
	}
}

func TestSchemaFloorGatesNewerDatabases(t *testing.T) {
	ctx := t.Context()
	path := filepath.Join(t.TempDir(), "state.sqlite")
	first, openErr := sqlite.Open(ctx, path, sqlite.Options{})
	if openErr != nil {
		t.Fatal(openErr)
	}
	if err := first.Close(); err != nil {
		t.Fatal(err)
	}
	future := sqlite.SchemaVersion() + 1
	raw := rawDB(t, path)
	exec(t, raw, fmt.Sprintf("PRAGMA user_version = %d", future))
	exec(t, raw, "ALTER TABLE sessions ADD COLUMN future_note TEXT")
	// A newer additive schema that this core can still use opens.
	store, err := sqlite.Open(ctx, path, sqlite.Options{})
	if err != nil {
		t.Fatalf("additive newer schema refused: %v", err)
	}
	snap := domaintest.Snapshot()
	if ok, err := store.CompareAndSwap(ctx, nil, &snap); !ok || err != nil {
		t.Fatalf("write to a newer additive schema: %v", err)
	}
	if err := store.Close(); err != nil {
		t.Fatal(err)
	}
	exec(t, raw, fmt.Sprintf("UPDATE meta SET value = %d WHERE key = 'compat_floor'", future))
	if _, err := sqlite.Open(ctx, path, sqlite.Options{}); !errors.Is(err, sqlite.ErrIncompatibleSchema) {
		t.Fatalf("incompatible schema opened: %v", err)
	}
}

func rawDB(t *testing.T, path string) *sql.DB {
	t.Helper()
	db, err := sql.Open("sqlite", "file:"+path)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = db.Close() })
	return db
}

func exec(t *testing.T, db *sql.DB, stmt string) {
	t.Helper()
	if _, err := db.ExecContext(t.Context(), stmt); err != nil {
		t.Fatalf("%s: %v", stmt, err)
	}
}

func TestCorruptRecordsAreUnavailableNotGuessed(t *testing.T) {
	ctx := t.Context()
	path := filepath.Join(t.TempDir(), "state.sqlite")
	store := open(t, path, sqlite.Options{})
	snap := domaintest.Snapshot()
	if ok, err := store.CompareAndSwap(ctx, nil, &snap); !ok || err != nil {
		t.Fatal(err)
	}
	o := op()
	if ok, err := store.CompareAndSwapOperation(ctx, nil, request.IntentRecordedState{Op: o}); !ok || err != nil {
		t.Fatal(err)
	}
	raw := rawDB(t, path)
	valid := `{"epoch":2,"x":1,"y":1,"hold":1,"route":"control","wait":"settle","expectations":[]}`
	for _, payload := range []string{`{"epoch":2}`,
		`{"epoch":2,"x":1,"y":1,"hold":-1,"route":"control","wait":"settle","expectations":[]}`, `not json`,
		`{"epoch":2,"x":1,"y":1,"hold":1,"route":"teleport","wait":"settle","expectations":[]}`,
		`{"epoch":2,"x":1,"y":1,"hold":1,"route":"control","wait":"settle","expectations":[],"extra":1}`,
		valid + `{"epoch":3}`, valid + ` []`,
		`{"epoch":2,"x":1,"y":1,"hold":1,"route":"control","wait":"settle","expectations":[],"receipt_at":5}`,
		`{"epoch":2,"x":1,"y":1,"hold":1,"route":"control","wait":"settle","expectations":[],"error":["busy","plan","none","x"]}`,
		`{"epoch":2,"x":1,"y":1,"hold":1,"route":"control","wait":"settle","expectations":[],"injector_plan":3}`} {
		exec(t, raw, "UPDATE operations SET payload = '"+payload+"'")
		if _, _, err := store.Operation(ctx, ports.KeyOf(&o)); !errors.Is(err, ports.ErrJournalUnavailable) ||
			!errors.Is(err, sqlite.ErrCorruptRecord) {
			t.Errorf("payload %s: %v", payload, err)
		}
	}
	exec(t, raw, "UPDATE operations SET payload = '"+valid+"'")
	if _, err := raw.ExecContext(ctx, "UPDATE operations SET phase = 'teleported'"); err == nil {
		t.Error("the schema accepted an unknown operation phase")
	}
	if _, err := raw.ExecContext(ctx, "INSERT INTO sessions VALUES ('d7', 1, 1, 'o', 'x', 0, 1)"); err == nil {
		t.Error("the schema accepted an unknown session phase")
	}
}

// TestCorruptPhaseIsNeverPrunedNorSentAgain is review finding 4: a row whose phase is unknown (written past the CHECK
// constraint) is never pruned, and its request id is never taken again. It is not among the pending ones, so it does not
// stop the open: whoever asks for it is told (TestADamagedSettledRecordCostsOnlyItself).
func TestCorruptPhaseIsNeverPrunedNorSentAgain(t *testing.T) {
	ctx := t.Context()
	path := filepath.Join(t.TempDir(), "state.sqlite")
	store, openErr := sqlite.Open(ctx, path, sqlite.Options{})
	if openErr != nil {
		t.Fatal(openErr)
	}
	snap := domaintest.Snapshot()
	o := op()
	if ok, err := store.CompareAndSwap(ctx, nil, &snap); !ok || err != nil {
		t.Fatal(err)
	}
	if ok, err := store.CompareAndSwapOperation(ctx, nil, request.IntentRecordedState{Op: o}); !ok || err != nil {
		t.Fatal(err)
	}
	raw := rawDB(t, path)
	exec(t, raw, "PRAGMA ignore_check_constraints = ON")
	exec(t, raw, "UPDATE operations SET phase = 'teleported'")
	if ok, err := store.CompareAndSwapOperation(ctx, nil, request.IntentRecordedState{Op: o}); ok || !errors.Is(err, sqlite.ErrCorruptRecord) {
		t.Errorf("the id of a corrupt row was taken again: %v %v", ok, err)
	}
	reset, _, resetErr := lifecycle.Transition(snap, lifecycle.Reset{Session: snap.Session, AppEpoch: snap.AppEpoch})
	if resetErr != nil {
		t.Fatal(resetErr)
	}
	if ok, err := store.CompareAndSwap(ctx, &snap, &reset); !ok || err != nil {
		t.Fatal(err)
	}
	if _, err := store.PruneOperations(ctx, snap.Session.DeviceID); !errors.Is(err, sqlite.ErrCorruptRecord) {
		t.Errorf("prune passed over a corrupt row: %v", err)
	}
	var rows int
	if err := raw.QueryRowContext(ctx, "SELECT COUNT(*) FROM operations").Scan(&rows); err != nil || rows != 1 {
		t.Fatalf("the corrupt row was deleted: %d %v", rows, err)
	}
	if err := store.Close(); err != nil {
		t.Fatal(err)
	}
	again := open(t, path, sqlite.Options{})
	if _, _, err := again.Operation(ctx, ports.KeyOf(&o)); !errors.Is(err, sqlite.ErrCorruptRecord) {
		t.Fatalf("a corrupt row was read as something: %v", err)
	}
}

// TestJournalIsDurable requires WAL with synchronous=NORMAL.
func TestJournalIsDurable(t *testing.T) {
	store := open(t, filepath.Join(t.TempDir(), "state.sqlite"), sqlite.Options{})
	mode, level, err := store.Durability(t.Context())
	if err != nil || mode != "wal" || level != 1 {
		t.Fatalf("journal_mode=%s synchronous=%d err=%v", mode, level, err)
	}
}

func TestConcurrentSwapsHaveOneWinner(t *testing.T) {
	ctx := t.Context()
	path := filepath.Join(t.TempDir(), "state.sqlite")
	stores := []*sqlite.Store{open(t, path, sqlite.Options{}), open(t, path, sqlite.Options{})}
	snap := domaintest.Snapshot()
	if ok, err := stores[0].CompareAndSwap(ctx, nil, &snap); !ok || err != nil {
		t.Fatal(err)
	}
	var wins sync.WaitGroup
	results := make([]bool, 16)
	for i := range results {
		wins.Add(1)
		go func() {
			defer wins.Done()
			next := snap
			next.Revision = 2
			next.AppEpoch = model.AppEpoch(2 + i)
			ok, err := stores[i%2].CompareAndSwap(context.WithoutCancel(ctx), &snap, &next)
			if err != nil {
				t.Error(err)
			}
			results[i] = ok
		}()
	}
	wins.Wait()
	if n := len(slices.DeleteFunc(results, func(ok bool) bool { return !ok })); n != 1 {
		t.Fatalf("%d winners", n)
	}
}

// TestSnapshotLoadLatency measures the snapshot load on the service's hot path and requires p95 < 1 ms.
func TestSnapshotLoadLatency(t *testing.T) {
	ctx := t.Context()
	store := open(t, filepath.Join(t.TempDir(), "state.sqlite"), sqlite.Options{})
	for i := range 64 {
		snap := domaintest.Snapshot()
		snap.Session.DeviceID = model.DeviceID(fmt.Sprintf("d%d", i))
		if ok, err := store.CompareAndSwap(ctx, nil, &snap); !ok || err != nil {
			t.Fatal(err)
		}
	}
	const samples = 5000
	durations := make([]time.Duration, 0, samples)
	for i := range samples {
		device := model.DeviceID(fmt.Sprintf("d%d", i%64))
		start := time.Now()
		if _, ok, err := store.Load(ctx, device); err != nil || !ok {
			t.Fatal(err)
		}
		durations = append(durations, time.Since(start))
	}
	slices.Sort(durations)
	p50, p95, p99 := durations[samples/2], durations[samples*95/100], durations[samples*99/100]
	t.Logf("snapshot load over %d samples: p50 %v p95 %v p99 %v max %v", samples, p50, p95, p99, durations[samples-1])
	if raceEnabled {
		t.Skip("latency threshold not checked under the race detector")
	}
	if p95 >= time.Millisecond {
		t.Fatalf("snapshot load p95 %v >= 1ms", p95)
	}
}

func BenchmarkSnapshotLoad(b *testing.B) {
	store, err := sqlite.Open(b.Context(), filepath.Join(b.TempDir(), "state.sqlite"), sqlite.Options{})
	if err != nil {
		b.Fatal(err)
	}
	defer func() { _ = store.Close() }()
	snap := domaintest.Snapshot()
	if ok, err := store.CompareAndSwap(b.Context(), nil, &snap); !ok || err != nil {
		b.Fatal(err)
	}
	for b.Loop() {
		if _, _, err := store.Load(b.Context(), snap.Session.DeviceID); err != nil {
			b.Fatal(err)
		}
	}
}

// TestJournalWriteLatency measures the tap's two commits with synchronous=NORMAL.
func TestJournalWriteLatency(t *testing.T) {
	ctx := t.Context()
	store := open(t, filepath.Join(t.TempDir(), "state.sqlite"), sqlite.Options{Capacity: 4096})
	snap := domaintest.Snapshot()
	if ok, err := store.CompareAndSwap(ctx, nil, &snap); !ok || err != nil {
		t.Fatal(err)
	}
	const mutations = 300
	writes := make([]time.Duration, 0, 2*mutations)
	taps := make([]time.Duration, 0, mutations)
	for i := range mutations {
		o := op()
		o.RequestID = model.RequestID(fmt.Sprintf("r%d", i))
		receipt := domaintest.Receipt()
		receipt.RequestID = o.RequestID
		var state request.State
		var total time.Duration
		for _, event := range []request.Event{request.Persist{},
			request.ReceiptArrived{Receipt: receipt, Settlement: settle.Settled}} {
			from := state
			if from == nil {
				from = request.AdmittedState{Op: o}
			}
			next, _, err := request.Transition(from, event)
			if err != nil {
				t.Fatal(err)
			}
			start := time.Now()
			if ok, err := store.CompareAndSwapOperation(ctx, state, next); !ok || err != nil {
				t.Fatalf("write %d: %v", i, err)
			}
			sample := time.Since(start)
			writes = append(writes, sample)
			total += sample
			state = next
		}
		taps = append(taps, total)
	}
	for _, sample := range []struct {
		kind      string
		durations []time.Duration
	}{{"write", writes}, {"tap", taps}} {
		slices.Sort(sample.durations)
		n := len(sample.durations)
		t.Logf("journal %s over %d: p50 %v p95 %v p99 %v max %v", sample.kind, n, sample.durations[n/2],
			sample.durations[n*95/100], sample.durations[n*99/100], sample.durations[n-1])
	}
}

// A path with URI metacharacters opens the file it names, not a URI parameter.
func TestOpenEscapesThePath(t *testing.T) {
	dir := filepath.Join(t.TempDir(), "a?mode=memory#b%20c")
	if err := os.Mkdir(dir, 0o700); err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(dir, "s.sqlite")
	store := open(t, path, sqlite.Options{})
	must(t, store.SetOwner(t.Context(), sqlite.OwnerDevice, "bob", "bob"))
	must(t, store.Close())
	if _, err := os.Stat(path); err != nil {
		t.Fatalf("the store is not the file named: %v", err)
	}
	again := open(t, path, sqlite.Options{})
	if owner, found, err := again.Owner(t.Context(), sqlite.OwnerDevice, "bob"); err != nil || !found || owner != "bob" {
		t.Fatalf("reopened: %q %v %v", owner, found, err)
	}
}

// Two processes that open a new database at the same moment both get it, migrated once: a migration re-reads the schema version
// inside its own transaction (the second opener found "table meta already exists" when it read the version first).
func TestConcurrentFirstOpensMigrateOnce(t *testing.T) {
	path := filepath.Join(t.TempDir(), "s.sqlite")
	var wg sync.WaitGroup
	errs := make([]error, 8)
	stores := make([]*sqlite.Store, 8)
	for i := range errs {
		wg.Add(1)
		go func() {
			defer wg.Done()
			stores[i], errs[i] = sqlite.Open(t.Context(), path, sqlite.Options{})
		}()
	}
	wg.Wait()
	for i := range errs {
		if errs[i] != nil {
			t.Fatalf("open %d: %v", i, errs[i])
		}
		t.Cleanup(func() { _ = stores[i].Close() })
	}
	db, err := sql.Open("sqlite", "file:"+path)
	must(t, err)
	defer func() { _ = db.Close() }()
	var version int
	must(t, db.QueryRowContext(t.Context(), `PRAGMA user_version`).Scan(&version))
	if version != sqlite.SchemaVersion() {
		t.Fatalf("user_version %d, want %d", version, sqlite.SchemaVersion())
	}
}
