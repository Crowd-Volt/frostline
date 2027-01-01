package hostfacts

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"slices"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"testing"
	"time"

	"frostline/domain/lifecycle"
	"frostline/ports"
	"frostline/ports/fake"
)

const (
	tdUnit = "ios-linux-app-h85-I-20261207T000000Z-abcdef"
	tdGen  = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
	tdRun  = "20261207T000001Z-ab12"
	tdNS   = "dn-12345678"
)

// tdBox is one teardown fixture: a state folder, a cgroup tree and a mount census, rebuilt the same for each side.
type tdBox struct {
	groups    map[string]string // unit -> cgroup path under the root
	record    map[string]any
	stopped   map[string]any
	now       time.Time
	state     string
	cgroup    string
	mountinfo string
	stableSrc string // the stable view's mount root when it is not the receipt's
	pid       int    // a real process listed in the unit's cgroup
	stableMnt bool
	prefixMnt bool
	empties   bool
}

func (b *tdBox) prefix() string { return filepath.Join(b.state, tdNS, "p") }
func (b *tdBox) appRun() string { return filepath.Join(b.state, "launch", "r", tdRun) }
func (b *tdBox) stableTarget() string {
	return filepath.Join(b.state, "sr-"+tdGen[:8], "p", "runtime-resources")
}

func mustWrite(t *testing.T, path, text string) {
	t.Helper()
	if err := os.MkdirAll(filepath.Dir(path), 0o750); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(text), 0o600); err != nil {
		t.Fatal(err)
	}
}

// build lays the fixture out (again): what each side changes (the secrets, the cgroup lists) is put back.
func (b *tdBox) build(t *testing.T) {
	t.Helper()
	for _, dir := range []string{b.state, b.cgroup} {
		if err := os.RemoveAll(dir); err != nil {
			t.Fatal(err)
		}
	}
	for full, rel := range b.groups {
		dir := b.cgroup + rel
		mustWrite(t, filepath.Join(dir, "cgroup.procs"), strconv.Itoa(b.pid)+"\n")
		mustWrite(t, filepath.Join(dir, "cgroup.events"), "populated 0\nfrozen 0\n")
		mustWrite(t, filepath.Join(dir, "cgroup.kill"), "")
		if strings.HasSuffix(full, ".service") {
			mustWrite(t, filepath.Join(dir, "child", "cgroup.procs"), "")
		}
	}
	if err := os.MkdirAll(b.prefix(), 0o750); err != nil {
		t.Fatal(err)
	}
	run := filepath.Join(b.state, "runs", "s1")
	controller := filepath.Join(b.state, "controller-runs", "app-h85-I-"+strings.TrimPrefix(tdUnit, "ios-linux-app-h85-I-"))
	mustWrite(t, filepath.Join(run, "run", "launch.stdout"), `{"controller": "`+controller+`"}`+"\n")
	mustWrite(t, filepath.Join(controller, "app.stdout"), b.appRun()+"\n")
	if err := os.Chmod(filepath.Dir(controller), 0o700); err != nil { //nolint:gosec // a folder: launch.py makes controller-runs 0700
		t.Fatal(err)
	}
	stable := fmt.Sprintf(`{"state":"mounted","generation":%q,"path":%q,"named_by":"generation","mount":{"target":%q,"root":%q,"mount_id":830}}`,
		tdGen, b.stableTarget(), b.stableTarget(), filepath.Join(b.state, "protected", "views", tdGen, "runtime-resources"))
	mustWrite(t, filepath.Join(b.appRun(), "result.json"), fmt.Sprintf(`{"stable_simulator_root":%s,"resource_view":{"view_root":%q,`+
		`"view_generation":{"key":%q,"home":%q}},"view_cache":{"key":%q,"state":"reused"}}`, stable,
		filepath.Join(b.prefix(), "runtime-resources"), tdGen, filepath.Join(b.state, "protected", "views", tdGen), tdGen))
	secrets := filepath.Join(b.state, "secrets")
	mustWrite(t, filepath.Join(secrets, "mine.json"), "{}")
	mustWrite(t, filepath.Join(secrets, "old.json"), "{}")
	mustWrite(t, filepath.Join(secrets, "young.json"), "{}")
	old := b.now.Add(-11 * time.Minute)
	if err := os.Chtimes(filepath.Join(secrets, "old.json"), old, old); err != nil {
		t.Fatal(err)
	}
	rows := "1 0 0:1 / / rw - ext4 /dev/root rw\n"
	if b.prefixMnt {
		rows += "51 1 0:51 / " + b.prefix() + " rw - tmpfs tmpfs rw\n"
	}
	if b.stableMnt {
		src := filepath.Join(b.state, "protected", "views", tdGen, "runtime-resources")
		if b.stableSrc != "" {
			src = b.stableSrc
		}
		rows += "60 1 0:1 " + src + " " + b.stableTarget() + " ro - ext4 /dev/root rw\n"
	}
	mustWrite(t, b.mountinfo, rows)
}

func tdFixture(t *testing.T) *tdBox {
	t.Helper()
	root := t.TempDir()
	sleeper := exec.CommandContext(t.Context(), "sleep", "60")
	if err := sleeper.Start(); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = sleeper.Process.Kill(); _ = sleeper.Wait() })
	// Start returns once exec has closed the status pipe, before the kernel has set the new command line: until then
	// /proc/PID/cmdline reads empty, and the teardown lists "owned PID " where Python, slower to look, lists "owned PID sleep 60".
	cmdline := fmt.Sprintf("/proc/%d/cmdline", sleeper.Process.Pid)
	for deadline := time.Now().Add(5 * time.Second); ; time.Sleep(time.Millisecond) {
		if b, _ := os.ReadFile(cmdline); string(b) == "sleep\x0060\x00" { //nolint:gosec // the test's own child's /proc entry
			break
		}
		if time.Now().After(deadline) {
			t.Fatalf("%s never read sleep 60", cmdline)
		}
	}
	boot, err := os.ReadFile("/proc/sys/kernel/random/boot_id")
	if err != nil {
		t.Fatal(err)
	}
	b := &tdBox{state: filepath.Join(root, "state"), cgroup: filepath.Join(root, "cg"), mountinfo: filepath.Join(root, "mountinfo"),
		now: time.Unix(time.Now().Unix(), 0), pid: sleeper.Process.Pid, empties: true,
		groups: map[string]string{
			tdUnit + ".service":        "/user.slice/app.slice/" + tdUnit + ".service",
			helperScope(tdUnit, "run"): "/user.slice/app.slice/" + helperScope(tdUnit, "run"),
		}}
	created, _ := time.Parse("20060102T150405Z", tdRun[:16])
	b.record = map[string]any{"id": "s1", "run": filepath.Join(b.state, "runs", "s1"), "prefix": b.prefix(), "unit": tdUnit,
		"state": "ready", "t_up": float64(created.Unix()), "boot_id": strings.TrimSpace(string(boot)), "reason": "stop requested",
		"secrets": map[string]any{"file": filepath.Join(b.state, "secrets", "mine.json")}, "ready_at": 1.0, "app_run": b.appRun()}
	return b
}

