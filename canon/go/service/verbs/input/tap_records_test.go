package inputverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"path/filepath"
	"strings"
	"testing"

	"frostline/api/wire"
	"frostline/cli/argparse"
	"frostline/domain/domaintest"
	"frostline/domain/locator"
	"frostline/domain/model"
	"frostline/parity"
	"frostline/ports"
	"frostline/ports/fake"
	"frostline/schema"
	"frostline/service"
	"frostline/service/journal"
	"frostline/service/tap"
)

// fakeTapRecords is the run a tap keeps its records in, in memory.
type fakeTapRecords struct {
	exit      *tap.AppExit
	keepErr   error
	action    []byte
	keepCalls int
}

func (f *fakeTapRecords) AppExit(context.Context) *tap.AppExit { return f.exit }
func (f *fakeTapRecords) LastAction(context.Context) []byte    { return f.action }
func (f *fakeTapRecords) KeepAction(_ context.Context, record []byte) error {
	f.keepCalls++
	f.action = record
	return f.keepErr
}

type recordedRun struct {
	records *fakeTapRecords
	device  *fake.Device
	stdout  string
	call    *service.Request
	reply   service.Reply
}

// recordedTap runs `tap 200 500 tail...` against a fake device whose screen before the input is before, with the given records.
func recordedTap(t *testing.T, records *fakeTapRecords, before *tap.Screen, tail ...string) *recordedRun {
	t.Helper()
	catalog, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	var recorded parity.Case
	decodeTapFixture(t, filepath.Join("..", "..", "..", "parity", "corpus", "tap", "default", "case.json"), &recorded)
	parsed, err := argparse.Parse(&catalog, append([]string{"tap", "200", "500"}, tail...), argparse.Options{})
	if err != nil {
		t.Fatal(err)
	}
	encoded, err := json.Marshal(parsed.Args)
	if err != nil {
		t.Fatal(err)
	}
	args, err := service.SchemaDecoder(&catalog, "tap")(encoded)
	if err != nil {
		t.Fatal(err)
	}
	snap := domaintest.Snapshot()
	store := fake.NewStore(0)
	if swapped, swapErr := store.CompareAndSwap(t.Context(), nil, &snap); !swapped || swapErr != nil {
		t.Fatalf("seed device: %v, %v", swapped, swapErr)
	}
	clock := fake.NewClock(100)
	receipt := domaintest.Receipt()
	receipt.InjectorPlan = traceTapPlan(t, recorded.Trace)
	receipt.At = 1_500_000
	run := &recordedRun{records: records}
	run.device = fake.NewDevice(clock, nil, []fake.ReceiptStep{{Receipt: receipt}})
	device := &settleScript{Device: run.device, clock: clock, show: stillAfter(3), log: new([]string)}
	screen := func(context.Context, model.Point) (tap.Screen, error) {
		if before == nil {
			return tap.Screen{}, errors.New("the app is busy")
		}
		return *before, nil
	}
	handler := TapHandler(tap.New(journal.New(store, clock), clock), func(context.Context, *service.Request) (tap.Call, error) {
		return tap.Call{Owner: snap.Owner, Device: device, Snapshot: snap, Budget: model.Budget{Deadline: 1e12}, Mode: model.ModeControl,
			Geometry: model.Geometry{Width: 402, Height: 874, Orientation: model.Portrait}, Records: records, Screen: screen, Render: ports.NoRender,
			Recheck: func(context.Context) error { return nil }, Run: "run 1"}, nil
	})
	var stdout, stderr bytes.Buffer
	run.call = &service.Request{Args: args, Stdout: &stdout, Stderr: &stderr, Reply: wire.ReplyText, Output: wire.OutputJSON,
		RequestID: receipt.RequestID, Device: wire.DeviceID(recorded.Argv[1]), Track: func(func(context.Context) *service.Tail) {}}
	run.reply, _ = handler(t.Context(), run.call)
	run.stdout = stdout.String()
	return run
}

func namedScreen(names ...string) *tap.Screen {
	screen := &tap.Screen{}
	for _, name := range names {
		screen.Named = append(screen.Named, locator.Named{Name: name, Class: "UILabel"})
	}
	return screen
}

func TestATapKeepsTheLastActionRecordWaitingOrNot(t *testing.T) {
	for name, tail := range map[string][]string{"first-effect": nil, "settle": {"--settle"}} {
		t.Run(name, func(t *testing.T) {
			records := &fakeTapRecords{}
			run := recordedTap(t, records, namedScreen("Log In", "Sign Up", "Sign Up"), tail...)
			if run.reply.Code != 0 || records.keepCalls != 1 {
				t.Fatalf("reply %+v, %d records kept\n%s", run.reply, records.keepCalls, run.stdout)
			}
			var kept struct {
				Before map[string]int `json:"before"`
				Salt   string         `json:"salt"`
				Kind   string         `json:"kind"`
				Target [2]float64     `json:"target"`
			}
			if err := json.Unmarshal(records.action, &kept); err != nil {
				t.Fatalf("%v: %s", err, records.action)
			}
			total := 0
			for _, n := range kept.Before {
				total += n
			}
			if len(kept.Before) != 2 || total != 3 { // a tap that answers at its first effect reads the tree before it too
				t.Fatalf("before: %v", kept.Before)
			}
			if len(kept.Salt) != 32 || kept.Target != [2]float64{200, 500} || kept.Kind != "tap" {
				t.Fatalf("record: %s", records.action)
			}
		})
	}
}

