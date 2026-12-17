package calllog_test

import (
	"encoding/json"
	"strings"
	"testing"
	"time"

	"frostline/domain/model"
	"frostline/service/calllog"
)

func next(t *testing.T, rows <-chan []byte) string {
	t.Helper()
	select {
	case row := <-rows:
		return string(row)
	case <-time.After(5 * time.Second):
		t.Fatal("no row")
		return ""
	}
}

// A watcher of a device gets each row the log keeps for it, as the record keeps it but with no picture; other devices' rows and
// the words the record leaves out never reach it.
func TestAWatcherGetsItsDevicesRowsAsTheRecordKeepsThem(t *testing.T) {
	t.Parallel()
	log := calllog.New(&keptRuns{})
	rows, stop := log.Watch("d1")
	defer stop()
	began := time.Unix(1_790_000_000, 0)
	for _, row := range []calllog.Row{
		{Device: "d2", Argv: []string{"tap", "Other"}, Result: []byte(`{"ok":true,"ms":1}`), Began: began},
		{Device: "d1", Argv: []string{"look"}, Result: []byte(`{"ok":true,"image_b64":"QUJD","screen":"Home","ms":3}`), Began: began},
		{Device: "d1", Argv: []string{"type", "--secret", "--into=Password", "hunter2"}, Result: []byte(`{"ok":true,"ms":1}`), Began: began},
		{Device: "d1", Argv: []string{"device", "clipboard"}, Result: []byte(`{"ok":true,"text":"otp 123456","ms":1}`), Began: began},
	} {
		if err := log.Record(t.Context(), &row); err != nil {
			t.Fatal(err)
		}
	}
	for _, want := range []string{
		`{"t":1790000000.0,"argv":["look"],"result":{"ok":true,"screen":"Home","ms":3}}`,
		`{"t":1790000000.0,"argv":["type","--secret","--into=Password"],"result":{"ok":true,"ms":1}}`,
		`{"t":1790000000.0,"argv":["device","clipboard"],"result":{"ok":true,"ms":1}}`,
	} {
		if got := next(t, rows); got != want {
			t.Fatalf("row %s, want %s", got, want)
		}
	}
	select {
	case extra := <-rows:
		t.Fatalf("another device's row reached the watcher: %s", extra)
	default:
	}
}

// A row too long to send whole says the call's verb, outcome and time, marked cut.
func TestALongRowIsSentCut(t *testing.T) {
	t.Parallel()
	log := calllog.New(&keptRuns{})
	rows, stop := log.Watch("d1")
	defer stop()
	tree := `"` + strings.Repeat("x", 300<<10) + `"`
	row := calllog.Row{Device: "d1", Argv: []string{"look"}, Result: []byte(`{"ok":false,"error":"timeout","tree":` + tree + `,"ms":9}`),
		Began: time.Unix(1_790_000_000, 0)}
	if err := log.Record(t.Context(), &row); err != nil {
		t.Fatal(err)
	}
	var got struct {
		Result struct {
			OK    *bool   `json:"ok"`
			Error string  `json:"error"`
			MS    float64 `json:"ms"`
		} `json:"result"`
		Argv []string `json:"argv"`
		Cut  bool     `json:"cut"`
	}
	line := next(t, rows)
	if err := json.Unmarshal([]byte(line), &got); err != nil || !got.Cut || got.Argv[0] != "look" || got.Result.OK == nil ||
		*got.Result.OK || got.Result.Error != "timeout" || got.Result.MS != 9 || len(line) > 1024 {
		t.Fatalf("cut row %.300s (%v)", line, err)
	}
}

// A watcher that does not read misses rows; the call that wrote them never waits for it, and a stopped watcher gets none.
func TestASlowWatcherIsNeverWaitedFor(t *testing.T) {
	t.Parallel()
	log := calllog.New(&keptRuns{})
	rows, stop := log.Watch(model.DeviceID(""))
	done := make(chan struct{})
	go func() {
		defer close(done)
		for range 1000 {
			_ = log.Record(t.Context(), &calllog.Row{Argv: []string{"tap", "A"}, Result: []byte(`{"ok":true}`)})
		}
	}()
	select {
	case <-done:
	case <-time.After(10 * time.Second):
		t.Fatal("a watcher that does not read held the log up")
	}
	if n := len(rows); n == 0 || n > 64 {
		t.Fatalf("%d rows queued", n)
	}
	stop()
	stop()
	for len(rows) > 0 {
		<-rows
	}
	_ = log.Record(t.Context(), &calllog.Row{Argv: []string{"tap", "B"}, Result: []byte(`{"ok":true}`)})
	if len(rows) != 0 {
		t.Fatal("a stopped watcher got a row")
	}
}

// A row its run did not take (the call let its device go before the run was pinned, or the pin refused it) never reaches the
// device's watchers, who may be watching the device's next run.
func TestALateRowIsNotFed(t *testing.T) {
	t.Parallel()
	log := calllog.New(&keptRuns{norun: true})
	rows, stop := log.Watch(model.DeviceID("b"))
	defer stop()
	_ = log.Record(t.Context(), &calllog.Row{Device: "b", Pin: func() bool { return false }, Argv: []string{"tap", "A"}, Result: []byte(`{"ok":true}`)})
	refused := calllog.New(&keptRuns{})
	again, stopAgain := refused.Watch(model.DeviceID("b"))
	defer stopAgain()
	_ = refused.Record(t.Context(), &calllog.Row{Device: "b", Pin: func() bool { return false }, Argv: []string{"tap", "A"}, Result: []byte(`{"ok":true}`)})
	if len(rows) != 0 || len(again) != 0 {
		t.Fatalf("a late row was fed: %d, %d", len(rows), len(again))
	}
}

// A device whose session keeps no run (a session that never made one) keeps no row, and its watchers still get its calls.
func TestARowOfADeviceWithNoRunIsFed(t *testing.T) {
	t.Parallel()
	log := calllog.New(&keptRuns{norun: true})
	rows, stop := log.Watch(model.DeviceID("b"))
	defer stop()
	_ = log.Record(t.Context(), &calllog.Row{Device: "b", Argv: []string{"tap", "A"}, Result: []byte(`{"ok":true}`)})
	_ = log.Record(t.Context(), &calllog.Row{Device: "b", Pin: func() bool { return true }, Argv: []string{"tap", "B"}, Result: []byte(`{"ok":true}`)})
	if len(rows) != 2 {
		t.Fatalf("a run-less device's rows were not fed: %d", len(rows))
	}
}