// stopper is a Stopper over the fixture: a fake runtime (its tail answers nothing), the systemctl the fixture answers (its stop
// job empties the cgroups unless the box says otherwise) and an Unmount that only notes its target.
func (b *tdBox) stopper() (s *Stopper, calls *[][]string, unmounted *[]string) {
	calls, unmounted = &[][]string{}, &[]string{}
	rt := &fake.Runtime{}
	s = &Stopper{State: b.state, Jobs: rt, Now: func() time.Time { return b.now },
		Records: tdRecords{doc: b.record},
		Stopped: func(context.Context, string) ([]byte, bool, error) {
			if b.stopped == nil {
				return nil, false, nil
			}
			raw, err := json.Marshal(b.stopped)
			if err != nil {
				return nil, false, fmt.Errorf("the fixture: %w", err)
			}
			return raw, true, nil
		},
		Procs: func(context.Context) ([]lifecycle.DeviceProc, error) { return nil, nil },
		Kit:   &tdHelpers{unmount: func(target string) error { *unmounted = append(*unmounted, target); return nil }},
		Systemctl: func(_ context.Context, _ time.Duration, args ...string) (string, string, int, error) {
			*calls = append(*calls, args)
			switch args[0] {
			case "show":
				return b.groups[args[len(args)-1]] + "\n", "", 0, nil
			case "stop":
				for _, rel := range b.groups {
					if procs := filepath.Join(b.cgroup+rel, "cgroup.procs"); rel != "" && b.empties {
						_ = os.WriteFile(procs, nil, 0o600)
					}
				}
			}
			return "", "", 0, nil
		},
		Roots: teardownRoots{Cgroup: b.cgroup, MountInfo: b.mountinfo}}
	return s, calls, unmounted
}

// goSide runs the Go teardown on the fixture: its answer, the systemctl calls and the unmounts.
func (b *tdBox) goSide(t *testing.T, phase string, execs json.RawMessage, wait bool) (map[string]any, [][]string, []string) {
	t.Helper()
	b.build(t)
	s, calls, unmounted := b.stopper()
	as, w := ports.RunAs{Device: "d1"}, ports.StopSpec{Wait: wait, Timeout: 240, NoRefill: true} // as the oracle asks
	var got ports.Teardown
	var err error
	if phase == "reap" {
		got, err = s.Reap(t.Context(), as, w, "s1")
	} else {
		got, err = s.Finish(t.Context(), as, w, "s1", &ports.StopFinish{Started: epochS(b.now) - 1.25, Deadline: epochS(b.now) + 60, Execs: execs})
	}
	var failure *ports.StopFailure
	if errors.As(err, &failure) {
		out := map[string]any{"error": failure.Class, "message": failure.Message}
		for k, v := range failure.Fields {
			out[k] = decodeAny(v)
		}
		return out, *calls, *unmounted
	}
	if err != nil {
		t.Fatal(err)
	}
	return plainReport(t, got.Report), *calls, *unmounted
}

func plainReport(t *testing.T, r ports.Report) map[string]any {
	t.Helper()
	raw, err := json.Marshal(r)
	if err != nil {
		t.Fatal(err)
	}
	var out map[string]any
	if err := json.Unmarshal(raw, &out); err != nil {
		t.Fatal(err)
	}
	return out
}

// tdHelpers are the kit helpers a fixture's stop runs, as the test says.
type tdHelpers struct {
	unmount func(target string) error
	start   func(as ports.RunAs, token string)
	kit     string
}

func (h *tdHelpers) Unmount(_ context.Context, target string) error {
	if h.unmount == nil {
		return nil
	}
	return h.unmount(target)
}

func (h *tdHelpers) ReleaseStable(context.Context) json.RawMessage {
	return json.RawMessage(`["/s/sr-0001/p/runtime-resources"]`)
}

func (h *tdHelpers) StartRefill(_ context.Context, as ports.RunAs, token string) {
	if h.start != nil {
		h.start(as, token)
	}
}

func (h *tdHelpers) KitHome() string { return h.kit }

type tdRecords struct{ doc map[string]any }

func (r tdRecords) OfDevice(context.Context, string) ([]byte, bool, error) {
	if r.doc == nil {
		return nil, false, nil
	}
	raw, err := json.Marshal(r.doc)
	if err != nil {
		return nil, false, fmt.Errorf("the fixture: %w", err)
	}
	return raw, true, nil
}
func (tdRecords) ForegroundLive(context.Context) (bool, error) { return false, nil }
func (tdRecords) DeviceUp(context.Context) (bool, error)       { return false, nil }
func (tdRecords) Starting(context.Context) (bool, error)       { return false, nil }

