package lifecycleverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"reflect"
	"slices"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/domain/lifecycle"
	"frostline/domain/status"
	"frostline/service"
)

func str1(s string) *string { return &s }

func TestUpNamesAndAppsLines(t *testing.T) {
	apps := []lifecycle.App{
		{Name: "amelia/T3Code", Owner: str1("amelia"), Version: str1("1.0"), BundleID: str1("a.b")},
		{Name: "T3Code", Owner: str1("amelia"), Shared: true},
		{Name: "Wikipedia", Shared: true},
	}
	got := withUpNames(apps)
	if *got[0].Up != "amelia/T3Code" || *got[1].Up != "T3Code" || *got[2].Up != "Wikipedia" {
		t.Fatalf("up names %+v", got)
	}
	lines := appsLines(got)
	if !strings.HasPrefix(lines[0], "amelia/T3Code") || lines[len(lines)-1] != "Launch one: frostline up NAME" {
		t.Fatalf("lines %q", lines)
	}
	if got := appsLines(nil); !strings.HasPrefix(got[0], "No apps added yet.") {
		t.Fatalf("empty: %q", got)
	}
}

func TestCPUTextAndLeftoverNext(t *testing.T) {
	if got := cpuText([]int{0, 1, 2, 5}); got != "0-2,5" {
		t.Fatalf("cpu text %q", got)
	}
	if got := leftoverNext([]int{7, 8}).Said("d1"); got.Next != "frostline doctor" || !strings.HasSuffix(got.Hint, "(7, 8)") {
		t.Fatalf("next %+v", got)
	}
}

// psReads is a host with one live device (prefix P1) and two stray processes of an old prefix.
func psReads(t *testing.T, docs map[string]string) Reads {
	t.Helper()
	now := time.Unix(1100, 0)
	return Reads{
		Sessions: func(context.Context) (map[string]json.RawMessage, error) {
			out := map[string]json.RawMessage{}
			for k, v := range docs {
				out[k] = json.RawMessage(v)
			}
			return out, nil
		},
		Judge: func() service.Judge {
			return service.Judge{Runs: func(pid int, _ uint64) bool { return pid == 4242 }, Now: now}
		},
		Profiles: func() ([]status.Profile, error) { return nil, nil },
		Procs: func(context.Context, lifecycle.ProcScope) ([]lifecycle.DeviceProc, error) {
			return []lifecycle.DeviceProc{{PID: 3, Comm: "mldr", Folder: "/s/dn-aaaaaa/p"}, {PID: 7, Comm: "mldr", Folder: "/s/dn-bbbbbb/p"},
				{PID: 8, Comm: "darlingserver", Folder: "/s/dn-bbbbbb/p"}}, nil
		},
		Forwards: func(string) []lifecycle.Forward { return nil },
		Now:      func() time.Time { return now },
	}
}

func call(out *bytes.Buffer) *service.Request {
	return &service.Request{Stdout: out, Output: wire.OutputJSON}
}

func TestPsTableLeftoverAndEmpty(t *testing.T) {
	// the supervisor grace (supervisor_t within 3 s of now) keeps the record alive without a /proc entry
	live := `{"id":"s1","device":"d1","state":"ready","prefix":"/s/dn-aaaaaa/p","t_up":1000,"bound_end":1300,"supervisor_pid":4242,"supervisor_t":1099.5}`
	h := &Ps{Reads: psReads(t, map[string]string{"d1": live})}
	row, left := h.table(mustLive(t, h), mustProcs(t, h), 1100)
	if len(row) != 1 || row[0]["age_s"] != 100.0 || row[0]["remaining_s"] != 200.0 || row[0]["processes"] != 1 {
		t.Fatalf("row %+v", row)
	}
	if len(left) != 1 || left[0]["count"] != 2 || left[0]["prefix"] != "/s/dn-bbbbbb/p" {
		t.Fatalf("leftover %+v", left)
	}
	// the processes of no live session are what `doctor` names (leftover); a box with none left says nothing is left
	empty := &Ps{Reads: psReads(t, nil)}
	leftover, fix, err := empty.leftover(context.Background())
	if err != nil || len(leftover) != 2 || !strings.HasSuffix(fix, "(3, 7, 8)") || strings.Contains(fix, "kill") {
		t.Fatalf("leftover %v %q %v", leftover, fix, err)
	}
	none := &Ps{Reads: psReads(t, nil)}
	none.Procs = func(context.Context, lifecycle.ProcScope) ([]lifecycle.DeviceProc, error) { return nil, nil }
	if leftover, fix, err = none.leftover(context.Background()); err != nil || len(leftover) != 0 || fix != "" {
		t.Fatalf("a clean box: %v %q %v", leftover, fix, err)
	}
}

