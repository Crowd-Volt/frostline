package observeverbs

import (
	"slices"
	"strings"
	"testing"

	"frostline/ports"
)

const (
	registers = `{"status":"ok","registered":["org.x.clean","org.x.refresh"],"modes":["fetch","processing"],"runs":{"org.x.clean":{"kind":"processing","done":true,"success":false,"ms":4}}}`
	works     = `{"status":"ok","run":{"kind":"refresh","done":false,"ms":90}}`
	finished  = `{"status":"ok","run":{"kind":"refresh","done":true,"success":true,"ms":512.4}}`
	stopped   = `{"status":"ok","run":{"kind":"refresh","done":true,"success":false,"expired":true,"ms":2104}}`
)

func hasTasks(list string, states ...string) *fakeDevice {
	return &fakeDevice{answers: map[string]string{"task-list": list, "task-run": `{"status":"ok"}`, "task-expire": `{"status":"ok"}`}, inTurn: map[string][]string{"task-state": states}}
}

func TestABackgroundTaskRunsUntilTheAppIsDoneWithIt(t *testing.T) {
	t.Parallel()
	device := hasTasks(registers, works, works, finished)
	got := newRig(device).serve(t, "device background-task", `{"task":"org.x.refresh","kind":"refresh"}`)
	if !got.flag("ok") || !strings.Contains(got.stdout, `"task":"org.x.refresh","kind":"refresh","success":true,"expired":false,"took_ms":512`) {
		t.Error(got.stdout)
	}
	want := []string{"task-list ", `task-run {"id":"org.x.refresh","kind":"refresh"}`, `task-state {"id":"org.x.refresh"}`, `task-state {"id":"org.x.refresh"}`, `task-state {"id":"org.x.refresh"}`}
	if !slices.Equal(device.asked, want) || device.kept != 0 {
		t.Errorf("asked %q, %d answers stay in the device's folder", device.asked, device.kept)
	}
}

func TestABackgroundTaskIsToldOnceThatItsTimeIsOver(t *testing.T) {
	t.Parallel()
	device := hasTasks(registers, append(slices.Repeat([]string{works}, 30), stopped)...)
	got := newRig(device).serve(t, "device background-task", `{"task":"org.x.refresh","kind":"refresh","expire_after":2}`)
	expired := slices.Index(device.asked, `task-expire {"id":"org.x.refresh"}`)
	if !got.flag("ok") || !got.flag("expired") || got.flag("success") || expired < 20 || slices.Contains(device.asked[expired+1:], device.asked[expired]) {
		t.Errorf("told at %d of %d questions: %s", expired, len(device.asked), got.stdout)
	}
}

func TestTheKindOfABackgroundTaskComesFromTheAppWhenItHasOneMode(t *testing.T) {
	t.Parallel()
	for mode, kind := range map[string]string{"fetch": "refresh", "processing": "processing"} {
		device := hasTasks(`{"status":"ok","registered":["org.x.one"],"modes":["audio","`+mode+`"]}`, finished)
		got := newRig(device).serve(t, "device background-task", `{"task":"org.x.one"}`)
		if !got.flag("ok") || device.asked[1] != `task-run {"id":"org.x.one","kind":"`+kind+`"}` {
			t.Errorf("%s: asked %q: %s", mode, device.asked, got.stdout)
		}
	}
	device := hasTasks(registers)
	got := newRig(device).serve(t, "device background-task", `{"task":"org.x.clean"}`)
	if got.str("error") != "usage" || !strings.Contains(got.stdout, "device background-task org.x.clean --kind refresh") || len(device.asked) != 1 {
		t.Errorf("asked %q: %s", device.asked, got.stdout)
	}
}