// The teardown answers what Python's answered on the same host: its processes found and left, its mounts, its receipt check, its
// verdict and what it ran (systemctl in the same order, the mount helper on the same target). Python's answers are recorded in
// testdata/stop_teardown_golden.jsonl (the lab route's teardown, lab_down.py, on these fixtures, before L3c deleted it). Its next step is written
// there as an answer has it now: a command, the words beside it, and the other command.
func TestTheTeardownAnswersWhatPythonAnswered(t *testing.T) {
	golden := tdGolden(t)
	cases := map[string]struct {
		edit  func(b *tdBox)
		want  string // a fragment of the Go answer this case is about
		phase string
		execs json.RawMessage
		wait  bool
	}{
		"a dead runner's tmpfs is released and still counted": {phase: "finish", wait: true, execs: json.RawMessage(`[{"pid":9,"released":true}]`),
			edit: func(b *tdBox) { b.prefixMnt = true }, want: `"private_mounts":"remaining"`},
		"the shared stable view is retained, and clean": {phase: "finish", edit: func(b *tdBox) { b.stableMnt = true }, want: `"mount_id":"60"`},
		"an exec still held fails the stop":             {phase: "finish", execs: json.RawMessage(`[{"pid":9,"released":false}]`), edit: func(*tdBox) {}, want: `{"kind":"exec","pid":9}`},
		"a reap that leaves processes":                  {phase: "reap", edit: func(b *tdBox) { b.empties = false; b.record["state"] = "failed" }, want: `"kind":"runtime-processes"`},
		"a replaced session is finished from its run's copy": {phase: "finish", edit: func(b *tdBox) {
			b.stopped = b.record
			b.stopped["device"] = "d1"
			b.record = map[string]any{"id": "s2", "state": "ready"}
		}, want: `"superseded_by":"s2"`},
		"a replaced session with no copy names the newer one": {phase: "finish", edit: func(b *tdBox) { b.record = map[string]any{"id": "s2"} }, want: `"already":true`},
		"no session": {phase: "finish", edit: func(b *tdBox) { b.record = nil }, want: `"error":"no-session"`},
		"a reap of a replaced session touches nothing": {phase: "reap", edit: func(b *tdBox) {
			b.record = map[string]any{"id": "s2", "state": "failed", "unit": tdUnit}
		}, want: `"error":"no-session"`},
		"a finish that leaves processes leaves the mounts": {phase: "finish", edit: func(b *tdBox) { b.empties = false; b.prefixMnt = true },
			want: `"private_mounts":"remaining"`},
		"a unit name that is not a launch unit's": {phase: "finish", edit: func(b *tdBox) { b.record["unit"] = "ios-linux-app-../x" },
			want: `not a launch unit`},
		"a private root outside the state's own": {phase: "finish", edit: func(b *tdBox) {
			b.record["prefix"] = filepath.Join(b.state, "xx-12345678", "p")
		}, want: `"errors":["private-mount-inspection-unavailable"]`},
		"a stable view mounted from elsewhere": {phase: "finish", edit: func(b *tdBox) { b.stableMnt = true; b.stableSrc = "/elsewhere" },
			want: `"errors":["run-receipt-or-cache-identity-unverified"]`},
		"a launch stopped before its prefix": {phase: "finish", edit: func(b *tdBox) {
			delete(b.record, "prefix")
			delete(b.record, "ready_at")
			delete(b.record, "app_run")
		}, want: `before it named a prefix`},
	}
	for name, c := range cases {
		t.Run(name, func(t *testing.T) {
			b := tdFixture(t)
			c.edit(b)
			goOut, goCalls, goUnmounted := b.goSide(t, c.phase, c.execs, c.wait)
			if _, ok := goOut["darling_procs_on_host"]; ok { // the host's, read at its own moment: only that it is said
				goOut["darling_procs_on_host"] = "$ANY"
			}
			if g, _ := json.Marshal(goOut); !strings.Contains(string(g), c.want) {
				t.Errorf("the case is not what it says: %s has no %s", g, c.want)
			}
			row, err := json.Marshal(map[string]any{"case": name, "out": goOut, "systemctl": goCalls, "unmounted": goUnmounted})
			if err != nil {
				t.Fatal(err)
			}
			var got any
			if err := json.Unmarshal([]byte(b.normal(string(row))), &got); err != nil {
				t.Fatal(err)
			}
			want, ok := golden[name]
			if !ok {
				t.Fatalf("no recorded answer for %q", name)
			}
			if !reflect.DeepEqual(got, want) {
				g, _ := json.MarshalIndent(got, "", " ")
				p, _ := json.MarshalIndent(want, "", " ")
				t.Errorf("answers differ\ngo: %s\npython: %s", g, p)
			}
		})
	}
}

// A view that did not pass its check gets another name while devices have it mounted (view_cache.py). `down` of such a device said
// that its cleanup could not be verified, with nothing left behind.
func TestAViewRenamedUnderItsMountIsStillTheReceipts(t *testing.T) {
	views := func(b *tdBox) string { return filepath.Join(b.state, "protected", "views") }
	for name, c := range map[string]struct {
		root  func(b *tdBox) string
		clean bool
	}{
		"its new name": {func(b *tdBox) string { return views(b) + "/.revoked-" + tdGen + "-1798236711/runtime-resources" }, true},
		"another view's": {func(b *tdBox) string {
			return views(b) + "/.revoked-" + strings.Repeat("b", 64) + "-1798236711/runtime-resources"
		}, false},
		"no time":        {func(b *tdBox) string { return views(b) + "/.revoked-" + tdGen + "-/runtime-resources" }, false},
		"another folder": {func(*tdBox) string { return "/elsewhere/.revoked-" + tdGen + "-1798236711/runtime-resources" }, false},
		"inside it": {func(b *tdBox) string {
			return views(b) + "/.revoked-" + tdGen + "-1798236711/runtime-resources/System"
		}, false},
	} {
		t.Run(name, func(t *testing.T) {
			b := tdFixture(t)
			b.stableMnt, b.stableSrc = true, c.root(b)
			b.build(t)
			s, _, _ := b.stopper()
			got, err := b.finish(t, s)
			if err != nil {
				t.Fatal(err)
			}
			raw, _ := json.Marshal(got)
			if strings.Contains(string(raw), `"cleanup_verified":true`) != c.clean || strings.Contains(string(raw), "could not be verified") == c.clean {
				t.Errorf("%s", raw)
			}
		})
	}
}