// device list is what `devices` answered with what `ps` told of each live device on its row, and nothing of the leftovers.
func TestDeviceListCarriesWhatPsToldOfEachLiveDevice(t *testing.T) {
	live := `{"id":"s1","device":"d1","state":"ready","prefix":"/s/dn-aaaaaa/p","t_up":1000,"bound_end":1300,"supervisor_pid":4242,"supervisor_t":1099.5}`
	reads := psReads(t, map[string]string{"d1": live})
	reads.BgFrozen = func() *lifecycle.BgPause { return nil }
	reads.HostCPUs = func() []int { return []int{0} }
	h := &Devices{Reads: reads}
	var buf bytes.Buffer
	c := call(&buf)
	c.Args = decoded(t, "device list", `{}`)
	out, err := h.Handle(context.Background(), c)
	if err != nil || out.Err != nil {
		t.Fatalf("%v %v", err, out.Err)
	}
	var reply map[string]any
	if err := json.Unmarshal(buf.Bytes(), &reply); err != nil {
		t.Fatalf("%v %s", err, buf.String())
	}
	rows, _ := reply["devices"].([]any)
	if reply["cmd"] != "device list" || reply["status"] != "running" || reply["live"] != 1.0 || len(rows) != 1 {
		t.Fatalf("%s", buf.String())
	}
	row, _ := rows[0].(map[string]any)
	if row["device"] != "d1" || row["age_s"] != 100.0 || row["remaining_s"] != 200.0 || row["processes"] != 1.0 || row["session"] != "s1" {
		t.Fatalf("row %v", row)
	}
	if _, has := reply["leftover"]; has {
		t.Fatalf("the leftover processes are doctor's: %s", buf.String())
	}
}

// The device of a running test is marked, so that a page that shows devices leaves it alone; one whose test is over is not.
func TestDeviceListMarksTheDeviceOfARunningTest(t *testing.T) {
	doc := func(id, state, more string) string {
		return `{"id":"` + id + `","device":"` + id + `","state":"` + state + `","prefix":"/s/dn-` + id + `aaaa/p","t_up":1000,"supervisor_pid":4242,` +
			`"supervisor_t":1099.5` + more + `}`
	}
	const test = `,"xct":"/s/xct.json"`
	reads := psReads(t, map[string]string{"d1": doc("d1", "launching", test), "d2": doc("d2", "ready", test), "d3": doc("d3", "ready", ""),
		"d4": doc("d4", "ended", test+`,"ended":1090`)})
	reads.BgFrozen = func() *lifecycle.BgPause { return nil }
	reads.HostCPUs = func() []int { return []int{0} }
	var buf bytes.Buffer
	c := call(&buf)
	c.Args = decoded(t, "device list", `{"all":true}`)
	if out, err := (&Devices{Reads: reads}).Handle(context.Background(), c); err != nil || out.Err != nil {
		t.Fatalf("%v %v", err, out.Err)
	}
	var reply struct {
		Devices []map[string]any `json:"devices"`
	}
	if err := json.Unmarshal(buf.Bytes(), &reply); err != nil {
		t.Fatalf("%v %s", err, buf.String())
	}
	got := map[string]any{}
	for _, row := range reply.Devices {
		got[deviceOf(row)] = row["test"]
	}
	if want := map[string]any{"d1": true, "d2": true, "d3": nil, "d4": nil}; !reflect.DeepEqual(got, want) {
		t.Fatalf("test: %v", got)
	}
}