func TestATapCarriesTheTypedEchoForward(t *testing.T) {
	records := &fakeTapRecords{action: []byte(`{"before": {}, "salt": "0123456789abcdef0123456789abcdef", "echo": [5, "deadbeef"], "kind": "type"}`)}
	run := recordedTap(t, records, namedScreen("Email"))
	if run.reply.Code != 0 {
		t.Fatalf("tap: %+v", run.reply)
	}
	var kept struct {
		Salt string `json:"salt"`
		Echo []any  `json:"echo"`
	}
	if err := json.Unmarshal(records.action, &kept); err != nil || kept.Salt != "0123456789abcdef0123456789abcdef" || len(kept.Echo) != 2 {
		t.Fatalf("%v: %s", err, records.action)
	}
}

func TestATapThatFailsKeepsNoRecord(t *testing.T) {
	records := &fakeTapRecords{keepErr: errors.New("disk full")}
	run := recordedTap(t, records, namedScreen("Email"))
	// A record that cannot be kept is no reason to fail a tap that was sent.
	if run.reply.Code != 0 || records.keepCalls != 1 {
		t.Fatalf("tap: %+v, %d kept", run.reply, records.keepCalls)
	}
}

func TestATapOnADeviceWhoseAppExitedAnswersGoneBeforeSending(t *testing.T) {
	for name, tail := range map[string][]string{"first-effect": nil, "settle": {"--settle"}} {
		t.Run(name, func(t *testing.T) {
			records := &fakeTapRecords{exit: &tap.AppExit{PID: 4242,
				Record: json.RawMessage(`{"pid":4242,"observed_at":"2026-11-28T10:00:00Z","exit_status":3,"verified":true}`)}}
			run := recordedTap(t, records, namedScreen("Email"), tail...)
			if run.reply.Code != 6 || run.reply.Err == nil || run.reply.Err.Effect != wire.EffectNone || run.reply.Started {
				t.Fatalf("reply %+v", run.reply)
			}
			if len(run.device.Injections()) != 0 || records.keepCalls != 0 {
				t.Fatalf("a tap went out (%d) or a record was kept (%d)", len(run.device.Injections()), records.keepCalls)
			}
			want := `{"why":"app-exited","pid":4242,"app_exit":{"pid":4242,"observed_at":"2026-11-28T10:00:00Z","exit_status":3,"verified":true},` +
				`"next":"frostline --device '{device}' autopsy","hint":"autopsy says why it exited, logs shows its last lines; then relaunch starts it again",` +
				`"or":["frostline --device '{device}' logs --native --tail 40","frostline --device '{device}' relaunch"],` +
				`"ok":false,"cmd":"tap","error":"gone","message":"the app (pid 4242) exited while the session stayed up (exit status 3)","ms":`
			if !strings.HasPrefix(run.stdout, want) {
				t.Fatalf("reply:\n%s\nwant prefix\n%s", run.stdout, want)
			}
			// The call log keeps the printed reply, not a rebuilt one.
			if !strings.HasPrefix(string(run.reply.Row), `{"why":"app-exited"`) || string(run.reply.Row)+"\n" != run.stdout {
				t.Fatalf("call log reply: %q", run.reply.Row)
			}
		})
	}
}

// The table is that of look, wait and status (observeverbs.TestEveryReadSaysWhoEndedTheApp).
func TestATapSaysWhoEndedTheApp(t *testing.T) {
	var ends []struct {
		Name     string          `json:"name"`
		KilledBy string          `json:"killed_by"`
		Says     string          `json:"says"`
		Next     string          `json:"next"`
		Record   json.RawMessage `json:"record"`
	}
	decodeJSONFile(t, filepath.Join("..", "..", "..", "domain", "observe", "testdata", "app-ends.json"), &ends)
	for _, end := range ends {
		run := recordedTap(t, &fakeTapRecords{exit: &tap.AppExit{PID: 70, Record: end.Record}}, namedScreen("Email"))
		var got struct {
			Message  string `json:"message"`
			KilledBy string `json:"killed_by"`
			Next     string `json:"next"`
		}
		if err := json.Unmarshal([]byte(run.stdout), &got); err != nil || run.reply.Code != 6 || got.KilledBy != end.KilledBy || !strings.Contains(got.Message, end.Says) ||
			end.KilledBy == "" && strings.Contains(got.Message, "Frostline") || !strings.HasSuffix(got.Next, strings.TrimPrefix(end.Next, "frostline")) {
			t.Errorf("an app ended %s: %v %s", end.Name, err, run.stdout)
		}
	}
}

