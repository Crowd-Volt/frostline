package main

import (
	"bytes"
	"encoding/json"
	"maps"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"slices"
	"testing"

	"frostline/domain/status"
)

// statusPending are the keys the real status reports from guest evidence, box resources or host readers this package does not
// port yet (or that #1472/#1568 retire). A Python key outside both this list and the Go answer fails the test: a new
// status field must be ported or listed here on purpose.
var statusPending = []string{
	"config", "forwards", "forwards_ended", "forwards_note", "runtime_base", "runtime_base_in_use",
	"url_schemes", "fixture_routes", "shared_cache", "background", "orphaned_raw", "progress", "app_pid", "app_alive",
	"app_cpus", "frame_rate", "frame_budget", "app_gone", "app_exit", "server_died", "next", "exec_host", "dev",
}

type statusOracleCase struct {
	Session map[string]any `json:"session"`
	Device  string         `json:"device"`
	Boot    string         `json:"boot"`
	Now     float64        `json:"now"`
	Matches bool           `json:"matches"`
	Running bool           `json:"running"`
}

func statusKitProfiles(t *testing.T) []status.Profile {
	t.Helper()
	paths, err := filepath.Glob(filepath.Join("..", "..", "..", "stack", "devices", "*.json"))
	if err != nil || len(paths) == 0 {
		t.Fatalf("kit device profiles: %v", err)
	}
	var out []status.Profile
	for _, p := range paths {
		raw, err := os.ReadFile(p) //nolint:gosec // the kit's own profiles
		if err != nil {
			t.Fatal(err)
		}
		if prof, ok := status.ParseProfile(raw); ok {
			out = append(out, prof)
		}
	}
	status.SortProfiles(out)
	return out
}

func runStatusOracle(t *testing.T, cases []statusOracleCase) []map[string]json.RawMessage {
	t.Helper()
	if _, err := exec.LookPath("python3"); err != nil {
		t.Skip("no python3")
	}
	in, err := json.Marshal(cases)
	if err != nil {
		t.Fatal(err)
	}
	cmd := exec.CommandContext( //nolint:gosec // the kit's own oracle script and tools folder
		t.Context(), "python3", "-I", filepath.Join("testdata", "status_oracle.py"),
		filepath.Join("..", "..", "..", "stack", "tools"))
	cmd.Stdin = bytes.NewReader(in)
	cmd.Env = append(os.Environ(), "TMPDIR="+t.TempDir())
	var stderr bytes.Buffer
	cmd.Stderr = &stderr
	raw, err := cmd.Output()
	if err != nil {
		t.Fatalf("oracle: %v\n%s", err, stderr.String())
	}
	var out []map[string]json.RawMessage
	if err := json.Unmarshal(raw, &out); err != nil || len(out) != len(cases) {
		t.Fatalf("oracle output: %v (%d results)", err, len(out))
	}
	return out
}

func statusNormalized(t *testing.T, raw json.RawMessage) any {
	t.Helper()
	var v any
	if err := json.Unmarshal(raw, &v); err != nil {
		t.Fatalf("%s: %v", raw, err)
	}
	return v
}