// A device the kernel ended at a memory ceiling in the last day is named by the plain list, which has no row for it: its app, when,
// and what to run next, quoted for a shell. --all marks its state. An older kill, a down and another account's device are not named.
func TestDeviceListNamesADeviceEndedOutOfMemory(t *testing.T) {
	const why = `"reason":"out of memory: the kernel ended the whole device at a memory ceiling (frostline limits shows yours)"`
	doc := func(id, dev, app string, ended int, reason string) string {
		appField := ""
		if app != "" {
			name, _ := json.Marshal(app)
			appField = `"app":{"app_name":` + string(name) + `},`
		}
		return `{"id":"` + id + `","device":"` + dev + `","state":"ended",` + reason + `,` + appField + `"prefix":"/s/dn-` + id +
			`aaaa/p","t_up":1000,"ended":` + strconv.Itoa(ended) + `,"supervisor_pid":4242,"supervisor_t":1099.5}`
	}
	docs := map[string]string{
		"d1": doc("s1", "d1", "Hello $(id).app", 1090, why),
		"d2": doc("s2", "d2", "Wiki", 1095, `"reason":"down"`),
		"d3": doc("s3", "d3", "", 0, why),                                                             // no app, no end time
		"d4": doc("s4", "d4", "-rf\u001b[2J", 1080, why),                                              // a name a shell or a terminal would act on
		"d5": doc("s5", "d5", "Feed", 1070, why+`,"variant":"device+runtime.ios-27.2-24B8117-arm64"`), // on another iOS than the default one
	}
	now := time.Unix(1100, 0)
	list := func(args string, at time.Time) map[string]any {
		reads := psReads(t, docs)
		reads.BgFrozen = func() *lifecycle.BgPause { return nil }
		reads.HostCPUs = func() []int { return []int{0} }
		reads.Now = func() time.Time { return at }
		var buf bytes.Buffer
		c := call(&buf)
		c.Args = decoded(t, "device list", args)
		if out, err := (&Devices{Reads: reads}).Handle(context.Background(), c); err != nil || out.Err != nil {
			t.Fatalf("%v %v", err, out.Err)
		}
		var reply map[string]any
		if err := json.Unmarshal(buf.Bytes(), &reply); err != nil {
			t.Fatalf("%v %s", err, buf.String())
		}
		return reply
	}
	want := []any{
		map[string]any{"device": "d1", "app": "Hello $(id)", "session": "s1", "ended": 1090.0,
			"next": "frostline limits", "hint": "limits shows your memory; then start the app again", "or": []any{"frostline --device d1 up 'Hello $(id)'"}},
		map[string]any{"device": "d3", "app": nil, "session": "s3", "ended": nil,
			"next": "frostline limits", "hint": "limits shows your memory; then start the app again", "or": []any{"frostline app list"}},
		map[string]any{"device": "d4", "app": "-rf\x1b[2J", "session": "s4", "ended": 1080.0,
			"next": "frostline limits", "hint": "limits shows your memory; then start the app again", "or": []any{"frostline app list"}},
		map[string]any{"device": "d5", "app": "Feed", "session": "s5", "ended": 1070.0,
			"next": "frostline limits", "hint": "limits shows your memory; then start the app again", "or": []any{"frostline --device d5 up Feed --runtime 27.2"}},
	}
	byDevice := func(v any) []any {
		rows, _ := v.([]any)
		slices.SortFunc(rows, func(a, b any) int {
			da, _ := a.(map[string]any)["device"].(string)
			db, _ := b.(map[string]any)["device"].(string)
			return strings.Compare(da, db)
		})
		return rows
	}
	for _, args := range []string{`{}`, `{"all":true}`} {
		if got := byDevice(list(args, now)["memory_kills"]); !reflect.DeepEqual(got, want) {
			t.Fatalf("%s memory_kills %#v", args, got)
		}
	}
	// a day later d1 and d4 are old news; d3 has no end time to age, so it is still named
	if got := byDevice(list(`{}`, now.Add(memoryKillFor+time.Minute))["memory_kills"]); len(got) != 1 || deviceOf(got[0]) != "d3" {
		t.Fatalf("a day later: %#v", got)
	}
	rows, _ := list(`{"all":true}`, now)["devices"].([]any)
	marked := map[string]bool{}
	for _, r := range rows {
		if row, _ := r.(map[string]any); row["out_of_memory"] == true {
			marked[deviceOf(row)] = true
		}
	}
	if !reflect.DeepEqual(marked, map[string]bool{"d1": true, "d3": true, "d4": true, "d5": true}) {
		t.Fatalf("--all rows %v", rows)
	}
	// the human lines: the plain list with no row left, and --all with the rows marked
	kills := make([]map[string]any, 0, len(want))
	for _, k := range want {
		kill, _ := k.(map[string]any)
		kills = append(kills, kill)
	}
	plain := map[string]any{"devices": []map[string]any{}, "not_listed": "4 ended or internal (--all lists them)", "memory_kills": kills}
	wantLines := []string{
		"No devices running.", "  Next:  frostline app list", "  Hint:  up starts one of these names",
		"  4 ended or internal (--all lists them)",
		"  Out of memory: d1 (Hello $(id)) was ended by the kernel on 1970-01-01 00:18 UTC, at its memory ceiling.",
		"    Next:  frostline limits", "    Or:    frostline --device d1 up 'Hello $(id)'", "    Hint:  limits shows your memory; then start the app again",
		"  Out of memory: d3 was ended by the kernel, at its memory ceiling.",
		"    Next:  frostline limits", "    Or:    frostline app list", "    Hint:  limits shows your memory; then start the app again",
		"  Out of memory: d4 (-rf\\x1b[2J) was ended by the kernel on 1970-01-01 00:18 UTC, at its memory ceiling.",
		"    Next:  frostline limits", "    Or:    frostline app list", "    Hint:  limits shows your memory; then start the app again",
		"  Out of memory: d5 (Feed) was ended by the kernel on 1970-01-01 00:17 UTC, at its memory ceiling.",
		"    Next:  frostline limits", "    Or:    frostline --device d5 up Feed --runtime 27.2", "    Hint:  limits shows your memory; then start the app again",
	}
	if got := deviceLines(plain); strings.Join(got, "\n") != strings.Join(wantLines, "\n") {
		t.Fatalf("plain lines:\n%s", strings.Join(got, "\n"))
	}
	all := map[string]any{"devices": []map[string]any{{"device": "d1", "state": "ended", "out_of_memory": true, "app": "Hello $(id)"}}}
	if got := strings.Join(deviceLines(all), "\n"); !strings.Contains(got, "  d1      ended (out of memory)  Hello $(id)") {
		t.Fatalf("--all lines:\n%s", got)
	}
}