// An update moves an account's view from its own folder into the machine's store and shows it at the same path (frostline_store.py publish).
// `down` of a device that had ended before said, each time, that its cleanup could not be verified, with nothing left behind.
func TestAViewThatMovedToTheStoreIsStillTheReceipts(t *testing.T) {
	inside := "/protected/views/" + tdGen + "/runtime-resources"
	for name, c := range map[string]struct {
		root  string
		clean bool
	}{
		"the account's own folder": {"/home/u/state" + inside, true},
		"the store":                {"/store.a/1000" + inside, true},
		"another view":             {"/home/u/state/protected/views/" + strings.Repeat("b", 64) + "/runtime-resources", false},
		"inside it":                {"/home/u/state" + inside + "/System", false},
		"not a clean path":         {"/home/u/state/x/.." + inside, false},
		"another folder":           {"/home/u/elsewhere/" + tdGen + "/runtime-resources", false},
	} {
		for _, stableToo := range []bool{false, true} {
			t.Run(fmt.Sprintf("%s, stable too %v", name, stableToo), func(t *testing.T) {
				b := tdFixture(t)
				b.record["state"] = "ended"
				b.build(t)
				source := b.state + inside
				mustWrite(t, b.mountinfo, "1 0 0:1 / / rw - ext4 /dev/root rw\n41 1 0:1 /home/u/state "+b.state+" rw - ext4 /dev/root rw\n"+
					"42 41 0:1 /store.a/1000/protected/views/"+tdGen+" "+filepath.Dir(source)+" ro - ext4 /dev/root rw\n")
				name := filepath.Join(b.appRun(), "result.json")
				raw, err := os.ReadFile(name) //nolint:gosec // the fixture's own
				if err != nil {
					t.Fatal(err)
				}
				recorded := "/store.a/1000" + inside
				if stableToo {
					recorded = c.root
				}
				text := strings.Replace(string(raw), fmt.Sprintf(`"root":%q`, source), fmt.Sprintf(`"root":%q`, recorded), 1)
				text = strings.Replace(text, `"state":"reused"}}`, fmt.Sprintf(`"state":"reused","mount":{"mount_id":575,"root":%q}}}`, c.root), 1)
				if text == string(raw) || !strings.Contains(text, `"mount_id":575`) {
					t.Fatalf("the fixture is not what this test edits: %s", raw)
				}
				mustWrite(t, name, text)
				s, _, _ := b.stopper()
				got, err := s.Reap(t.Context(), ports.RunAs{Device: "d1"}, ports.StopSpec{}, "s1")
				if err != nil {
					t.Fatal(err)
				}
				if out := plainReport(t, got.Report); (out["ok"] == true) != c.clean || (out["teardown"] == "unverified") == c.clean {
					t.Errorf("%v", out)
				}
			})
		}
	}
}

// The record of a phone that is kept ready names its run from the start. A second `down` that met it as it started said that its cleanup
// could not be verified, and so did every later one, with nothing left behind. Its receipt decides, and only an early one of its own.
func TestTheEarlyReceiptOfAPhoneKeptReadyIsRead(t *testing.T) {
	const early = `{"kind":"linux-app-launch-diagnostic","ui_passed":false,"steps":[{"name":"runtime-before"}]`
	for name, c := range map[string]struct {
		edit    func(b *tdBox)
		receipt string // "" for none
		clean   bool
	}{
		"before its view":        {func(*tdBox) {}, early + "}", true},
		"no receipt":             {func(*tdBox) {}, "", false},
		"ready before":           {func(b *tdBox) { b.record["ready_at"] = 1.0 }, early + "}", false},
		"its mounts are left":    {func(b *tdBox) { b.prefixMnt = true }, early + "}", false},
		"its processes are left": {func(b *tdBox) { b.empties = false }, early + "}", false},
		"a receipt cut in two":   {func(*tdBox) {}, early, false},
		"no receipt's words":     {func(*tdBox) {}, "{}", false},
		"another kind":           {func(*tdBox) {}, strings.Replace(early, "linux-app-launch-diagnostic", "wineprefix-guard", 1) + "}", false},
		"no steps":               {func(*tdBox) {}, `{"kind":"linux-app-launch-diagnostic"}`, false},
		"steps that are none":    {func(*tdBox) {}, `{"kind":"linux-app-launch-diagnostic","steps":2}`, false},
		"a view":                 {func(*tdBox) {}, early + `,"resource_view":{}}`, false},
		"a view cache":           {func(*tdBox) {}, early + `,"view_cache":{}}`, false},
		"a shared root":          {func(*tdBox) {}, early + `,"stable_simulator_root":{}}`, false},
	} {
		t.Run(name, func(t *testing.T) {
			b := tdFixture(t)
			delete(b.record, "ready_at")
			delete(b.record, "first_ui")
			c.edit(b)
			b.build(t)
			run, _ := b.record["app_run"].(string)
			file := filepath.Join(run, "result.json")
			if err := os.Remove(file); err != nil {
				t.Fatal(err)
			}
			if c.receipt != "" {
				if err := os.WriteFile(file, []byte(c.receipt), 0o600); err != nil {
					t.Fatal(err)
				}
			}
			s, _, _ := b.stopper()
			got, err := b.finish(t, s)
			if err != nil {
				t.Fatal(err)
			}
			raw, _ := json.Marshal(got)
			if strings.Contains(string(raw), `"cleanup_verified":true`) != c.clean {
				t.Errorf("%s", raw)
			}
		})
	}
	state := t.TempDir()
	run := filepath.Join(state, "launch", "r", "20261203T000000Z-aaaa")
	if err := os.MkdirAll(run+"b", 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(run+"b", "result.json"), []byte(early+"}"), 0o600); err != nil {
		t.Fatal(err)
	}
	for _, own := range []string{"", run, run + "b"} { // none, one that is gone, another with such a receipt
		if noView(state, map[string]any{"app_run": run}, own) {
			t.Errorf("%q stands in for the run that the record names", own)
		}
	}
}

func (b *tdBox) finish(t *testing.T, s *Stopper) (map[string]any, error) {
	t.Helper()
	in := &ports.StopFinish{Started: epochS(b.now), Deadline: epochS(b.now) + 60}
	got, err := s.Finish(t.Context(), ports.RunAs{Device: "d1"}, ports.StopSpec{Timeout: 240}, "s1", in)
	if err != nil {
		return nil, err
	}
	return plainReport(t, got.Report), nil
}

// A host whose launch unit cannot be read or signalled ends the stop as a cleanup that could not be verified, and nothing after
// the unit is touched.
func TestAUnitThatCannotBeStoppedIsACleanupNotVerified(t *testing.T) {
	b := tdFixture(t)
	b.build(t)
	s, _, unmounted := b.stopper()
	s.Systemctl = func(context.Context, time.Duration, ...string) (string, string, int, error) {
		return "", "", -1, errors.New("no user manager")
	}
	_, err := b.finish(t, s)
	var failure *ports.StopFailure
	if !errors.As(err, &failure) || failure.Class != "cleanup-failed" || !strings.Contains(string(failure.Fields["shutdown_resources"]), "process-inspection-or-signal-failed") {
		t.Fatalf("%v", err)
	}
	if len(*unmounted) != 0 {
		t.Errorf("unmounted %v", *unmounted)
	}
}