// The native answer matches the real Python status, key for key, on every host fact it reports.
func TestStatusMatchesThePythonCommandOnHostFacts(t *testing.T) {
	t.Parallel()
	const now = 1_000_000.0
	base := func(extra map[string]any) map[string]any {
		s := map[string]any{"id": "agent-a-d1", "run": "/state/runs/agent-a-d1", "device": "d1", "state": "ready",
			"supervisor_pid": 4242, "t_up": now - 100, "boot_id": "boot-1"}
		maps.Copy(s, extra)
		return s
	}
	cases := []statusOracleCase{
		{Session: base(map[string]any{"ready_at": now - 90, "bound_end": now + 1234.56, "variant": "lean+devicetype.iphone-16",
			"label": "rt1", "app": map[string]any{"display": "Demo", "bundle_id": "com.example"}, "secrets": map[string]any{"env": []string{"A"}, "file": "/p"},
			"boot": map[string]any{"ms": 12}, "context": "ctx", "ready_by": "ui", "reason": "ok"}), Boot: "boot-1", Matches: true},
		// a dead supervisor: read_session rewrites the state to failed; no label
		{Session: base(map[string]any{"ready_at": now - 90, "label": "rt1"}), Boot: "boot-1"},
		// a reboot since the session started
		{Session: base(map[string]any{"ready_at": now - 90}), Boot: "boot-2", Matches: true},
		// no supervisor pid, started recently: orphaned; started long ago: failed
		{Session: base(map[string]any{"supervisor_pid": 0, "state": "launching"}), Boot: "boot-1"},
		{Session: base(map[string]any{"supervisor_pid": 0, "state": "launching", "t_up": now - 700}), Boot: "boot-1"},
		{Session: base(map[string]any{"supervisor_pid": 0, "state": "launching", "t_up": now - 600}), Boot: "boot-1"},
		{Session: base(map[string]any{"supervisor_pid": 0, "state": "launching", "t_up": now - 599.9}), Boot: "boot-1"},
		// no pid is never a live supervisor, whatever a command line says (/proc/0 does not exist)
		{Session: base(map[string]any{"supervisor_pid": 0, "state": "launching"}), Boot: "boot-1", Matches: true},
		// the L4-0250 grace window: a just-started supervisor whose command line is not visible yet
		{Session: base(map[string]any{"state": "launching", "supervisor_t": now - 1}), Boot: "boot-1", Running: true},
		{Session: base(map[string]any{"state": "launching", "supervisor_t": now - 5}), Boot: "boot-1", Running: true},
		{Session: base(map[string]any{"state": "launching", "supervisor_t": now - 1}), Boot: "boot-1"},
		// a label on a session that is not alive but not yet rewritten (no pid, just started) is not shown
		{Session: base(map[string]any{"supervisor_pid": 0, "state": "launching", "label": "rt1"}), Boot: "boot-1"},
		// an ended session keeps its state and drops the label and time left
		{Session: base(map[string]any{"state": "ended", "label": "rt1", "bound_end": now + 50, "ready_at": now - 90}), Boot: "boot-1", Matches: true},
		// time scale
		{Session: base(map[string]any{"ready_at": now - 90, "bound_end": now + 801, "time_scale": map[string]any{"n": 8}}), Boot: "boot-1", Matches: true},
		// ready holds and waits
		{Session: base(map[string]any{"ready_hold": "keyboard", "ready_reason": "kbd"}), Boot: "boot-1", Matches: true},
		{Session: base(map[string]any{"ready_wait_ms": 0, "ready_reason": "first frame"}), Boot: "boot-1", Matches: true},
		{Session: base(map[string]any{"ready_reason": "unused"}), Boot: "boot-1", Matches: true},
		// geometry: the session's own device type, a screen scale token, a name match and an unknown type
		{Session: base(map[string]any{"device_type": map[string]any{"id": "iphone-air", "points": []int{420, 912}, "scale": 3, "name": "iPhone Air",
			"profile_sha256": "abc"}}), Boot: "boot-1", Matches: true},
		{Session: base(map[string]any{"variant": "devicetype.iphone-17-pro-max+screenscale.2"}), Boot: "boot-1", Matches: true},
		{Session: base(map[string]any{"device_type": map[string]any{"id": "iPhone 16 Pro"}}), Boot: "boot-1", Matches: true},
		{Session: base(map[string]any{"device_type": map[string]any{"id": "no-such-phone", "points": []int{393, 852}}}), Boot: "boot-1", Matches: true},
		{Session: base(map[string]any{"device_type": map[string]any{"points": []int{100, 100}}, "variant": "devicetype.unknown-x"}), Boot: "boot-1", Matches: true},
		// a dev overlay and an unreadable boot id
		{Session: base(map[string]any{"dev_overlay": map[string]any{"on": true}}), Matches: true},
	}
	for i := range cases {
		cases[i].Device, cases[i].Now = "d1", now
	}
	py := runStatusOracle(t, cases)
	profiles := statusKitProfiles(t)
	for i, c := range cases {
		var kit *string
		var pyLimits struct {
			Kit *string `json:"kit"`
		}
		_ = json.Unmarshal(py[i]["limits"], &pyLimits)
		kit = pyLimits.Kit
		raw, err := json.Marshal(c.Session)
		if err != nil {
			t.Fatal(err)
		}
		s, err := status.ParseSession(raw)
		if err != nil {
			t.Fatalf("case %d: %v", i, err)
		}
		// the fixture runs have no logs: status.py reads limits_hit 0 and no limits_note (TestRunLimitsMatchThePythonReader
		// checks the reader itself on a real run tree)
		got := status.Build(&status.Inputs{Session: s, Kit: kit, Device: c.Device, Profiles: profiles, Now: c.Now, Limits: &status.RunLimits{},
			Liveness: status.Liveness{BootID: c.Boot, Matches: c.Matches, Running: c.Running}})
		compareStatus(t, i, &got, py[i], "shutdown_resources")
	}
}

func compareStatus(t *testing.T, i int, got *status.Result, py map[string]json.RawMessage, skip ...string) {
	t.Helper()
	b, err := json.Marshal(got)
	if err != nil {
		t.Fatal(err)
	}
	var goMap map[string]json.RawMessage
	if err := json.Unmarshal(b, &goMap); err != nil {
		t.Fatal(err)
	}
	for k, v := range goMap {
		if slices.Contains(skip, k) {
			continue
		}
		pv, ok := py[k]
		if !ok {
			t.Errorf("case %d: Go reports %s=%s; Python does not", i, k, v)
			continue
		}
		if a, b := statusNormalized(t, v), statusNormalized(t, pv); !reflect.DeepEqual(a, b) {
			t.Errorf("case %d: %s: Go %s, Python %s", i, k, v, pv)
		}
	}
	for k := range py {
		if _, ok := goMap[k]; !ok && !slices.Contains(statusPending, k) {
			t.Errorf("case %d: Python reports %s=%s; Go neither reports nor lists it as statusPending", i, k, py[k])
		}
	}
}

// No session: the no-session answer's host keys match.
func TestNoSessionMatchesThePythonCommand(t *testing.T) {
	t.Parallel()
	if _, err := exec.LookPath("python3"); err != nil {
		t.Skip("no python3")
	}
	// The oracle writes a session file per case; an empty object is no session to read_session's callers.
	py := runStatusOracle(t, []statusOracleCase{{Session: map[string]any{}, Device: "d1", Now: 5}})
	var pyLimits struct {
		Kit *string `json:"kit"`
	}
	_ = json.Unmarshal(py[0]["limits"], &pyLimits)
	noSession := status.NoSession(pyLimits.Kit, 5)
	compareStatus(t, 0, &noSession, py[0], "shutdown_resources")
}
