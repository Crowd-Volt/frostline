package pyruntime

import (
	"errors"
	"testing"

	"frostline/ports"
)

// Every state question is one request of the `state` runtime: the command line names the device and the verb served, the request
// names the question and nothing of it is a word of the command line.
func TestAStateQuestionIsOneTypedRequest(t *testing.T) {
	cli := &recorder{answers: []string{`{"app_pid":77}`, `{"app_pid":null}`, `{"done":false,"seen":{"run":"r1","state":"ready","cause":null,"up_s":12.0}}`,
		`{"stop":{"message":"no record","why":"no-session-record"},"run":"r1"}`,
		`{"background":{"job":null,"running":false,"queued":false},"shared_cache":{"background":"done"},"ready":true,"devices_up":2,"standbys":1}`,
		`{"ok":true,"cmd":"_runtime","ms":3,"seconds":2.5,"processes":[]}`, `{"cleared":"2 old records (0.5 GB)","why":"Can go: 3.1 GB","next":"frostline gc"}`}}
	r := Runtime{CLI: cli}
	as := ports.RunAs{Device: "a1", RunOwnerOnly: true}
	if pid, err := r.AppPID(t.Context(), as); err != nil || pid != 77 {
		t.Fatalf("pid %d %v", pid, err)
	}
	if pid, err := r.AppPID(t.Context(), as); err != nil || pid != 0 {
		t.Fatalf("no app: %d %v", pid, err)
	}
	end, err := r.RunDone(t.Context(), as, "r1")
	if err != nil || end.Done || end.Stop != nil || string(end.Seen["state"]) != `"ready"` || string(end.Seen["up_s"]) != "12.0" {
		t.Fatalf("%+v %v", end, err)
	}
	end, err = r.RunDone(t.Context(), as, "r1")
	if err != nil || end.Stop == nil || end.Stop.Why != "no-session-record" || end.Run != "r1" {
		t.Fatalf("%+v %v", end, err)
	}
	bg, err := r.Background(t.Context(), as)
	if err != nil || bg.Ready == nil || !*bg.Ready || bg.DevicesUp != 2 || bg.Standbys != 1 || string(bg.Cache) != `{"background":"done"}` {
		t.Fatalf("%+v %v", bg, err)
	}
	if doc, err := r.Stats(t.Context(), as, 2.5); err != nil || string(doc["seconds"]) != "2.5" || string(doc["ok"]) != "true" || doc["cmd"] != nil || doc["ms"] != nil { // ok is the answer's own
		t.Fatalf("%v %v", doc, err)
	}
	if out, err := r.WayOut(t.Context(), as, 8_600_000_000, 12_000_000_000); err != nil || out != (ports.WayOut{Cleared: "2 old records (0.5 GB)", Why: "Can go: 3.1 GB", Next: "frostline gc"}) {
		t.Fatalf("%+v %v", out, err)
	}
	want := []string{"state.app-pid", "state.app-pid", "state.run-done", "state.run-done", "state.background", "state.stats", "state.way-out"}
	for i, m := range want {
		method, spec := request(t, cli.stdin[i])
		if method != m || cli.argv[i][len(cli.argv[i])-1] != "state" || cli.argv[i][0] != "--run-owner-only" {
			t.Errorf("%d: %s %v %v", i, method, spec, cli.argv[i])
		}
	}
	if _, spec := request(t, cli.stdin[2]); string(spec["run"]) != `"r1"` {
		t.Errorf("the run: %v", spec)
	}
	if _, spec := request(t, cli.stdin[5]); string(spec["seconds"]) != "2.5" {
		t.Errorf("the window: %v", spec)
	}
	if _, spec := request(t, cli.stdin[6]); string(spec["free_gb"]) != "8.6" || string(spec["want_gb"]) != "12" {
		t.Errorf("the disk: %v", spec)
	}
}

// A refusal of the runtime is the CLI's own refusal, as a *ports.StopFailure.
func TestAStateRefusalIsTheRuntimesOwn(t *testing.T) {
	cli := &recorder{answers: []string{`{"ok":false,"error":"no-session","message":"no app is running","next":"frostline up NAME"}`}, err: errors.New("exit status 3")}
	_, err := Runtime{CLI: cli}.Status(t.Context(), ports.RunAs{})
	var stop *ports.StopFailure
	if !errors.As(err, &stop) || stop.Class != "no-session" || stop.Message != "no app is running" {
		t.Fatalf("%v", err)
	}
}
