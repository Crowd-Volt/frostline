package lifecycleverbs

import (
	"encoding/json"
	"os"
	"path/filepath"
	"reflect"
	"slices"
	"testing"

	"frostline/domain/status"
)

// The goldens are what the Python `frostline status` (frostline_commands/status.py) and its renderer (frostline_human.r_status)
// printed for the same fixtures, kept when that code was deleted (the Go core serves status): testdata/status_golden.json and
// testdata/status_human_golden.json.

// pendingKeys are the keys the real status reported from guest evidence, box resources and host readers the device runtime still
// owns (`_runtime state` supplies them): a Python key outside both these and the Go answer fails the test.
var pendingKeys = []string{ //nolint:gochecknoglobals // a test table
	"config", "forwards", "forwards_ended", "forwards_note", "runtime_base", "runtime_base_in_use",
	"url_schemes", "fixture_routes", "shared_cache", "background", "orphaned_raw", "stored_views", "progress", "app_pid", "app_alive",
	"app_cpus", "frame_budget", "app_gone", "app_exit", "server_died", "next", "exec_host", "dev",
}

type goldenCase struct {
	Session map[string]any `json:"session"`
	Device  string         `json:"device"`
	Boot    string         `json:"boot"`
	Now     float64        `json:"now"`
	Matches bool           `json:"matches"`
	Running bool           `json:"running"`
}

type goldenRun struct {
	In  []goldenCase                 `json:"in"`
	Out []map[string]json.RawMessage `json:"out"`
}

func readGolden(t *testing.T, name string, into any) {
	t.Helper()
	raw, err := os.ReadFile(filepath.Join("testdata", name)) //nolint:gosec // a fixed testdata name
	if err != nil {
		t.Fatal(err)
	}
	if err := json.Unmarshal(raw, into); err != nil {
		t.Fatal(err)
	}
}

func kitProfiles(t *testing.T) []status.Profile {
	t.Helper()
	paths, err := filepath.Glob(filepath.Join("..", "..", "..", "..", "stack", "devices", "*.json"))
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

func normalized(t *testing.T, raw json.RawMessage) any {
	t.Helper()
	var v any
	if err := json.Unmarshal(raw, &v); err != nil {
		t.Fatalf("%s: %v", raw, err)
	}
	return v
}

// compareGolden compares one answer with Python's. failedWhy is the reason a failed answer gives where Python's said null.
func compareGolden(t *testing.T, i int, got *status.Result, want map[string]json.RawMessage, failedWhy string) {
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
		if k == "shutdown_resources" {
			continue // the device runtime reports it; the Go answer holds a placeholder
		}
		pv, ok := want[k]
		if !ok {
			t.Errorf("case %d: Go reports %s=%s; Python does not", i, k, v)
			continue
		}
		if k == "reason" && got.State == "failed" && string(pv) == "null" { // the one deliberate change: a failed answer says why
			if why := normalized(t, v); why != failedWhy {
				t.Errorf("case %d: a failed answer's reason %s, want %q", i, v, failedWhy)
			}
			continue
		}
		if a, b := normalized(t, v), normalized(t, pv); !reflect.DeepEqual(a, b) {
			t.Errorf("case %d: %s: Go %s, Python %s", i, k, v, pv)
		}
	}
	for k := range want {
		if _, ok := goMap[k]; !ok && !slices.Contains(pendingKeys, k) {
			t.Errorf("case %d: Python reports %s=%s; Go neither reports nor lists it as pending", i, k, want[k])
		}
	}
}

func kitOf(t *testing.T, want map[string]json.RawMessage) *string {
	t.Helper()
	var l struct {
		Kit *string `json:"kit"`
	}
	_ = json.Unmarshal(want["limits"], &l)
	return l.Kit
}

// goldenRuns is whether a golden case's process is its record's supervisor. The golden was recorded under the command-line rule
// (before #2134 named the supervisor by its pidfs inode): a matching command line, or a running process within 3 s of the
// supervisor's start, was the recorded supervisor; a running process with another command line was a reused pid.
func goldenRuns(s *status.Session, matches, running bool, now float64) bool {
	return matches || running && s.SupervisorT != nil && now-*s.SupervisorT >= 0 && now-*s.SupervisorT < 3
}

// The native answer matches the real Python status, key for key, on every host fact it reports.
func TestStatusMatchesThePythonGolden(t *testing.T) {
	var g struct {
		HostFacts goldenRun `json:"host_facts"`
		NoSession goldenRun `json:"no_session"`
	}
	readGolden(t, "status_golden.json", &g)
	profiles := kitProfiles(t)
	for i, c := range g.HostFacts.In {
		raw, err := json.Marshal(c.Session)
		if err != nil {
			t.Fatal(err)
		}
		s, err := status.ParseSession(raw)
		if err != nil {
			t.Fatalf("case %d: %v", i, err)
		}
		// the fixture runs have no logs: status.py reads limits_hit 0 and no limits_note
		got := status.Build(&status.Inputs{Session: s, Kit: kitOf(t, g.HostFacts.Out[i]), Device: c.Device, Profiles: profiles, Now: c.Now, Limits: &status.RunLimits{},
			Liveness: status.Liveness{BootID: c.Boot, Runs: goldenRuns(s, c.Matches, c.Running, c.Now)}})
		why := "supervisor exited before cleanup"
		if s.BootID != "" && c.Boot != "" && s.BootID != c.Boot {
			why = "previous boot"
		}
		compareGolden(t, i, &got, g.HostFacts.Out[i], why)
	}
	noSession := status.NoSession(kitOf(t, g.NoSession.Out[0]), g.NoSession.In[0].Now)
	compareGolden(t, 0, &noSession, g.NoSession.Out[0], "")
}

type humanGolden struct {
	Answer json.RawMessage `json:"answer"`
	Lines  []string        `json:"lines"`
	UTF8   bool            `json:"utf8"`
}

// The native status renders its answer as frostline_human.render('status', ...) did: every branch of the status lines, the
// device label, frame sampling, a failed cache build, URL schemes and a stale-screen effect, with Unicode and ASCII marks.
func TestStatusHumanLinesMatchThePythonGolden(t *testing.T) {
	var g struct {
		Answers []humanGolden `json:"answers"`
	}
	readGolden(t, "status_human_golden.json", &g)
	for i, c := range g.Answers {
		marks := status.ASCIIMarks
		if c.UTF8 {
			marks = status.UnicodeMarks
		}
		got := status.HumanLines(marks, c.Answer)
		if got == nil {
			got = []string{}
		}
		if !reflect.DeepEqual(got, c.Lines) {
			t.Errorf("case %d (%s, utf8 %v):\n go %q\n py %q", i, c.Answer, c.UTF8, got, c.Lines)
		}
	}
}
