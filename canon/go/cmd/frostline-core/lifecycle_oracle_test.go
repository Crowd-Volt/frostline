package main

import (
	"bytes"
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"reflect"
	"slices"
	"strconv"
	"strings"
	"testing"
	"time"

	"frostline/adapters/hostfacts"
	"frostline/api/wire"
	"frostline/domain/lifecycle"
	"frostline/domain/principal"
	"frostline/domain/status"
	"frostline/ports"
	"frostline/service"
	lifecycleverbs "frostline/service/verbs/lifecycle"
)

// The oracle files in service/verbs/lifecycle/testdata are the replies of the Python functions this PR deleted
// (host_reads.apps, devices and ps, frostline_devices.list_types, frostline_ps.table), captured once on these fixture inputs.
// Every key of an oracle reply must come back with the same value. The keys the Go replies add are listed in extras.
const lifecycleOracleDir = "../../service/verbs/lifecycle/testdata"

// extras are the keys a Go reply carries beyond the Python one: the envelope (cmd, ms) and the pids and prefix a ps row now
// names, which `down` and `stats` read.
var lifecycleExtras = map[string]bool{"cmd": true, "ms": true, "pids": true, "prefix": true,
	// what `device list` carries of what `ps` told of each live device (the devices oracle is `devices`, from before the merge)
	"age_s": true, "remaining_s": true, "supervisor_pid": true, "processes": true, "forwards": true, "status": true, "next": true, "hint": true, "launch_failure": true,
	// the runtime's own work that is up (bgcache), which no Python reply named (BUG-kit-swap-bgcache-core)
	"background": true}

func loadLifecycleOracle(t *testing.T, name string, into any) {
	t.Helper()
	raw, err := os.ReadFile(filepath.Join(lifecycleOracleDir, name)) //nolint:gosec // a fixture of this package
	if err != nil {
		t.Fatal(err)
	}
	if err := json.Unmarshal(raw, into); err != nil {
		t.Fatal(err)
	}
}

// same reports the first difference between an oracle value and a Go reply value, ignoring the extras of the reply.
func sameJSON(path string, want, got any) string {
	switch w := want.(type) {
	case map[string]any:
		g, ok := got.(map[string]any)
		if !ok {
			return path + ": not an object"
		}
		for k, v := range w {
			if d := sameJSON(path+"."+k, v, g[k]); d != "" {
				return d
			}
		}
		for k := range g {
			if _, in := w[k]; !in && !lifecycleExtras[k] {
				return path + "." + k + ": a key the oracle does not have"
			}
		}
	case []any:
		g, ok := got.([]any)
		if !ok || len(g) != len(w) {
			return path + ": list length differs"
		}
		for i := range w {
			if d := sameJSON(path+"["+strconv.Itoa(i)+"]", w[i], g[i]); d != "" {
				return d
			}
		}
	default:
		if !reflect.DeepEqual(want, got) {
			return path + ": want " + marshalJSON(want) + " got " + marshalJSON(got)
		}
	}
	return ""
}

func marshalJSON(v any) string { b, _ := json.Marshal(v); return string(b) }

func runLifecycleVerb(t *testing.T, h service.Handler, c *service.Request) map[string]any {
	t.Helper()
	var out bytes.Buffer
	c.Stdout, c.Output = &out, wire.OutputJSON
	if _, err := h(context.Background(), c); err != nil {
		t.Fatalf("%v", err)
	}
	var reply map[string]any
	if err := json.Unmarshal(out.Bytes(), &reply); err != nil {
		t.Fatalf("%v: %q", err, out.String())
	}
	return reply
}

func fixtureReads(t *testing.T, sessions map[string]json.RawMessage, now float64, alive []int) lifecycleverbs.Reads {
	t.Helper()
	state, kit := filepath.Join(lifecycleOracleDir, "state"), filepath.Join(lifecycleOracleDir, "kit")
	at := time.Unix(int64(now), 0)
	return lifecycleverbs.Reads{
		Sessions: func(context.Context) (map[string]json.RawMessage, error) { return sessions, nil },
		Judge: func() service.Judge {
			return service.Judge{Runs: func(pid int, _ uint64) bool { return slices.Contains(alive, pid) }, Now: at}
		},
		Profiles: func() ([]status.Profile, error) { return hostfacts.ReadProfiles(kit) },
		Types:    func() ([]lifecycle.DeviceType, error) { return hostfacts.ReadDeviceTypes(kit) },
		Apps: func() ([]lifecycle.App, error) {
			return hostfacts.ReadApps(context.Background(), fixtureApps{}, state)
		},
		AppsDir: filepath.Join(state, "apps"), Now: func() time.Time { return at },
		HostCPUs: func() []int { return []int{0, 1, 2, 5} },
		Forwards: func(string) []lifecycle.Forward { return nil },
	}
}