// A launch that is killed unmounts nothing itself: neither its prefix nor what the host showed its tree under v/ (its app, its saved data,
// the device's caches). What is left there makes every later stop say that mounts remain.
func TestAKilledLaunchLeavesNoMount(t *testing.T) {
	t.Parallel()
	state := t.TempDir()
	mine, other, table := filepath.Join(state, "dn-0000000a"), filepath.Join(state, "dn-0000000b"), filepath.Join(state, "mountinfo")
	shown := []string{mine + "/v/appdata/d1/.com.a.lock", mine + "/v/appdata/d1/com.a", mine + "/v/apps/com.a-1"}
	for name, tc := range map[string]struct{ mounted, want []string }{
		"a prefix takes what is below it along": {[]string{mine + "/p", mine + "/p/runtime-resources"}, []string{mine + "/p"}},
		"a view alone":                          {[]string{mine + "/p/runtime-resources", shown[2]}, []string{mine + "/p/runtime-resources", shown[2]}},
		"its app and its data, each once":       {[]string{shown[2], shown[1], mine + "/p", shown[0], shown[1]}, append([]string{mine + "/p"}, shown...)},
		"what is shown alone":                   {[]string{shown[1]}, shown[1:2]},
		"nothing of another device":             {[]string{other + "/p", other + "/v/apps/com.a-1", state + "/v/apps/x"}, nil},
	} {
		rows := "1 0 0:1 / / rw - ext4 /dev/root rw\n"
		for i, target := range tc.mounted {
			rows += fmt.Sprintf("%d 1 0:51 / %s rw - ext4 /dev/root rw\n", 50+i, target)
		}
		mustWrite(t, table, rows)
		var got []string
		releaseDeadMounts(state, table, map[string]any{"prefix": mine + "/p"}, func(target string) error {
			got = append(got, target)
			return errors.New("busy") // one that stays does not keep the others
		})
		if !slices.Equal(got, tc.want) {
			t.Errorf("%s: unmounted %v, want %v", name, got, tc.want)
		}
	}
}

// The job that follows a stop (the order-record kick and the retention pass) is started only after a finish that ended clean
// outside a developer overlay, and after the stop's answer (as a task of the core's drain), so its fields are never the answer's and
// a job that does not start changes nothing.
func TestTheJobFollowsACleanStopAfterItsAnswer(t *testing.T) {
	for _, c := range []struct {
		edit func(b *tdBox)
		name string
		want bool
	}{
		{name: "clean", edit: func(*tdBox) {}, want: true},
		{name: "overlay", edit: func(b *tdBox) { b.record["dev_overlay"] = true }},
		{name: "processes left", edit: func(b *tdBox) { b.empties = false }},
	} {
		b := tdFixture(t)
		c.edit(b)
		b.build(t)
		s, _, _ := b.stopper()
		var later []func()
		started := ""
		s.Background = func(f func()) bool { later = append(later, f); return true }
		s.Jobs = &fake.Runtime{StartFn: func(as ports.RunAs, job ports.Job) (ports.Started, error) {
			started = as.Device + ":" + string(job)
			return ports.Started{}, errors.New("the runtime did not start")
		}}
		out, err := b.finish(t, s)
		if err != nil && c.want {
			t.Fatal(err)
		}
		if started != "" || out["order_records"] != nil || out["retention"] != nil || out["tail"] != nil {
			t.Errorf("%s: started during the stop (%q) or answered with it: %v", c.name, started, out)
		}
		for _, f := range later {
			f()
		}
		if (started == "d1:"+string(ports.JobAfterDown)) != c.want { // as the stopped device
			t.Errorf("%s: started %q, want %v", c.name, started, c.want)
		}
	}
}

// A start of the machine ends every program and every mount of a launch. The stop of a session from before it says so and is done with it: it
// said "unverified" at every down, for good. Only a boot that is known, and is another one, says that.
func TestAStopOfASessionFromBeforeTheMachineStartedAgainIsVerified(t *testing.T) {
	t.Parallel()
	for then, sure := range map[string]bool{"another-boot": true, "": false} {
		b := tdFixture(t)
		b.record["state"], b.record["boot_id"] = "ended", then
		b.build(t)
		if !sure {
			mustT(t, os.RemoveAll(b.appRun()))
		}
		s, _, _ := b.stopper()
		got, err := s.Reap(t.Context(), ports.RunAs{Device: "d1"}, ports.StopSpec{}, "s1")
		if err != nil {
			t.Fatal(err)
		}
		out := plainReport(t, got.Report)
		resources, _ := out["shutdown_resources"].(map[string]any)
		identity, _ := resources["shared_cache_identity"].(string)
		if out["ok"] != sure || (out["teardown"] == "unverified") == sure || strings.Contains(identity, "started again") != sure {
			t.Errorf("boot %q: %v", then, out)
		}
	}
}

// A session that is long over cannot always be verified in full: once `gc` took its run's folder, no
// receipt says which shared cache it used. Its stop still says that nothing is left, in the fields that the end of a private device reads
// (lifecycleverbs.nothingLeft): without them its data could never be erased.
func TestAStopOfAnOldSessionStillSaysThatNothingIsLeft(t *testing.T) {
	t.Parallel()
	for name, change := range map[string]func(b *tdBox){
		"its run's folder is gone": func(b *tdBox) { mustT(t, os.RemoveAll(b.appRun())) },
	} {
		b := tdFixture(t)
		b.record["state"] = "ended"
		b.build(t)
		change(b)
		s, _, _ := b.stopper()
		got, err := s.Reap(t.Context(), ports.RunAs{Device: "d1"}, ports.StopSpec{}, "s1")
		if err != nil {
			t.Fatal(err)
		}
		out := plainReport(t, got.Report)
		resources, _ := out["shutdown_resources"].(map[string]any)
		left, told := out["remaining_resources"].([]any)
		if out["ok"] != false || out["teardown"] != "unverified" || !told || len(left) > 0 || resources["runtime_stopped"] != true || resources["private_mounts"] != "clean" {
			t.Errorf("%s: %v", name, out)
		}
	}
}