// #2513 r2: a device whose unit the kernel killed whole at a memory ceiling is ended by its supervisor with an out-of-memory
// reason: device list no longer shows it ready (not listed, not live) and --all shows it ended.
func TestDeviceListDropsADeviceEndedOutOfMemory(t *testing.T) {
	oom := `{"id":"s1","device":"d1","state":"ended","reason":"out of memory: the kernel ended the whole device at a memory ceiling",` +
		`"prefix":"/s/dn-aaaaaa/p","t_up":1000,"bound_end":1300,"ended":1090,"supervisor_pid":4242,"supervisor_t":1099.5}`
	list := func(args string) map[string]any {
		reads := psReads(t, map[string]string{"d1": oom})
		reads.BgFrozen = func() *lifecycle.BgPause { return nil }
		reads.HostCPUs = func() []int { return []int{0} }
		var buf bytes.Buffer
		c := call(&buf)
		c.Args = decoded(t, "device list", args)
		if out, err := (&Devices{Reads: reads}).Handle(context.Background(), c); err != nil || out.Err != nil {
			t.Fatalf("%v %v", err, out.Err)
		}
		var reply map[string]any
		if err := json.Unmarshal(buf.Bytes(), &reply); err != nil {
			t.Fatalf("%v %s", err, buf.String())
		}
		return reply
	}
	if r := list(`{}`); r["live"] != 0.0 || r["not_listed"] == nil {
		t.Fatalf("default list: %v", r)
	} else if rows, ok := r["devices"].([]any); !ok || len(rows) != 0 {
		t.Fatalf("default list: %v", r)
	}
	rows, _ := list(`{"all":true}`)["devices"].([]any)
	if len(rows) != 1 {
		t.Fatalf("--all: %v", rows)
	}
	if row, _ := rows[0].(map[string]any); row["state"] != "ended" {
		t.Fatalf("--all: %v", rows)
	}
}

// The lab 9 run of #2297: `limits` read the core's device cap as used=5 with 4 devices up. Its count is device list's live,
// which counted the runtime's own background devices; the core's cap (frostline_core._holders) and `status` count neither.
func TestDeviceListCountsOnlyTheCallersDevicesAsLive(t *testing.T) {
	rec := func(id, device string) string {
		return `{"id":"` + id + `","device":"` + device + `","state":"ready","prefix":"/s/dn-aaaaaa/p","t_up":1000,` +
			`"bound_end":1300,"supervisor_pid":4242,"supervisor_t":1099.5}`
	}
	reads := psReads(t, map[string]string{"d1": rec("s1", "d1"), "bgcache": rec("bgcache-1", "bgcache"), "bgls": rec("bgls-1", "bgls")})
	reads.BgFrozen = func() *lifecycle.BgPause { return nil }
	reads.HostCPUs = func() []int { return []int{0} }
	h := &Devices{Reads: reads}
	var buf bytes.Buffer
	c := call(&buf)
	c.Args = decoded(t, "device list", `{"all":true}`)
	if out, err := h.Handle(context.Background(), c); err != nil || out.Err != nil {
		t.Fatalf("%v %v", err, out.Err)
	}
	var reply map[string]any
	if err := json.Unmarshal(buf.Bytes(), &reply); err != nil {
		t.Fatalf("%v %s", err, buf.String())
	}
	if reply["live"] != 1.0 || reply["status"] != "running" {
		t.Fatalf("live %v status %v: %s", reply["live"], reply["status"], buf.String())
	}
	rows, _ := reply["devices"].([]any)
	internal := map[any]any{}
	for _, r := range rows {
		row, _ := r.(map[string]any)
		internal[row["device"]] = row["internal"]
	}
	if internal["d1"] != false || internal["bgcache"] != true || internal["bgls"] != true {
		t.Fatalf("internal %v", internal)
	}
}

// BUG-kit-swap-bgcache-core: after a kit swap the shared-cache work ran beside the user's device for minutes and no command
// named it. device list and doctor name it, also to an agent that lists only the devices it holds.
func TestDeviceListAndDoctorNameTheBackgroundWork(t *testing.T) {
	rec := func(id, device string) string {
		return `{"id":"` + id + `","device":"` + device + `","state":"ready","prefix":"/s/dn-aaaaaa/p","t_up":1000,` +
			`"bound_end":1300,"supervisor_pid":4242,"supervisor_t":1099.5}`
	}
	reads := psReads(t, map[string]string{"d1": rec("s1", "d1"), "bgcache": rec("bgcache-1", "bgcache")})
	reads.BgFrozen = func() *lifecycle.BgPause { return nil }
	reads.HostCPUs = func() []int { return []int{0} }
	h := &Devices{Reads: reads}
	var buf bytes.Buffer
	c := call(&buf)
	c.Args = decoded(t, "device list", `{}`)
	if out, err := h.Handle(context.Background(), c); err != nil || out.Err != nil {
		t.Fatalf("%v %v", err, out.Err)
	}
	var reply map[string]any
	if err := json.Unmarshal(buf.Bytes(), &reply); err != nil {
		t.Fatalf("%v %s", err, buf.String())
	}
	bg, _ := reply["background"].([]any)
	if len(bg) != 1 || reply["live"] != 1.0 {
		t.Fatalf("background %v live %v: %s", reply["background"], reply["live"], buf.String())
	}
	row, _ := bg[0].(map[string]any)
	if row["device"] != "bgcache" || row["what"] != "shared-cache work" || row["session"] != "bgcache-1" || row["age_s"] != 100.0 {
		t.Fatalf("row %v", row)
	}
	lines := strings.Join(deviceLines(map[string]any{"devices": []map[string]any{}, "background": []map[string]any{row}}), "\n")
	if !strings.HasPrefix(lines, "No devices running.\n  Next:  frostline app list\n") || !strings.Contains(lines, "Background: shared-cache work, up 1m 40s (it uses CPU") {
		t.Fatalf("human: %q", lines)
	}
	res := map[string]any{"status": "ok"}
	(&Doctor{Reads: reads}).addBackground(context.Background(), res)
	checks, _ := res["checks"].([]any)
	check, _ := checks[0].(map[string]any)
	saw, _ := check["saw"].(string)
	if check["name"] != "background work" || check["status"] != "ok" || !strings.Contains(saw, "shared-cache work (bgcache)") ||
		res["background"] == nil || res["status"] != "ok" {
		t.Fatalf("doctor %v", res)
	}
	quiet := psReads(t, map[string]string{"d1": rec("s1", "d1")})
	res = map[string]any{}
	(&Doctor{Reads: quiet}).addBackground(context.Background(), res)
	checks, _ = res["checks"].([]any)
	if check, _ = checks[0].(map[string]any); check["saw"] != "none" || res["background"] != nil {
		t.Fatalf("no background work: %v", res)
	}
}