func TestAppsMatchPythonOracle(t *testing.T) {
	var cases map[string]any
	loadLifecycleOracle(t, "apps_oracle.json", &cases)
	for name := range map[string]string{"single": ""} {
		h := &lifecycleverbs.Apps{Reads: fixtureReads(t, nil, 1100, nil)}
		c := &service.Request{}
		got := runLifecycleVerb(t, h.Handle, c)
		// the oracle ran with the fixture folder relative to the generator's working directory
		raw := strings.ReplaceAll(marshalJSON(cases[name]), "../../go/service/verbs/lifecycle/testdata/", lifecycleOracleDir+"/")
		var want any
		if err := json.Unmarshal([]byte(raw), &want); err != nil {
			t.Fatal(err)
		}
		if d := sameJSON("apps["+name+"]", want, got); d != "" {
			t.Error(d)
		}
	}
}

func TestDeviceTypesMatchPythonOracle(t *testing.T) {
	var want any
	loadLifecycleOracle(t, "types_oracle.json", &want)
	h := &lifecycleverbs.Devices{Reads: fixtureReads(t, nil, 1100, nil)}
	c := &service.Request{Caller: service.Caller{Principal: principal.Principal{}}, Args: devicesArgs(t, "device types", `{}`)}
	if d := sameJSON("types", want, runLifecycleVerb(t, h.ListTypes, c)); d != "" {
		t.Error(d)
	}
}

// Differences from Python that the oracle cannot show and the reason for each:
//   - device_type is resolved from the session record and the kit's profiles only. Python also reads result.json and
//     display.present of the run, which the guest writes: the status route already refuses them (domain/status), and a
//     forged value could only mislabel a row.
//   - live counts the caller's devices only. Python counted the internal bgcache too (the recorded cases' 2 is now 1), and
//     `limits` set that count against the core's device cap, which counts no internal device (lab 9, #2297).
//   - a session that records no app has app null, as ps answers. Python named one app for it, the fixture app of the
//     days when the runner launched only that one.
func TestDevicesMatchPythonOracle(t *testing.T) {
	var o struct {
		Sessions map[string]json.RawMessage `json:"sessions"`
		Cases    map[string]any             `json:"cases"`
		Alive    []int                      `json:"alive_pids"`
		Now      float64                    `json:"now"`
	}
	loadLifecycleOracle(t, "devices_oracle.json", &o)
	for name, all := range map[string]bool{"default": false, "all": true, "all_launching": true} {
		reads := fixtureReads(t, o.Sessions, o.Now, o.Alive)
		reads.BgFrozen = func() *lifecycle.BgPause { return &lifecycle.BgPause{HoldUntil: 1700000000} }
		if name == "all_launching" {
			reads.BgFrozen = func() *lifecycle.BgPause { return &lifecycle.BgPause{Launching: true} }
		}
		h := &lifecycleverbs.Devices{Reads: reads}
		c := &service.Request{Caller: service.Caller{Principal: principal.Principal{}}, Args: devicesArgs(t, "device list", `{"all":`+strconv.FormatBool(all)+`}`)}
		if d := sameJSON("devices["+name+"]", o.Cases[name], runLifecycleVerb(t, h.Handle, c)); d != "" {
			t.Error(d)
		}
	}
}