func TestBackgroundTaskRefusals(t *testing.T) {
	t.Parallel()
	for _, args := range []string{`{"kind":"refresh"}`, `{"task":"a","timeout":0}`, `{"task":"a","timeout":900}`, `{"task":"a","expire_after":30}`, `{"task":"a","expire_after":-1}`, `{"task":"` + strings.Repeat("a", 300) + `"}`} {
		device := hasTasks(registers)
		if got := newRig(device).serve(t, "device background-task", args); got.str("error") != "usage" || len(device.asked) != 0 {
			t.Errorf("%s: %s asked %q", args, got.stdout, device.asked)
		}
	}
	got := newRig(hasTasks(registers)).serve(t, "device background-task", `{"task":"org.x.none"}`)
	if got.str("error") != "not-found" || !strings.Contains(got.stdout, `it has \"org.x.clean\", \"org.x.refresh\"`) {
		t.Error(got.stdout)
	}
	for status, want := range map[string]string{"running": "busy", "unsupported": "unsupported", "not-registered": "not-found"} {
		device := hasTasks(registers)
		device.answers["task-run"] = `{"status":"` + status + `"}`
		if got = newRig(device).serve(t, "device background-task", `{"task":"org.x.clean","kind":"processing"}`); got.str("error") != want {
			t.Errorf("%s: %s", status, got.stdout)
		}
	}
	stuck := hasTasks(registers, works)
	if got = newRig(stuck).serve(t, "device background-task", `{"task":"org.x.clean","kind":"processing","timeout":3}`); got.str("error") != "timeout" || !strings.Contains(got.stdout, "setTaskCompleted within 3 s") {
		t.Error(got.stdout)
	}
	deaf := hasTasks(registers, works)
	deaf.answers["task-expire"] = `{"status":"no-expiration-handler"}`
	if got = newRig(deaf).serve(t, "device background-task", `{"task":"org.x.clean","kind":"processing","expire_after":1}`); got.str("error") != "no-expiration-handler" {
		t.Error(got.stdout)
	}
	// the app or its answer goes away while the task runs
	for lost, want := range map[string]string{`cut off`: "device-failed", `{"status":"not-running"}`: "not-found"} {
		if got = newRig(hasTasks(registers, works, lost)).serve(t, "device background-task", `{"task":"org.x.clean","kind":"processing"}`); got.str("error") != want {
			t.Errorf("%s: %s", lost, got.stdout)
		}
	}
	tested, gone := hasTasks(registers), hasTasks(registers)
	tested.session, gone.exited = ports.URLSession{UnderTest: true}, true
	for name, device := range map[string]*fakeDevice{"a UI test's device": tested, "an app that ended": gone} {
		if got = newRig(device).serve(t, "device background-task", `{}`); got.flag("ok") || len(device.asked) != 0 {
			t.Errorf("%s: %s asked %q", name, got.stdout, device.asked)
		}
	}
}

// The app wrote the answer: a name keeps to its line and its length, and a long list ends.
func TestTheListOfBackgroundTasksIsBounded(t *testing.T) {
	t.Parallel()
	names := make([]string, 300)
	for i := range names {
		names[i] = `"n\u001b[2J` + strings.Repeat("x", 900) + `"`
	}
	got := newRig(hasTasks(`{"status":"ok","registered":[`+strings.Join(names, ",")+`]}`)).serve(t, "device background-task", `{}`)
	if !got.flag("ok") || strings.Contains(got.stdout, `\u001b`) || len(got.stdout) > 30_000 || !strings.Contains(got.stdout, `"left_out":236`) {
		t.Errorf("%d bytes: %.300s", len(got.stdout), got.stdout)
	}
	words := newRig(hasTasks(registers)).serveHuman(t, "device background-task", `{}`)
	if !strings.Contains(words, "org.x.clean   (ran, without success)\n  org.x.refresh") {
		t.Error(words)
	}
	words = newRig(hasTasks(registers, finished)).serveHuman(t, "device background-task", `{"task":"org.x.refresh","kind":"refresh"}`)
	if !strings.Contains(words, "org.x.refresh (refresh) was done in 512 ms, with success") {
		t.Error(words)
	}
}