func TestTheRenderWatchdogIsNamedInTheGoneAnswer(t *testing.T) {
	records := &fakeTapRecords{exit: &tap.AppExit{PID: 9, Record: json.RawMessage(
		`{"pid":9,"killed_by":"render-watchdog","watchdog":{"budget_s":40,"stall_pct":70,"pid":9},"verified":true}`)}}
	run := recordedTap(t, records, namedScreen("Email"))
	if run.reply.Code != 6 || !strings.Contains(run.stdout, `"killed_by":"render-watchdog","pid":9,`) ||
		!strings.Contains(run.stdout, "the app (pid 9) exited while the session stayed up: Frostline's render watchdog killed the device's DisplayHost, "+
			"not your app: no frame finished within its 40 s budget (host stall 70% when it was armed). The host was too busy (or a render hung)") ||
		!strings.Contains(run.stdout, `"next":"frostline device list","hint":"run fewer devices`) {
		t.Fatalf("reply %+v\n%s", run.reply, run.stdout)
	}
}

// density-5 (REPRO cv-openlink-exit): the gone answer names the abort's reason the supervisor recorded, in Python's words
// (frostline_runs.app_gone), its control characters shown as '?'; beside a watchdog line it is kept as the app's own log's claim.
func TestAGoneAnswerNamesTheAbort(t *testing.T) {
	words := "libc++abi: terminating due to uncaught exception of type facebook::jsi::JSError: Value is undefined, expected an Object"
	records := &fakeTapRecords{exit: &tap.AppExit{PID: 5, Record: json.RawMessage(
		`{"pid":5,"exit_signal":"SIGABRT","abort_reason":"` + words + `\u001b[2J","verified":true}`)}}
	run := recordedTap(t, records, namedScreen("Email"))
	if want := `"message":"the app (pid 5) exited while the session stayed up (SIGABRT): its log says it aborted: \"` + words + `?[2J\""`; run.reply.Code != 6 ||
		!strings.Contains(run.stdout, want) {
		t.Fatalf("reply %+v\n%s\nwant %s", run.reply, run.stdout, want)
	}
	records = &fakeTapRecords{exit: &tap.AppExit{PID: 9, Record: json.RawMessage(
		`{"pid":9,"killed_by":"render-watchdog","watchdog":{"budget_s":40},"abort_reason":"Fatal error: x","verified":true}`)}}
	run = recordedTap(t, records, namedScreen("Email"))
	if !strings.Contains(run.stdout, `The host was too busy (or a render hung); its log also says it aborted: \"Fatal error: x\""`) {
		t.Fatalf("watchdog and abort: %s", run.stdout)
	}
}

func TestAnExitWithoutTheSupervisorsRecordIsStillAnswered(t *testing.T) {
	records := &fakeTapRecords{exit: &tap.AppExit{PID: 77}}
	run := recordedTap(t, records, nil)
	var reply struct {
		Message string `json:"message"`
		AppExit struct {
			ObservedAt string `json:"observed_at"`
			PID        int64  `json:"pid"`
		} `json:"app_exit"`
	}
	if err := json.Unmarshal([]byte(run.stdout), &reply); err != nil || run.reply.Code != 6 || reply.AppExit.PID != 77 ||
		len(reply.AppExit.ObservedAt) != len("2026-11-28T10:00:00Z") || reply.Message != "the app (pid 77) exited while the session stayed up" {
		t.Fatalf("%v: %+v\n%s", err, run.reply, run.stdout)
	}
}

// SEC-2608 F4, delta D3: tap's gone answer is frostline_runs.app_gone's, word for word, the reason quoted with its quotes escaped:
// the exited rows of the table Python's test_error_texts reads too.
func TestATapGoneAnswerSaysWhatPythonSays(t *testing.T) {
	var table struct {
		Messages []struct {
			Site, How, Reason, Want string
			PID                     int64
		} `json:"messages"`
	}
	decodeJSONFile(t, filepath.Join("..", "..", "..", "domain", "observe", "testdata", "aborted-texts.json"), &table)
	n := 0
	for _, m := range table.Messages {
		if m.Site != "exited" {
			continue
		}
		n++
		record, err := json.Marshal(map[string]any{"pid": m.PID, "exit_signal": m.How, "abort_reason": m.Reason, "verified": true})
		if err != nil {
			t.Fatal(err)
		}
		run := recordedTap(t, &fakeTapRecords{exit: &tap.AppExit{PID: m.PID, Record: record}}, namedScreen("Email"))
		want, _ := json.Marshal(m.Want)
		if !strings.Contains(run.stdout, `"message":`+string(want)) {
			t.Errorf("%+v:\n%s", m, run.stdout)
		}
	}
	if n == 0 {
		t.Fatal("no exited rows in aborted-texts.json")
	}
}