// A stop writes no doctor report, after a reap or a finish, even for a record that still says doctor (a session started before
// #2365 dropped up --doctor): a reap starts no runtime step and neither answer has a doctor field.
func TestAStopWritesNoDoctorReport(t *testing.T) {
	for _, phase := range []string{"reap", "finish"} {
		b := tdFixture(t)
		b.record["state"], b.record["doctor"] = "ended", true
		b.build(t)
		s, _, _ := b.stopper()
		rt := &fake.Runtime{}
		s.Jobs = rt
		var out map[string]any
		if phase == "reap" {
			got, err := s.Reap(t.Context(), ports.RunAs{Device: "d1"}, ports.StopSpec{}, "s1")
			if err != nil {
				t.Fatal(err)
			}
			out = plainReport(t, got.Report)
			if calls := rt.Calls(); len(calls) > 0 {
				t.Errorf("the reap asked %v", calls)
			}
		} else {
			var err error
			if out, err = b.finish(t, s); err != nil {
				t.Fatal(err)
			}
		}
		if _, ok := out["doctor"]; ok {
			t.Errorf("%s answered a doctor report: %v", phase, out["doctor"])
		}
		if _, err := os.Stat(filepath.Join(b.state, "runs", "s1", "doctor")); !os.IsNotExist(err) {
			t.Errorf("%s made a doctor folder: %v", phase, err)
		}
	}
}

// A record whose supervisor is gone reads failed and orphaned (read_session's view), so the verb records it failed, not ended.
func TestAnOrphanedRecordIsFinishedAsFailed(t *testing.T) {
	b := tdFixture(t)
	b.build(t)
	s, _, _ := b.stopper()
	var judged []byte
	s.Orphan = func(raw []byte) string { judged = raw; return "supervisor exited before cleanup" }
	out, err := b.finish(t, s)
	if err != nil || out["state"] != "failed" || !bytes.Contains(judged, []byte(`"id":"s1"`)) {
		t.Fatalf("%v %v", out, err)
	}
	b.build(t)
	b.record["state"] = "ended" // an ended record is never judged
	s, _, _ = b.stopper()
	s.Orphan = func([]byte) string { t.Error("an ended record was judged"); return "x" }
	if out, err = b.finish(t, s); err != nil || out["state"] != "ended" {
		t.Fatalf("%v %v", out, err)
	}
}

// The launch's own payload and every payload older than ten minutes go; a younger one stays, and a record that names a file
// outside the secrets folder deletes nothing.
func TestTheLaunchSecretsAreDroppedAndSwept(t *testing.T) {
	b := tdFixture(t)
	outside := filepath.Join(t.TempDir(), "mine.json") // the same name as the payload in the folder
	mustWrite(t, outside, "{}")
	for _, named := range []string{"", outside} {
		if named != "" {
			b.record["secrets"] = map[string]any{"file": named}
		}
		b.build(t)
		s, _, _ := b.stopper()
		if _, err := b.finish(t, s); err != nil {
			t.Fatal(err)
		}
		dir := filepath.Join(b.state, "secrets")
		for name, kept := range map[string]bool{"mine.json": named != "", "old.json": false, "young.json": true} {
			if _, err := os.Stat(filepath.Join(dir, name)); (err == nil) != kept {
				t.Errorf("named %q: %s kept %v, want %v", named, name, err == nil, kept)
			}
		}
	}
	if _, err := os.Stat(outside); err != nil {
		t.Errorf("a file outside the secrets folder was deleted: %v", err)
	}
	b.record["secrets"] = map[string]any{"file": filepath.Join(b.state, "secrets", ".hidden.json")} // the store's own, not a payload
	b.build(t)
	mustWrite(t, filepath.Join(b.state, "secrets", ".hidden.json"), "{}")
	s, _, _ := b.stopper()
	if _, err := b.finish(t, s); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(filepath.Join(b.state, "secrets", ".hidden.json")); err != nil {
		t.Errorf("a dot file the record named was deleted: %v", err)
	}
}

// A process the device query lists again after its exit was seen (a pid the listing has not caught up with) ends the wait at
// once, and is named, rather than spinning to the deadline.
func TestThePrefixWaitEndsWhenAnExitedProcessIsListedAgain(t *testing.T) {
	b := tdFixture(t)
	b.build(t)
	child := exec.CommandContext(t.Context(), "true")
	if err := child.Run(); err != nil {
		t.Fatal(err)
	}
	pid := child.Process.Pid
	s, _, _ := b.stopper()
	s.Now = time.Now
	s.Procs = func(context.Context) ([]lifecycle.DeviceProc, error) {
		return []lifecycle.DeviceProc{{PID: pid, Folder: b.prefix()}}, nil
	}
	now := epochS(time.Now())
	got, err := s.Finish(t.Context(), ports.RunAs{Device: "d1"}, ports.StopSpec{Wait: true}, "s1", &ports.StopFinish{Started: now, Deadline: now + 2})
	if err != nil {
		t.Fatal(err)
	}
	out := plainReport(t, got.Report)
	waited, _ := out["waited_s"].(float64)
	left, _ := out["leftover"].([]any)
	if waited > 0.5 || len(left) != 1 || left[0] != float64(pid) {
		t.Errorf("waited %v, left %v", waited, left)
	}
}

// With --wait the stop waits for the session's prefix to hold no process: woken by the exit, and what stays is named when the
// deadline comes. The exit is timed from the wait's first process query, not from the call: on a loaded box the teardown before
// the wait can take longer than any fixed timer, and a process gone before the wait starts tests nothing.
func TestThePrefixWaitEndsAtTheExitAndNamesWhatStays(t *testing.T) {
	for _, exits := range []bool{true, false} {
		b := tdFixture(t)
		b.build(t)
		child := exec.CommandContext(t.Context(), "sleep", "60")
		if err := child.Start(); err != nil {
			t.Fatal(err)
		}
		pid := child.Process.Pid
		go func() { _ = child.Wait() }()
		s, _, _ := b.stopper()
		s.Now = time.Now
		var arm sync.Once
		s.Procs = func(context.Context) ([]lifecycle.DeviceProc, error) { // as cgroup.procs lists it: an exited process (a zombie) is not
			if exits {
				arm.Do(func() { time.AfterFunc(150*time.Millisecond, func() { _ = child.Process.Kill() }) })
			}
			if !cgroupProcsLists(os.ReadFile(fmt.Sprintf("/proc/%d/stat", pid))) {
				return []lifecycle.DeviceProc{{PID: 1, Folder: "/elsewhere"}}, nil
			}
			return []lifecycle.DeviceProc{{PID: pid, Folder: b.prefix()}, {PID: 1, Folder: "/elsewhere"}}, nil
		}
		within := 1.2 // the deadline the process that stays is named at
		if exits {
			within = 10 // far past the exit: a wait that ended at the deadline is plain to see
		}
		start := time.Now()
		now := epochS(start)
		got, err := s.Finish(t.Context(), ports.RunAs{Device: "d1"}, ports.StopSpec{Wait: true}, "s1", &ports.StopFinish{Started: now, Deadline: now + within})
		took := time.Since(start)
		_ = child.Process.Kill()
		if err != nil {
			t.Fatal(err)
		}
		out := plainReport(t, got.Report)
		waited, _ := out["waited_s"].(float64)
		left, _ := out["leftover"].([]any)
		stayed := len(left) == 1 && left[0] == float64(pid)
		if exits && (len(left) != 0 || waited < 0.1 || waited > 5) || !exits && (!stayed || took < 1200*time.Millisecond) {
			t.Errorf("exits %v: waited %v (call %v), left %s", exits, waited, took, left)
		}
	}
}