func mustLive(t *testing.T, h *Ps) []*stored {
	t.Helper()
	all, err := h.load(context.Background())
	if err != nil || len(all) != 1 || !all[0].alive {
		t.Fatalf("load %v %+v", err, all)
	}
	return all
}

func mustProcs(t *testing.T, h *Ps) []lifecycle.DeviceProc {
	t.Helper()
	p, err := h.Procs(context.Background(), lifecycle.ProcScope{})
	if err != nil {
		t.Fatal(err)
	}
	return p
}

// device list on an empty box says the selected device's last launch failed, unless it was orphaned or ended cleanly
// (test_ps.test_ps_distinguishes_empty_launch_failure_and_inspection_timeout, moved from Python).
func TestPsEmptyBoxReportsALaunchFailure(t *testing.T) {
	for _, tc := range []struct {
		name, doc string
		want      string
	}{
		{"failed", `{"id":"f1","state":"failed"}`, "launch-failed"},
		{"exited before ui", `{"id":"f1","state":"ready","app_exited_before_ui":true,"supervisor_pid":0,"t_up":1099}`, "launch-failed"},
		{"exited before ui, as the supervisor writes it", `{"id":"f1","state":"ready","app_exited_before_ui":950.5,"supervisor_pid":0,"t_up":1099}`, "launch-failed"},
		{"ended", `{"id":"f1","state":"ended","app_exited_before_ui":true}`, "empty"},
		{"orphaned", `{"id":"f1","state":"launching","app_exited_before_ui":true,"supervisor_pid":4343,"supervisor_t":10}`, "empty"},
	} {
		var out bytes.Buffer
		reads := psReads(t, map[string]string{"@solo": tc.doc})
		reads.BgFrozen = func() *lifecycle.BgPause { return nil }
		reads.HostCPUs = func() []int { return []int{0} }
		h := &Devices{Reads: reads}
		h.Procs = func(context.Context, lifecycle.ProcScope) ([]lifecycle.DeviceProc, error) { return nil, nil }
		c := call(&out)
		c.Args = decoded(t, "device list", `{}`)
		if _, err := h.Handle(context.Background(), c); err != nil {
			t.Fatalf("%s: %v", tc.name, err)
		}
		var reply map[string]any
		if err := json.Unmarshal(out.Bytes(), &reply); err != nil || reply["status"] != tc.want {
			t.Fatalf("%s: %v %s", tc.name, err, out.String())
		}
	}
}

func TestTypeLines(t *testing.T) {
	types := []lifecycle.DeviceType{{ID: "iphone-17", Default: true, Points: []int{402, 874}, Pixels: []int{1206, 2622}, Scale: 3,
		Covers: []string{"iPhone 17"}, RequiresRuntime: json.RawMessage(`"27.1"`), Unmeasured: json.RawMessage(`["ppi"]`)}}
	got := typeLines(types)
	want := "  iphone-17  402x874 pt (1206x2622 @3x) (default) [iOS 27.1+] [provisional: 1 values unmeasured]  iPhone 17"
	if len(got) != 2 || got[0] != "Device types (frostline up APP --device-type ID):" || got[1] != want {
		t.Fatalf("%q", got)
	}
	types[0].Posture = json.RawMessage(`"open"`) // a type that folds: no iOS is enough for it yet
	if got = typeLines(types); !strings.Contains(got[1], "(default) [does not start yet] [provisional") || strings.Contains(got[1], "27.1") {
		t.Fatalf("%q", got)
	}
}

// `app list` shows what `up` replays and `device list` shows a label beside the device (test_dj_launch_recipe and test_device_labels,
// moved from Python with frostline_human.r_apps and r_devices).
func TestHumanLinesShowReplayAndLabel(t *testing.T) {
	app := lifecycle.App{Name: "DJ", Version: str1("1.0"), BundleID: str1("com.demoapp.dev"),
		Launch: json.RawMessage(`{"recipe":{"variant":"indiummetal","minutes":60,"timezone":"America/New_York","at":1}}`)}
	if got := appsLines([]lifecycle.App{app})[0]; !strings.Contains(got, "up replays: --variant indiummetal --minutes 60 --timezone America/New_York") {
		t.Fatalf("apps line %q", got)
	}
	res := map[string]any{"devices": []map[string]any{{"device": "alice", "label": "DJ lane", "state": "ready", "app": "Hello.app"}}}
	if got := deviceLines(res); len(got) != 2 || got[1] != "  alice (DJ lane)  ready  Hello" {
		t.Fatalf("device lines %q", got)
	}
}