func TestPsMatchesPythonOracle(t *testing.T) {
	var o struct {
		Cases map[string]any   `json:"cases"`
		Rows  []map[string]any `json:"rows"`
		Procs []struct {
			Prefix *string  `json:"prefix"`
			AgeS   *float64 `json:"age_s"`
			Comm   string   `json:"comm"`
			PID    int      `json:"pid"`
		} `json:"procs"`
		Now float64 `json:"now"`
	}
	loadLifecycleOracle(t, "ps_oracle.json", &o)
	procs := make([]lifecycle.DeviceProc, 0, len(o.Procs))
	for _, p := range o.Procs {
		dp := lifecycle.DeviceProc{PID: p.PID, Comm: p.Comm, AgeS: p.AgeS}
		if p.Prefix != nil {
			dp.Folder = *p.Prefix
		}
		procs = append(procs, dp)
	}
	for _, tc := range []struct {
		name  string
		next  string // the command after it, where Python wrote a sentence with commands in it
		hint  string
		rows  []int
		procs []lifecycle.DeviceProc
	}{
		{"leftover", "frostline doctor", "by its exact PID (7, 8, 9)", []int{0, 1}, procs},
		{"empty", "", "", nil, nil},
		{"clean_live", "", "`down` with a device's name stops it", []int{1}, procs[:1]},
	} {
		docs := map[string]json.RawMessage{}
		var alive []int
		for _, i := range tc.rows {
			r := o.Rows[i]
			doc := map[string]any{"id": r["session"], "device": r["device"], "state": r["state"], "supervisor_pid": r["supervisor_pid"],
				"supervisor_t": o.Now - 1, "t_up": r["t_up"], "bound_end": r["bound_end"]}
			if r["prefix"] != nil {
				doc["prefix"] = r["prefix"]
			}
			if r["app"] != nil {
				doc["app"] = map[string]any{"app_name": r["app"]}
			}
			device, _ := r["device"].(string)
			pid, _ := r["supervisor_pid"].(float64)
			docs[device] = json.RawMessage(marshalJSON(doc))
			alive = append(alive, int(pid))
		}
		reads := fixtureReads(t, docs, o.Now, alive)
		reads.Procs = func(context.Context, lifecycle.ProcScope) ([]lifecycle.DeviceProc, error) { return tc.procs, nil }
		h := &lifecycleverbs.Ps{Reads: reads}
		c := &service.Request{Caller: service.Caller{Principal: principal.Principal{}}}
		want, _ := o.Cases[tc.name].(map[string]any)
		got := runLifecycleVerb(t, h.Handle, c)
		if tc.hint != "" {
			delete(want, "next")
			next, _ := got["next"].(string)
			if hint, _ := got["hint"].(string); next != tc.next || !strings.Contains(hint, tc.hint) {
				t.Errorf("ps[%s]: next %q, hint %q", tc.name, next, hint)
			}
		}
		if d := sameJSON("ps["+tc.name+"]", want, got); d != "" {
			t.Error(d)
		}
	}
}

// A ps whose process query runs past its deadline fails as frostline_core's Fail("timeout") did: exit 5, a JSON refusal with
// the phase and the next step, and the wire error code deadline. An unreadable process table is Fail("internal"): exit 22.
func TestPsFailureShape(t *testing.T) {
	for _, tc := range []struct {
		err   error
		code  wire.Code
		class string
		next  string
		exit  int
	}{
		{lifecycle.ErrProcDeadline, wire.CodeDeadline, "timeout", "frostline doctor", 5},
		{os.ErrPermission, wire.CodeDeviceFailure, "internal", "frostline doctor", 22},
	} {
		reads := fixtureReads(t, map[string]json.RawMessage{}, 1100, nil)
		reads.Procs = func(context.Context, lifecycle.ProcScope) ([]lifecycle.DeviceProc, error) { return nil, tc.err }
		var out bytes.Buffer
		c := &service.Request{Caller: service.Caller{Principal: principal.Principal{}}, Stdout: &out, Output: wire.OutputJSON}
		o, _ := (&lifecycleverbs.Ps{Reads: reads}).Handle(context.Background(), c)
		var body map[string]any
		if o.Err == nil || o.Code != tc.exit || o.Err.Code != tc.code || json.Unmarshal(out.Bytes(), &body) != nil ||
			body["ok"] != false || body["error"] != tc.class || body["phase"] != "process-inspection" || body["next"] != tc.next || body["cmd"] != "_ps" {
			t.Fatalf("exit %d err %+v body %s", o.Code, o.Err, out.String())
		}
	}
}

func devicesArgs(t *testing.T, verb, raw string) service.Args {
	t.Helper()
	args, err := service.NativeDecoders(catalog())[verb](json.RawMessage(raw))
	if err != nil {
		t.Fatal(err)
	}
	return args
}

// fixtureApps is the registry's records for the fixture state: Wikipedia was added by amelia, with a launch recipe she stored.
// (They were Wikipedia.added.json and Wikipedia.launch.json beside the app, before the records were rows of the store.)
type fixtureApps struct{ ports.AppBook }

func (fixtureApps) AppLaunchesSince(context.Context) (time.Time, error) { return time.Time{}, nil }

func (fixtureApps) AppRecords(context.Context) (map[string]ports.AppRecord, error) {
	by := "amelia"
	return map[string]ports.AppRecord{"Wikipedia": {Entry: "Wikipedia", AddedBy: &by,
		Launch: []byte(`{"recipe": {"variant": "lean", "minutes": 5, "_owner": "amelia"}}`)}}, nil
}