// cgroupProcsLists says whether cgroup.procs still lists the process whose /proc/PID/stat read gave stat and err. One that
// exited is not listed: a zombie (Z), and one its parent is reaping (X: /proc still shows it until the reap unhashes it).
func cgroupProcsLists(stat []byte, err error) bool {
	end := bytes.LastIndexByte(stat, ')')
	if err != nil || end < 0 || end+2 >= len(stat) {
		return false
	}
	return !bytes.ContainsAny(stat[end+2:end+3], "ZXx")
}

// The prefix wait's fake lists a process as cgroup.procs does. A reaped process can still be read in /proc as X (dead) for a
// moment after its pidfd fired: listed again, it ended the wait at the exit with the pid named as staying (FLAKES 12-18).
func TestTheFakeProcessListDropsAnExitedProcess(t *testing.T) {
	for _, c := range []struct {
		err    error
		stat   string
		listed bool
	}{
		{nil, "42 (sleep) S 1 42 42 0 -1", true},
		{nil, "42 (sl) eep) R 1 42 42 0 -1", true},
		{nil, "42 (sleep) Z 1 42 42 0 -1", false},
		{nil, "42 (sleep) X 1 42 42 0 -1", false},
		{os.ErrNotExist, "", false},
	} {
		if got := cgroupProcsLists([]byte(c.stat), c.err); got != c.listed {
			t.Errorf("%q %v: listed %v, want %v", c.stat, c.err, got, c.listed)
		}
	}
}

// A cgroup whose events file still says populated is waited for up to the bound, and one that is gone is empty.
func TestTheUnitWaitIsTheCgroupsEvent(t *testing.T) {
	dir := t.TempDir()
	mustWrite(t, filepath.Join(dir, "cgroup.events"), "populated 1\nfrozen 0\n")
	start := time.Now()
	if empty, err := waitEmpty(t.Context(), dir, 200*time.Millisecond); err != nil || empty || time.Since(start) < 150*time.Millisecond {
		t.Fatalf("populated: %v %v after %v", empty, err, time.Since(start))
	}
	if empty, err := waitEmpty(t.Context(), filepath.Join(dir, "gone"), time.Second); err != nil || !empty {
		t.Fatalf("gone: %v %v", empty, err)
	}
}

// A cgroup that is removed right after its last process ended loses its event: a plain file, which never raises one, stands for it.
// The wait ran to its bound, 60 s of a down.
func TestTheUnitWaitOutlivesALostEvent(t *testing.T) {
	dir := t.TempDir()
	events := filepath.Join(dir, "cgroup.events")
	mustWrite(t, events, "populated 1\nfrozen 0\n")
	emptied := make(chan error, 1)
	time.AfterFunc(100*time.Millisecond, func() { emptied <- os.WriteFile(events, []byte("populated 0\nfrozen 0\n"), 0o600) })
	start := time.Now()
	if empty, err := waitEmpty(t.Context(), dir, 10*time.Second); err != nil || !empty || time.Since(start) > 5*time.Second {
		t.Fatalf("empty %v %v after %v", empty, err, time.Since(start))
	}
	if err := <-emptied; err != nil {
		t.Fatal(err)
	}
}

// A run file the teardown reads that is a FIFO (a device can write in its run) is refused at once: the core is never held in an
// open or a read it cannot cancel.
func TestARunFileThatIsAFIFOIsRefusedNotWaitedOn(t *testing.T) {
	for _, c := range []struct {
		name string
		held bool // a survivor holds its write end: a read would wait for data (with none, an open would wait)
	}{{"receipt", true}, {"launch.stdout", true}, {"launch.stdout", false}} {
		name := c.name
		b := tdFixture(t)
		b.stableMnt = true
		b.build(t)
		path := filepath.Join(b.appRun(), "result.json")
		if name == "launch.stdout" {
			path = filepath.Join(b.state, "runs", "s1", "run", "launch.stdout")
		}
		if err := os.Remove(path); err != nil {
			t.Fatal(err)
		}
		if err := syscall.Mkfifo(path, 0o600); err != nil {
			t.Fatal(err)
		}
		if c.held {
			writer, err := os.OpenFile(path, os.O_RDWR, 0) //nolint:gosec // the fixture's own FIFO
			if err != nil {
				t.Fatal(err)
			}
			t.Cleanup(func() { _ = writer.Close() })
		}
		s, _, _ := b.stopper()
		done := make(chan error, 1)
		go func() { _, err := b.finish(t, s); done <- err }()
		select {
		case <-done:
		case <-time.After(10 * time.Second):
			t.Errorf("%s (writer held %v): the teardown waits on a FIFO", name, c.held)
		}
	}
}

// The run receipt is read only when it is a plain file with one link, as frostline_shutdown.read_bounded reads it since
// SEC-2516 F2: a device can rewrite its run, so a hard link to a file elsewhere is refused, not read as the receipt.
func TestARunReceiptWithASecondLinkIsRefused(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "result.json")
	mustWrite(t, path, `{"resource_view": "v", "view_cache": "c"}`)
	if _, err := tdReceipt(path); err != nil {
		t.Fatalf("one link: %v", err)
	}
	if err := os.Link(path, filepath.Join(dir, "elsewhere.json")); err != nil {
		t.Fatal(err)
	}
	if _, err := tdReceipt(path); err == nil || !strings.Contains(err.Error(), "not a plain file") {
		t.Fatalf("two links: %v", err)
	}
}