// A device (or a dead prefix) with more than 40 processes is counted whole: `stats` and `down --wait` read these pids
// (REVIEW-1782 N3).
func TestPsPidsAreNotCapped(t *testing.T) {
	live := `{"id":"s1","device":"d1","state":"ready","prefix":"/s/dn-aaaaaa/p","t_up":1000,"bound_end":1300,"supervisor_pid":4242,"supervisor_t":1099.5}`
	h := &Ps{Reads: psReads(t, map[string]string{"d1": live})}
	var procs []lifecycle.DeviceProc
	for pid := 1; pid <= 120; pid++ {
		procs = append(procs, lifecycle.DeviceProc{PID: pid, Comm: "mldr", Folder: "/s/dn-aaaaaa/p"},
			lifecycle.DeviceProc{PID: 1000 + pid, Comm: "mldr", Folder: "/s/dn-bbbbbb/p"})
	}
	row, left := h.table(mustLive(t, h), procs, 1100)
	if got, _ := row[0]["pids"].([]int); len(got) != 120 || row[0]["processes"] != 120 {
		t.Fatalf("device pids %d, processes %v", len(got), row[0]["processes"])
	}
	if got, _ := left[0]["pids"].([]int); len(got) != 120 || left[0]["count"] != 120 {
		t.Fatalf("leftover pids %d, count %v", len(got), left[0]["count"])
	}
}

// p-cli-polish: device list was rows with no header, an unexplained 402x874 and the bundle's .app suffix. It is now a
// table with a header row, aligned columns, the app's name and the device type's name.
func TestDeviceListIsAnAlignedTable(t *testing.T) {
	iphone := status.DeviceType{Name: "iPhone 17", Points: status.Points{402, 874}}
	res := map[string]any{"devices": []map[string]any{
		{"device": "alice", "label": "DJ lane", "state": "ready", "app": "Hello.app", "device_type": iphone},
		{"device": "sim-2", "state": "booting", "app": "Settings", "device_type": status.DeviceType{Points: status.Points{402, 874}}},
		{"device": "sim-3", "state": "ready", "app": "Hello.app", "device_type": iphone, "runtime": "99.0"},
	}, "not_listed": "1 ended or internal (--all lists them)"}
	want := []string{
		"  DEVICE           STATE    APP       SCREEN",
		"  alice (DJ lane)  ready    Hello     iPhone 17 (402x874 pt)",
		"  sim-2            booting  Settings  402x874 pt",
		"  sim-3            ready    Hello     iPhone 17 (402x874 pt), iOS 99.0",
		"  1 ended or internal (--all lists them)",
	}
	if got := deviceLines(res); strings.Join(got, "\n") != strings.Join(want, "\n") {
		t.Fatalf("got:\n%s\nwant:\n%s", strings.Join(got, "\n"), strings.Join(want, "\n"))
	}
	bg := map[string]any{"device": "bgcache", "what": "shared-cache work", "age_s": 100.0}
	if got := deviceLines(map[string]any{"devices": []map[string]any{}, "background": []map[string]any{bg}}); got[len(got)-1] !=
		"  Background: shared-cache work, up 1m 40s (it uses CPU beside your devices until it ends by itself)" {
		t.Fatalf("background: %q", got)
	}
}

// deviceOf is the device a reply row names, "" when it is not a row
func deviceOf(row any) string {
	m, _ := row.(map[string]any)
	d, _ := m["device"].(string)
	return d
}

// A device `device pause` stopped carries the paused mark in its `device list` row, with the call that resumes it, and its human
// line says so. A running device has none, and an ended one is never asked about.
func TestDeviceListMarksAPausedDevice(t *testing.T) {
	t.Parallel()
	paused := `{"id":"s1","device":"d1","state":"ready","prefix":"/s/dn-aaaaaa/p","t_up":1000,"bound_end":1300,"supervisor_pid":4242,"supervisor_t":1099.5}`
	running := `{"id":"s2","device":"d2","state":"ready","prefix":"/s/dn-bbbbbb/p","t_up":1000,"bound_end":1300,"supervisor_pid":4242,"supervisor_t":1099.5}`
	ended := `{"id":"s3","device":"d3","state":"ended","prefix":"/s/dn-cccccc/p","t_up":900,"t_end":950}`
	reads := psReads(t, map[string]string{"d1": paused, "d2": running, "d3": ended})
	reads.BgFrozen = func() *lifecycle.BgPause { return nil }
	reads.HostCPUs = func() []int { return []int{0} }
	var mu sync.Mutex
	var asked []string
	reads.Paused = func(_ context.Context, device string) bool {
		mu.Lock()
		defer mu.Unlock()
		asked = append(asked, device)
		return device == "d1"
	}
	h := &Devices{Reads: reads}
	var buf bytes.Buffer
	c := call(&buf)
	c.Args = decoded(t, "device list", `{"all":true}`)
	if out, err := h.Handle(t.Context(), c); err != nil || out.Err != nil {
		t.Fatalf("%v %v", err, out.Err)
	}
	var reply struct {
		Devices []map[string]any `json:"devices"`
	}
	if err := json.Unmarshal(buf.Bytes(), &reply); err != nil {
		t.Fatalf("%v %s", err, buf.String())
	}
	marks := map[string]any{}
	for _, row := range reply.Devices {
		if d, ok := row["device"].(string); ok {
			marks[d] = row["paused"]
		}
	}
	mark, _ := marks["d1"].(map[string]any)
	if mark["next"] != "frostline --device d1 device resume" || mark["why"] == nil || marks["d2"] != nil || marks["d3"] != nil {
		t.Fatalf("marks %v\n%s", marks, buf.String())
	}
	slices.Sort(asked)
	if !slices.Equal(asked, []string{"d1", "d2"}) {
		t.Fatalf("asked %v: an ended device is never asked", asked)
	}
	lines := strings.Join(deviceLines(map[string]any{"devices": []map[string]any{
		{"device": "d1", "state": "ready", "app": "A.app", "paused": pausedMark("d1")},
		{"device": "bgcache", "state": "ready", "paused": map[string]any{"why": "an app is starting", "until": nil}},
	}}), "\n")
	if !strings.Contains(lines, "ready (paused)") || strings.Count(lines, "(paused)") != 1 {
		t.Fatalf("%s", lines)
	}
}

// A device `device lock` holds is marked locked in its `device list` row and its human line; a paused device carries only the
// paused mark (its lock is not asked), and an ended one is never asked.
func TestDeviceListMarksALockedDevice(t *testing.T) {
	t.Parallel()
	rec := func(id, device, state string) string {
		return `{"id":"` + id + `","device":"` + device + `","state":"` + state + `","prefix":"/s/dn-aaaaaa/p","t_up":1000,` +
			`"bound_end":1300,"supervisor_pid":4242,"supervisor_t":1099.5}`
	}
	reads := psReads(t, map[string]string{"d1": rec("s1", "d1", "ready"), "d2": rec("s2", "d2", "ready"), "d3": rec("s3", "d3", "ended"),
		"d4": rec("s4", "d4", "ready")})
	reads.BgFrozen = func() *lifecycle.BgPause { return nil }
	reads.HostCPUs = func() []int { return []int{0} }
	reads.Paused = func(_ context.Context, device string) bool { return device == "d4" }
	var mu sync.Mutex
	var asked []string
	reads.Locked = func(_ context.Context, device string) bool {
		mu.Lock()
		defer mu.Unlock()
		asked = append(asked, device)
		return device == "d1" || device == "d4"
	}
	var buf bytes.Buffer
	c := call(&buf)
	c.Args = decoded(t, "device list", `{"all":true}`)
	if out, err := (&Devices{Reads: reads}).Handle(t.Context(), c); err != nil || out.Err != nil {
		t.Fatalf("%v %v", err, out.Err)
	}
	var reply struct {
		Devices []map[string]any `json:"devices"`
	}
	if err := json.Unmarshal(buf.Bytes(), &reply); err != nil {
		t.Fatalf("%v %s", err, buf.String())
	}
	locked := map[string]bool{}
	for _, row := range reply.Devices {
		d, _ := row["device"].(string)
		locked[d] = row["locked"] == true
	}
	slices.Sort(asked)
	if !locked["d1"] || locked["d2"] || locked["d3"] || locked["d4"] || !slices.Equal(asked, []string{"d1", "d2"}) {
		t.Fatalf("locked %v, asked %v\n%s", locked, asked, buf.String())
	}
	lines := strings.Join(deviceLines(map[string]any{"devices": []map[string]any{{"device": "d1", "state": "ready", "app": "A.app", "locked": true}}}), "\n")
	if !strings.Contains(lines, "ready (locked)") {
		t.Fatalf("%s", lines)
	}
}

// A device whose display stands is stalled in its `device list` row, as status says it, and not ready; a paused one, whose display stands
// with everything else, an ended one and one whose app has ended are never asked.
func TestDeviceListSaysThatADisplayStands(t *testing.T) {
	t.Parallel()
	rec := func(id, device, state string) string {
		return `{"id":"` + id + `","device":"` + device + `","state":"` + state + `","prefix":"/s/dn-aaaaaa/p","t_up":1000,` +
			`"bound_end":1300,"supervisor_pid":4242,"supervisor_t":1099.5}`
	}
	reads := psReads(t, map[string]string{"d1": rec("s1", "d1", "ready"), "d2": rec("s2", "d2", "ready"), "d3": rec("s3", "d3", "ended"),
		"d4": rec("s4", "d4", "ready"),
		"d5": strings.Replace(rec("s5", "d5", "ready"), "{", `{"app_exit":{"pid":41,"exit_signal":"SIGTRAP"},`, 1)})
	reads.BgFrozen = func() *lifecycle.BgPause { return nil }
	reads.HostCPUs = func() []int { return []int{0} }
	reads.Paused = func(_ context.Context, device string) bool { return device == "d4" }
	var mu sync.Mutex
	var asked []string
	reads.DisplayHeld = func(_ context.Context, device string) bool {
		mu.Lock()
		defer mu.Unlock()
		asked = append(asked, device)
		return device != "d2"
	}
	var buf bytes.Buffer
	c := call(&buf)
	c.Args = decoded(t, "device list", `{"all":true}`)
	if out, err := (&Devices{Reads: reads}).Handle(t.Context(), c); err != nil || out.Err != nil {
		t.Fatalf("%v %v", err, out.Err)
	}
	var reply struct {
		Devices []map[string]any `json:"devices"`
	}
	if err := json.Unmarshal(buf.Bytes(), &reply); err != nil {
		t.Fatalf("%v %s", err, buf.String())
	}
	states := map[string]any{}
	for _, row := range reply.Devices {
		d, _ := row["device"].(string)
		states[d] = row["state"]
	}
	slices.Sort(asked)
	if states["d1"] != "stalled" || states["d2"] != "ready" || states["d3"] != "ended" || states["d4"] != "ready" || states["d5"] != "app-exited" || !slices.Equal(asked, []string{"d1", "d2"}) {
		t.Fatalf("states %v, asked %v\n%s", states, asked, buf.String())
	}
}