// The secrets file a record names goes only when it is a regular file directly in STATE/secrets: never through a link on the
// way (x/.. under a linked x), never a folder.
func TestTheSecretsDropFollowsNoLinkAndRemovesNoFolder(t *testing.T) {
	b := tdFixture(t)
	b.build(t)
	elsewhere := t.TempDir()
	mustWrite(t, filepath.Join(elsewhere, "victim.json"), "{}")
	if err := os.MkdirAll(filepath.Join(elsewhere, "sub"), 0o750); err != nil {
		t.Fatal(err)
	}
	secrets := filepath.Join(b.state, "secrets")
	if err := os.Symlink(filepath.Join(elsewhere, "sub"), filepath.Join(secrets, "x")); err != nil {
		t.Fatal(err)
	}
	if err := os.Mkdir(filepath.Join(secrets, "folder.json"), 0o750); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(filepath.Join(elsewhere, "victim.json"), filepath.Join(secrets, "link.json")); err != nil {
		t.Fatal(err)
	}
	for _, named := range []string{secrets + "/x/../victim.json", filepath.Join(secrets, "folder.json"),
		secrets + "/x/../young.json", filepath.Join(secrets, "link.json")} {
		b.record["secrets"] = map[string]any{"file": named}
		s, _, _ := b.stopper()
		s.dropSecrets(b.record)
	}
	if _, err := os.Stat(filepath.Join(elsewhere, "victim.json")); err != nil {
		t.Errorf("a file outside the secrets folder was deleted: %v", err)
	}
	for _, kept := range []string{"folder.json", "young.json", "link.json"} { // a folder, a path that is not clean, a link
		if _, err := os.Lstat(filepath.Join(secrets, kept)); err != nil {
			t.Errorf("%s was removed: %v", kept, err)
		}
	}
}

// A unit whose own cgroup cannot be looked up for its kill (after the first look found it) still has its helper scopes ended
// first, as frostline_unit.stop ended each one before it looked the unit up again and raised.
func TestTheHelperScopesEndBeforeTheUnitIsLookedUp(t *testing.T) {
	b := tdFixture(t)
	b.build(t)
	s, _, _ := b.stopper()
	inner := s.Systemctl
	shows := 0
	s.Systemctl = func(ctx context.Context, d time.Duration, args ...string) (string, string, int, error) {
		if args[0] == "show" && args[len(args)-1] == tdUnit+".service" {
			if shows++; shows == 1 {
				return inner(ctx, d, args...)
			}
			return "", "", -1, errors.New("no answer")
		}
		return inner(ctx, d, args...)
	}
	if _, err := b.finish(t, s); err == nil {
		t.Fatal("the stop did not fail")
	}
	got, err := os.ReadFile(filepath.Join(b.cgroup+b.groups[helperScope(tdUnit, "run")], "cgroup.kill"))
	if err != nil || string(got) != "1" {
		t.Errorf("the helper scope was not ended: %q %v", got, err)
	}
}

// The app run is the one the controller of the record's unit names, as frostline_launch.launch_controller finds it since #2668:
// a launch.stdout in the run folder (the device writes it) that names another launch's controller is not read.
func TestTheOwnAppRunComesFromTheUnitsControllerNotLaunchStdout(t *testing.T) {
	b := tdFixture(t)
	b.build(t)
	s, _, _ := b.stopper()
	if got := s.ownAppRun(t.Context(), b.record); got != b.appRun() {
		t.Fatalf("the unit's own controller names %s, got %q", b.appRun(), got)
	}
	other := filepath.Join(b.state, "controller-runs", "app-h85-I-20261207T000000Z-ffffff")
	elsewhere := filepath.Join(b.state, "launch", "r", "20261207T000000Z-other")
	if err := os.MkdirAll(elsewhere, 0o750); err != nil {
		t.Fatal(err)
	}
	mustWrite(t, filepath.Join(other, "app.stdout"), elsewhere+"\n")
	mustWrite(t, filepath.Join(b.state, "runs", "s1", "run", "launch.stdout"), `{"controller": "`+other+`"}`+"\n")
	if got := s.ownAppRun(t.Context(), b.record); got != b.appRun() {
		t.Fatalf("launch.stdout named another controller and was followed: %q", got)
	}
	if err := os.Remove(filepath.Join(b.state, "controller-runs", "app-h85-I-20261207T000000Z-abcdef", "app.stdout")); err != nil {
		t.Fatal(err)
	}
	if got := s.ownAppRun(t.Context(), b.record); got != "" {
		t.Fatalf("with no app.stdout in the unit's controller there is no app run, got %q", got)
	}
}

// normal is text with the fixture's own values (its folder, this boot, the sleeper's pid) named, so a recorded answer holds on any host.
func (b *tdBox) normal(text string) string {
	boot, _ := os.ReadFile("/proc/sys/kernel/random/boot_id")
	text = strings.ReplaceAll(text, filepath.Dir(b.state), "$ROOT")
	text = strings.ReplaceAll(text, strings.TrimSpace(string(boot)), "$BOOT")
	return strings.ReplaceAll(text, "owned "+strconv.Itoa(b.pid)+" ", "owned $PID ") // the sleeper, as the answers name it
}

// tdGolden is Python's recorded answer of each case, by name.
func tdGolden(t *testing.T) map[string]any {
	t.Helper()
	raw, err := os.ReadFile(filepath.Join("testdata", "stop_teardown_golden.jsonl"))
	if err != nil {
		t.Fatal(err)
	}
	out := map[string]any{}
	for _, line := range strings.Split(strings.TrimSpace(string(raw)), "\n") {
		var row map[string]any
		if err := json.Unmarshal([]byte(line), &row); err != nil {
			t.Fatal(err)
		}
		name, _ := row["case"].(string)
		out[name] = row
	}
	return out
}

// `down --all`'s last step is the kit's stable-root release; a stop with no kit (the lab tree's) releases none.
func TestReleaseStableIsTheKitsOrNoneWithoutAKit(t *testing.T) {
	s := &Stopper{}
	if got := string(s.ReleaseStable(t.Context(), ports.RunAs{})); got != "[]" {
		t.Fatalf("no kit: %s", got)
	}
	s.Kit = &tdHelpers{}
	if got := string(s.ReleaseStable(t.Context(), ports.RunAs{})); got != `["/s/sr-0001/p/runtime-resources"]` {
		t.Fatalf("the kit's: %s", got)
	}
}