// A warm-pool refill's standby is marked on its row from its first state (booting, launching), not only once it reads standby: an
// idle wait that leaves standbys out of its count read a booting refill as a live device (canary-lite script-paths, lab). A claimed
// standby is a launch again and a plain device is no standby; `live` still counts all three.
func TestDeviceListMarksAnUnclaimedStandbyInEveryLiveState(t *testing.T) {
	rec := func(id, device, state, extra string) string {
		return `{"id":"` + id + `","device":"` + device + `","state":"` + state + `","prefix":"/s/dn-aaaaaa/p","t_up":1000,` +
			`"bound_end":1300,"supervisor_pid":4242,"supervisor_t":1099.5` + extra + `}`
	}
	reads := psReads(t, map[string]string{
		"p1": rec("pool-1", "p1", "booting", `,"standby":{"pool":"default"},"_pool":{"name":"default"}`),
		"p2": rec("pool-2", "p2", "launching", `,"standby":{"idle_s":600}`),
		"p3": rec("pool-3", "p3", "standby", `,"standby":{"claimed_at":0}`),
		"c1": rec("pool-4", "c1", "ready", `,"standby":{"claimed_at":1050,"claim_bundle_id":"com.example.app"}`),
		"d1": rec("s1", "d1", "booting", ""),
	})
	reads.BgFrozen = func() *lifecycle.BgPause { return nil }
	reads.HostCPUs = func() []int { return []int{0} }
	h := &Devices{Reads: reads}
	var buf bytes.Buffer
	c := call(&buf)
	c.Args = decoded(t, "device list", `{}`)
	if out, err := h.Handle(context.Background(), c); err != nil || out.Err != nil {
		t.Fatalf("%v %v", err, out.Err)
	}
	var reply map[string]any
	if err := json.Unmarshal(buf.Bytes(), &reply); err != nil {
		t.Fatalf("%v %s", err, buf.String())
	}
	if reply["live"] != 5.0 {
		t.Fatalf("live %v: %s", reply["live"], buf.String())
	}
	marks := map[any]any{}
	rows, _ := reply["devices"].([]any)
	for _, r := range rows {
		row, _ := r.(map[string]any)
		v, has := row["standby"]
		marks[row["device"]] = has
		if has && v != true {
			t.Fatalf("standby %v on %v", v, row["device"])
		}
	}
	want := map[any]any{"p1": true, "p2": true, "p3": true, "c1": false, "d1": false}
	if fmt.Sprint(marks) != fmt.Sprint(want) {
		t.Fatalf("standby marks %v, want %v", marks, want)
	}
}

// `_ps` marks an unclaimed warm-pool standby's row by the same rule as the device list, from its first state, so the background read
// can leave it out of its count of devices up (#3015: `wait --for quiet` read a refill standby as "1 device(s) up"). A claimed standby
// is the user's device again and a plain device is no standby.
func TestPsTableMarksAnUnclaimedStandbyInEveryLiveState(t *testing.T) {
	rec := func(id, device, state, extra string) string {
		return `{"id":"` + id + `","device":"` + device + `","state":"` + state + `","prefix":"/s/dn-` + device + `/p","t_up":1000,` +
			`"bound_end":1300,"supervisor_pid":4242,"supervisor_t":1099.5` + extra + `}`
	}
	h := &Ps{Reads: psReads(t, map[string]string{
		"p1": rec("pool-1", "p1", "launching", `,"standby":{"pool":"default"},"_pool":{"name":"default"}`),
		"p2": rec("pool-2", "p2", "standby", `,"standby":{"claimed_at":0}`),
		"c1": rec("pool-3", "c1", "ready", `,"standby":{"claimed_at":1050,"claim_bundle_id":"com.example.app"}`),
		"d1": rec("s1", "d1", "ready", ""),
	})}
	all, err := h.load(context.Background())
	if err != nil || len(all) != 4 {
		t.Fatalf("load %v %d", err, len(all))
	}
	rows, _ := h.table(all, nil, 1100)
	marks := map[any]any{}
	for _, row := range rows {
		marks[row["device"]] = row["standby"]
	}
	want := map[any]any{"p1": true, "p2": true, "c1": nil, "d1": nil}
	if fmt.Sprint(marks) != fmt.Sprint(want) {
		t.Fatalf("standby marks %v, want %v", marks, want)
	}
}
