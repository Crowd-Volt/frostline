package hostfacts

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"reflect"
	"runtime"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"frostline/domain/lifecycle"
	"frostline/domain/observe"
	"frostline/internal/kithome"
	"frostline/internal/statelayout"
	"frostline/ports"
	"frostline/ports/fake"
)

// tailBox is a state folder with a staged app, a device's pool folder and a launch's run.
type tailBox struct {
	now   time.Time
	state string
	run   string
	app   string
}

func newTailBox(t *testing.T) *tailBox {
	t.Helper()
	b := &tailBox{state: filepath.Join(t.TempDir(), "state"), now: time.Unix(1765100000, 250000000)}
	b.run = filepath.Join(b.state, "runs", "s1")
	b.app = filepath.Join(b.state, "frostline-apps", "x1")
	mustWrite(t, filepath.Join(b.app, "expanded", "Demo.app", "Info.plist"), "<plist/>")
	mustWrite(t, filepath.Join(b.run, "run", "launch.stdout"), "x\ncanon4.19 launch: services=False auto=True\n")
	mustWrite(t, filepath.Join(statelayout.DeviceRoot(b.state, "d1"), "pool-epoch"), "3")
	return b
}

func (b *tailBox) record() map[string]any {
	return map[string]any{"id": "s1", "run": b.run, "ready_at": 2.0, "ui": true,
		"app": map[string]any{"bundle_id": "com.demo", "dir": b.app, "app_name": "Demo.app"}}
}

func (b *tailBox) stopper(t *testing.T, kit string) (*Stopper, *[][]string) {
	t.Helper()
	started := &[][]string{}
	s := &Stopper{State: b.state, PoolPolicy: filepath.Join(b.state, "warm-pool"), BootID: "b-1",
		Now: func() time.Time { return b.now }, random: bytes.NewReader([]byte{1, 2, 3, 4}),
		Kit: &tdHelpers{kit: kit, start: func(as ports.RunAs, token string) {
			*started = append(*started, []string{"--device", as.Device, "_pool-refill", token})
		}}}
	return s, started
}

func plain(t *testing.T, v any) any {
	t.Helper()
	raw, err := json.Marshal(v)
	if err != nil {
		t.Fatal(err)
	}
	var out any
	if err := json.Unmarshal(raw, &out); err != nil {
		t.Fatal(err)
	}
	return out
}

// The learned services are what Python learned on the same run, and the file is written byte for byte as Python writes it (its
// other rows kept, sorted, indented by one, ASCII only). Python's answers (frostline_core._learn_services_at_down, whose last
// caller was lab_down.py) are recorded in testdata/stop_learn_golden.jsonl on these fixtures, before L3c deleted it.
func TestTheLearnedServicesAreWhatPythonLearned(t *testing.T) {
	golden := learnGolden(t)
	others := `{"com.other": {"list": [1, 2.0, 1e-05, {"a": null}], "note": "café ✓ 😀", "state": "on", "t": 1765000000.5}}`
	cases := map[string]struct {
		edit   func(rec map[string]any)
		file   string
		device string
		alive  bool
	}{
		"an app gone without its services is pending":    {edit: func(map[string]any) {}},
		"a pending app alive at its down keeps them":     {edit: func(r map[string]any) { r["services_learned"] = "pending" }, alive: true, file: others},
		"a pending app gone again goes off":              {edit: func(r map[string]any) { r["services_learned"] = "pending" }, file: others},
		"an app that has a row is not pending again":     {edit: func(map[string]any) {}, file: `{"com.demo": {"state": "off"}}`},
		"an explicit services word teaches nothing":      {edit: func(r map[string]any) { r["variant"] = "x+noservices" }},
		"an unclaimed standby teaches nothing":           {edit: func(r map[string]any) { r["standby"] = map[string]any{"pid": 1} }},
		"the background device teaches nothing":          {edit: func(map[string]any) {}, device: "bgcache"},
		"a launch with its services on teaches nothing":  {edit: func(r map[string]any) { r["run"] = fmt.Sprint(r["run"]) + "-on" }},
		"a launch that never reached ready teaches none": {edit: func(r map[string]any) { delete(r, "ready_at") }},
		"a launch whose runner failed teaches nothing":   {edit: func(r map[string]any) { r["runner_error"] = map[string]any{"code": 1} }},
		"a claimed standby teaches like any launch":      {edit: func(r map[string]any) { r["standby"] = map[string]any{"pid": 1, "claimed_at": 5.0} }},
		"a dev overlay launch teaches nothing":           {edit: func(r map[string]any) { r["dev_overlay"] = map[string]any{"requested": map[string]any{}} }},
		"an XCTest launch teaches nothing":               {edit: func(r map[string]any) { r["xct"] = true }},
		"the LaunchServices device teaches nothing":      {edit: func(map[string]any) {}, device: lsDevice},
		"a launch without an app teaches nothing":        {edit: func(r map[string]any) { delete(r, "app") }},
	}
	for name, c := range cases {
		t.Run(name, func(t *testing.T) {
			b := newTailBox(t)
			mustWrite(t, filepath.Join(b.run+"-on", "run", "launch.stdout"), "canon4.19 launch: services=True auto=True\n")
			learned := filepath.Join(statelayout.AgentRoot(b.state), learnedFile)
			device := c.device
			if device == "" {
				device = "d1"
			}
			rec := b.record()
			c.edit(rec)
			if c.file != "" {
				mustWrite(t, learned, c.file)
			}
			s, _ := b.stopper(t, "")
			goRow := s.learnServices(t.Context(), device, rec, c.alive)
			goFile, err := os.ReadFile(learned) //nolint:gosec // the fixture
			py, ok := golden[name]
			if !ok {
				t.Fatalf("no recorded answer for %q", name)
			}
			if !reflect.DeepEqual(plain(t, goRow), py.Row) {
				t.Errorf("row: go %v, python %v", goRow, py.Row)
			}
			if (err == nil) != (py.File != nil) || (py.File != nil && string(goFile) != *py.File) {
				t.Errorf("file:\ngo (%v):\n%s\npython:\n%v", err, goFile, py.File)
			}
		})
	}
}

// learnAnswer is what Python's _learn_services_at_down answered on one case: its row, and the learned file after (nil: none).
type learnAnswer struct {
	Row  any     `json:"row"`
	File *string `json:"file"`
	Case string  `json:"case"`
}

// learnGolden is Python's recorded answer of each learned-services case, by name.
func learnGolden(t *testing.T) map[string]learnAnswer {
	t.Helper()
	raw, err := os.ReadFile(filepath.Join("testdata", "stop_learn_golden.jsonl"))
	if err != nil {
		t.Fatal(err)
	}
	out := map[string]learnAnswer{}
	for _, line := range strings.Split(strings.TrimSpace(string(raw)), "\n") {
		var row learnAnswer
		if err := json.Unmarshal([]byte(line), &row); err != nil {
			t.Fatal(err)
		}
		out[row.Case] = row
	}
	return out
}

// A learned-services file that is JSON but not an object is said, and nothing is written over it.
// An app that exited by itself is learned from; one that an earlier stop of the session ended is not (lab 5 12-17: a second stop
// within 0.75 s turned the services on for every later launch of the app).
func TestASecondStopOfASessionLearnsNothing(t *testing.T) {
	for again, state := range map[bool]any{false: "pending", true: nil} {
		b := newTailBox(t)
		s, _ := b.stopper(t, "")
		out := map[string]any{}
		s.tail(t.Context(), ports.RunAs{Device: "d1"}, ports.StopSpec{NoRefill: true}, b.record(), tailIn{OK: false, Again: again}, out)
		row, _ := out["services_learned"].(map[string]any)
		if row["state"] != state {
			t.Errorf("again %v: learned %v", again, out["services_learned"])
		}
		if _, err := os.Lstat(filepath.Join(statelayout.AgentRoot(b.state), learnedFile)); (err != nil) != again {
			t.Errorf("again %v: the learned file: %v", again, err)
		}
	}
}

func TestALearnedFileThatIsNotAnObjectIsLeftAlone(t *testing.T) {
	b := newTailBox(t)
	learned := filepath.Join(statelayout.AgentRoot(b.state), learnedFile)
	mustWrite(t, learned, "[1]")
	s, _ := b.stopper(t, "")
	if row := s.learnServices(t.Context(), "d1", b.record(), false); row["error"] != learnedFile+" is not an object" {
		t.Fatalf("%v", row)
	}
	if got, _ := os.ReadFile(learned); string(got) != "[1]" { //nolint:gosec // the fixture
		t.Errorf("written over: %s", got)
	}
}

// The box's policy file is read at each down, by its folder's and its own owner and mode: a missing one is the default, and
// one that is there but unusable or untrusted turns the pool off and says why. "0" is off, from the file.
func TestThePoolPolicyFileIsTheBoxsCeiling(t *testing.T) {
	cases := map[string]struct {
		want    map[string]any
		file    string
		why     string
		mode    os.FileMode
		dirMode os.FileMode
	}{
		"none":          {want: map[string]any{"size": 1.0, "idle_min": 10.0, "from": "default (MemTotal 15.6 GiB >= 12 GiB)"}},
		"zero is off":   {file: "0\n", mode: 0o644, want: map[string]any{"size": 0.0, "idle_min": 10.0, "from": "FILE"}},
		"size and idle": {file: "4 20\n", mode: 0o644, want: map[string]any{"size": 4.0, "idle_min": 20.0, "from": "FILE"}},
		"comma":         {file: " 3, 30.5 ", mode: 0o644, want: map[string]any{"size": 3.0, "idle_min": 30.5, "from": "FILE"}},
		"tabs":          {file: "\t5\t", mode: 0o644, want: map[string]any{"size": 5.0, "idle_min": 10.0, "from": "FILE"}},
		"capped":        {file: "100", mode: 0o644, want: map[string]any{"size": 16.0, "idle_min": 10.0, "from": "FILE"}},
		"idle fraction": {file: "2 .5", mode: 0o644, want: map[string]any{"size": 2.0, "idle_min": 0.5, "from": "FILE"}},
		"writable":      {file: "4\n", mode: 0o664, why: "FILE is writable by group or others (mode 664): the pool is off"},
		"folder open":   {file: "4\n", mode: 0o644, dirMode: 0o777, why: "DIR is writable by group or others (mode 777): the pool is off"},
		"a folder":      {file: "/", mode: 0o755, why: "FILE is not a regular file: the pool is off"},
		"unusable":      {file: "x\n", mode: 0o600, why: "unusable 'x'"},
		"negative":      {file: "-1", mode: 0o644, why: "unusable '-1'"},
		"idle zero":     {file: "2 0", mode: 0o644, why: "unusable"},
		"idle too long": {file: "2 1381", mode: 0o644, why: "unusable"},
		"idle infinite": {file: "2 inf", mode: 0o644, why: "unusable"},
		"idle in hex":   {file: "2 0x1p3", mode: 0o644, why: "unusable"},
		"three":         {file: "1 2 3", mode: 0o644, why: "unusable"},
		"empty":         {file: " ", mode: 0o644, why: "unusable"},
		"words":         {file: "lots of standbys, please, 'all' of them, every one", mode: 0o644, why: "unusable"},
	}
	for name, c := range cases {
		t.Run(name, func(t *testing.T) {
			s, _ := newTailBox(t).stopper(t, "")
			s.PoolHost = func() (float64, bool) { return 15.6, false }
			dir := filepath.Dir(s.PoolPolicy)
			switch {
			case c.file == "/":
				if err := os.Mkdir(s.PoolPolicy, c.mode); err != nil {
					t.Fatal(err)
				}
			case c.file != "":
				mustWrite(t, s.PoolPolicy, c.file)
				if err := os.Chmod(s.PoolPolicy, c.mode); err != nil {
					t.Fatal(err)
				}
			}
			if c.dirMode != 0 {
				if err := os.Chmod(dir, c.dirMode); err != nil {
					t.Fatal(err)
				}
			}
			got := plain(t, s.poolConfig(nil)).(map[string]any) //nolint:forcetypeassert // plain of a map
			if c.why != "" {
				why := strings.NewReplacer("FILE", s.PoolPolicy, "DIR", dir).Replace(c.why)
				if got["size"] != 0.0 || !strings.HasPrefix(fmt.Sprint(got["error"]), why) || got["from"] != s.PoolPolicy {
					t.Errorf("got %v, want off with %q", got, why)
				}
				return
			}
			if c.want["from"] == "FILE" {
				c.want["from"] = s.PoolPolicy
			}
			if !reflect.DeepEqual(got, c.want) {
				t.Errorf("got %v, want %v", got, c.want)
			}
		})
	}
}

// doctor's view of the decision (PoolDecision) is the stop tail's own poolConfig, field for field.
func TestThePoolDecisionDoctorShowsIsTheStopTails(t *testing.T) {
	s, _ := newTailBox(t).stopper(t, "")
	s.PoolHost = func() (float64, bool) { return 15.6, true }
	mustWrite(t, s.PoolPolicy, "1 20\n")
	env := map[string]string{"FROSTLINE_WARM_POOL": "3"}
	cfg, got := s.poolConfig(env), s.PoolDecision(env)
	want := lifecycle.PoolDecision{Size: 1, IdleMin: 20, From: cfg["from"].(string)} //nolint:forcetypeassert // poolConfig's own
	if got != want || !strings.Contains(got.From, "clamped to 1") {
		t.Fatalf("%+v, want %+v", got, want)
	}
	mustWrite(t, s.PoolPolicy, "x\n")
	if got := s.PoolDecision(nil); got.Size != 0 || !strings.Contains(got.Error, "unusable") {
		t.Fatalf("%+v", got)
	}
}

// root 12-13 F1: the namespace's pool folder is a bind, which follows the inode. A folder the admin replaced on the host (rm -r and
// mkdir) leaves the core the deleted one, with no file in it: that is the pool off, with the fix named, never the default.
func TestAReplacedPoolFolderIsOffNotTheDefault(t *testing.T) {
	s, _ := newTailBox(t).stopper(t, "")
	s.PoolHost = func() (float64, bool) { return 15.6, false }
	dir := filepath.Join(t.TempDir(), "pool")
	mustWrite(t, filepath.Join(dir, "warm-pool"), "0\n")
	t.Chdir(dir) // the deleted folder stays reachable as this process's cwd, as a bind keeps it
	if err := os.RemoveAll(dir); err != nil {
		t.Fatal(err)
	}
	if err := os.Mkdir(dir, 0o750); err != nil { // the admin's new folder, not the one the core reads
		t.Fatal(err)
	}
	s.PoolPolicy = "./warm-pool"
	got := s.poolConfig(nil)
	why, _ := got["error"].(string)
	if got["size"] != 0 || !strings.Contains(why, "was replaced") || !strings.Contains(why, kithome.RestartCore) {
		t.Fatalf("%v", got)
	}
	epoch := 3
	if out := s.requestRefill(t.Context(), ports.RunAs{Device: "d1"}, newTailBox(t).record(), true, &epoch); out["skipped"] != "pool off" {
		t.Errorf("asked anyway: %v", out)
	}
}

// A caller's FROSTLINE_WARM_POOL may only lower the box's policy (root 12-13): a smaller size, fewer idle minutes or 0 for off.
// A value above the ceiling is clamped to it and `from` says so; a box that is off, or whose file is unusable, stays off.
func TestACallersPoolIsLowerOnly(t *testing.T) {
	cases := map[string]struct {
		file, env, from string
		size            int
		idle            float64
		team            bool
	}{
		"caller off":               {file: "2\n", env: "0", size: 0, idle: 10, from: "FROSTLINE_WARM_POOL"},
		"caller lower":             {file: "4 30\n", env: "2", size: 2, idle: 30, from: "FROSTLINE_WARM_POOL"},
		"caller lower idle":        {file: "4 30\n", env: "4 5", size: 4, idle: 5, from: "FROSTLINE_WARM_POOL"},
		"caller above the file":    {file: "1\n", env: "3", size: 1, idle: 10, from: "FROSTLINE_WARM_POOL '3', clamped to 1 standby(s) of 10 min by FILE"},
		"caller idle above":        {file: "2 5\n", env: "2 30", size: 2, idle: 5, from: "FROSTLINE_WARM_POOL '2 30', clamped to 2 standby(s) of 5 min by FILE"},
		"caller above the default": {env: "3", size: 1, idle: 10, from: "FROSTLINE_WARM_POOL '3', clamped to 1 standby(s) of 10 min by default (MemTotal 15.6 GiB >= 12 GiB)"},
		"team box default off":     {team: true, size: 0, idle: 10, from: "default (a team box: each member keeps its own pool and another member's up cannot evict it)"},
		"team box caller cannot":   {team: true, env: "3", size: 0, idle: 10, from: "FROSTLINE_WARM_POOL '3', clamped to 0 standby(s) of 10 min by default (a team box: each member keeps its own pool and another member's up cannot evict it)"},
		"team box file on":         {team: true, file: "1\n", size: 1, idle: 10, from: "FILE"},
		"team box caller clamped":  {team: true, file: "1\n", env: "3", size: 1, idle: 10, from: "FROSTLINE_WARM_POOL '3', clamped to 1 standby(s) of 10 min by FILE"},
		"team box caller off":      {team: true, file: "1\n", env: "0", size: 0, idle: 10, from: "FROSTLINE_WARM_POOL"},
	}
	for name, c := range cases {
		t.Run(name, func(t *testing.T) {
			s, _ := newTailBox(t).stopper(t, "")
			s.PoolHost = func() (float64, bool) { return 15.6, c.team }
			if c.file != "" {
				mustWrite(t, s.PoolPolicy, c.file)
			}
			var env map[string]string
			if c.env != "" {
				env = map[string]string{"FROSTLINE_WARM_POOL": c.env}
			}
			got := s.poolConfig(env)
			want := map[string]any{"size": c.size, "idle_min": observe.PyFloat(c.idle), "from": strings.ReplaceAll(c.from, "FILE", s.PoolPolicy)}
			if !reflect.DeepEqual(got, want) {
				t.Errorf("got %v\nwant %v", got, want)
			}
		})
	}
	t.Run("an unusable file stays off", func(t *testing.T) {
		s, _ := newTailBox(t).stopper(t, "")
		mustWrite(t, s.PoolPolicy, "x\n")
		got := s.poolConfig(map[string]string{"FROSTLINE_WARM_POOL": "1"})
		if got["size"] != 0 || got["from"] != s.PoolPolicy || got["error"] == nil {
			t.Errorf("%v", got)
		}
	})
	t.Run("an unusable caller value is off for that caller", func(t *testing.T) {
		s, _ := newTailBox(t).stopper(t, "")
		mustWrite(t, s.PoolPolicy, "2\n")
		got := s.poolConfig(map[string]string{"FROSTLINE_WARM_POOL": "lots"})
		if got["size"] != 0 || got["from"] != "FROSTLINE_WARM_POOL" || !strings.Contains(fmt.Sprint(got["error"]), "unusable") {
			t.Errorf("%v", got)
		}
	})
}

// root 12-13: with no policy the pool keeps one standby on a box with the memory for it, and none on a small box or a team box,
// and `from` says why.
func TestThePoolDefaultIsOneStandbyOnABoxWithTheMemory(t *testing.T) {
	cases := map[string]struct {
		from string
		gib  float64
		size int
		team bool
	}{
		"16 GiB": {gib: 15.6, size: 1, from: "default (MemTotal 15.6 GiB >= 12 GiB)"},
		"8 GiB":  {gib: 7.7, from: "default (MemTotal 7.7 GiB < 12 GiB: a standby would take memory a device needs)"},
		"team":   {gib: 31.3, team: true, from: "default (a team box: each member keeps its own pool and another member's up cannot evict it)"},
	}
	for name, c := range cases {
		t.Run(name, func(t *testing.T) {
			s, _ := newTailBox(t).stopper(t, "")
			s.PoolHost = func() (float64, bool) { return c.gib, c.team }
			got := s.poolConfig(nil)
			if got["size"] != c.size || got["from"] != c.from || got["error"] != nil {
				t.Errorf("%v", got)
			}
			if c.size == 0 && s.requestRefill(t.Context(), ports.RunAs{Device: "d1"}, nil, true, nil)["skipped"] != "pool off ("+c.from+")" {
				t.Error("a default that is off asks for no refill")
			}
		})
	}
}

// The refill is asked with this down's pool decision in its request: the refill step boots what the core decided and reads no
// policy of its own (frostline_warm_pool._pool_refill_decision).
func TestTheRefillIsAskedWithTheCoresPoolDecision(t *testing.T) {
	cases := map[string]struct {
		edit   func(rec map[string]any)
		want   any // "requested", a skip's words, or nil
		device string
		policy string
		env    string
		epoch  int
		ok     bool
	}{
		"asked":                       {edit: func(map[string]any) {}, ok: true, epoch: 3, policy: "2\n", want: "requested"},
		"asked lower by the caller":   {edit: func(map[string]any) {}, ok: true, epoch: 3, policy: "2\n", env: "1 5", want: "requested"},
		"an up began during the down": {edit: func(map[string]any) {}, ok: true, epoch: 2, policy: "2\n", want: "an up began on this device during the down"},
		"the pool is off":             {edit: func(map[string]any) {}, ok: true, epoch: 3, policy: "0\n", want: "pool off (FILE)"},
		"the caller is off":           {edit: func(map[string]any) {}, ok: true, epoch: 3, policy: "2\n", env: "0", want: "pool off (FROSTLINE_WARM_POOL)"},
		"a stop that was not clean":   {edit: func(map[string]any) {}, epoch: 3, policy: "2\n"},
		"an unclaimed standby":        {edit: func(r map[string]any) { r["standby"] = map[string]any{"pid": 1} }, ok: true, epoch: 3, policy: "2\n"},
		"a phone of another iOS":      {edit: func(r map[string]any) { r["variant"] = "lean+runtime.ios-99.0-99Z99-arm64" }, ok: true, epoch: 3, policy: "2\n"},
		"a phone of the default iOS with another variant": {edit: func(r map[string]any) { r["variant"] = "lean+runtimes" }, ok: true, epoch: 3,
			policy: "2\n", want: "requested"},
		"an app not staged here": {edit: func(r map[string]any) {
			r["app"] = map[string]any{"bundle_id": "com.demo", "dir": "/tmp/x1", "app_name": "Demo.app"}
		}, ok: true, epoch: 3, policy: "2\n"},
		"an app reached through a link": {edit: func(r map[string]any) {
			r["app"] = map[string]any{"bundle_id": "com.demo", "dir": filepath.Join(filepath.Dir(fmt.Sprint(r["run"])), "..", "frostline-apps", "via"), "app_name": "Demo.app"}
		}, ok: true, epoch: 3, policy: "2\n"},
		"the solo device never refill": {edit: func(map[string]any) {}, ok: true, epoch: 3, policy: "2\n", device: "-"},
	}
	for name, c := range cases {
		t.Run(name, func(t *testing.T) {
			b := newTailBox(t)
			device := c.device
			switch device {
			case "":
				device = "d1"
			case "-":
				device = ""
			}
			dir := statelayout.DeviceRoot(b.state, device)
			mustWrite(t, filepath.Join(dir, "pool-epoch"), "3")
			if err := os.Symlink(b.app, filepath.Join(b.state, "frostline-apps", "via")); err != nil {
				t.Fatal(err)
			}
			rec := b.record()
			c.edit(rec)
			s, started := b.stopper(t, t.TempDir())
			mustWrite(t, s.PoolPolicy, c.policy)
			as := ports.RunAs{Device: device}
			if c.env != "" {
				as.Env = map[string]string{"FROSTLINE_WARM_POOL": c.env}
			}
			epoch := c.epoch
			got := s.requestRefill(t.Context(), as, rec, c.ok, &epoch)
			req, rerr := os.ReadFile(filepath.Join(dir, "pool-refill.json")) //nolint:gosec // the fixture
			if c.want != "requested" {
				if want, _ := c.want.(string); c.want == nil && got != nil || c.want != nil && got["skipped"] != strings.ReplaceAll(want, "FILE", s.PoolPolicy) {
					t.Errorf("answered %v, want %v", got, c.want)
				}
				if rerr == nil || len(*started) != 0 {
					t.Errorf("asked anyway: %s %v", req, *started)
				}
				return
			}
			token := strconv.FormatInt(int64(epochS(b.now)*1000), 16) + "-01020304"
			pool := map[string]any{"size": 2, "idle_min": observe.PyFloat(10), "from": s.PoolPolicy}
			wantPool := `{"from":` + strconv.Quote(s.PoolPolicy) + `,"idle_min":10.0,"size":2}`
			if c.env != "" {
				pool = map[string]any{"size": 1, "idle_min": observe.PyFloat(5), "from": "FROSTLINE_WARM_POOL"}
				wantPool = `{"from":"FROSTLINE_WARM_POOL","idle_min":5.0,"size":1}`
			}
			if !reflect.DeepEqual(got, map[string]any{"requested": token, "pool": pool}) {
				t.Errorf("answered %v", got)
			}
			want := `{"token": "` + token + `", "app": ` + strconv.Quote(b.app+"/expanded/Demo.app") + `, "kit": "` + s.warmKitID() +
				`", "t": 1765100000.2499998, "after_session": "s1", "boot_id": "b-1", "pool": ` + wantPool + `}`
			if string(req) != want {
				t.Errorf("request:\n got  %s\n want %s", req, want)
			}
			if !reflect.DeepEqual(*started, [][]string{{"--device", device, "_pool-refill", token}}) {
				t.Errorf("started %v", *started)
			}
		})
	}
}

// The refill request is written through a temporary file of its own: a link planted at the old pid-named temporary file is never
// written through.
func TestTheRefillRequestIsNeverWrittenThroughALink(t *testing.T) {
	b := newTailBox(t)
	dir := statelayout.DeviceRoot(b.state, "d1")
	mustWrite(t, filepath.Join(dir, "pool-epoch"), "3")
	outside := filepath.Join(t.TempDir(), "outside")
	mustWrite(t, outside, "kept")
	if err := os.Symlink(outside, filepath.Join(dir, ".pool-refill."+strconv.Itoa(os.Getpid()))); err != nil {
		t.Fatal(err)
	}
	s, _ := b.stopper(t, t.TempDir())
	mustWrite(t, s.PoolPolicy, "2\n")
	epoch := 3
	pool := plain(t, s.requestRefill(t.Context(), ports.RunAs{Device: "d1"}, b.record(), true, &epoch))
	if got, _ := os.ReadFile(outside); string(got) != "kept" { //nolint:gosec // the fixture
		t.Fatalf("the request was written through the link: %q (pool %v)", got, pool)
	}
	req, err := os.ReadFile(filepath.Join(dir, "pool-refill.json")) //nolint:gosec // the fixture
	if err != nil || !bytes.Contains(req, []byte(`"token": `)) {
		t.Fatalf("no request: %q %v (pool %v)", req, err, pool)
	}
	if fi, err := os.Stat(filepath.Join(dir, "pool-refill.json")); err != nil || fi.Mode().Perm() != 0o644 {
		t.Fatalf("request mode: %v %v", fi, err)
	}
}

// A session whose first-touch tracer never saw a first UI tells it to quit without a record, never through a link; one that saw it
// or wrote its stop file leaves the tracer alone.
func TestTheTracerIsToldToQuitOnlyWithoutAFirstUI(t *testing.T) {
	dir := t.TempDir()
	stop := filepath.Join(dir, "trace.stop")
	traceAbort(map[string]any{"readahead_trace_stop": stop})
	if _, err := os.Lstat(stop + ".abort"); err != nil {
		t.Errorf("no abort: %v", err)
	}
	other := filepath.Join(dir, "elsewhere")
	linked := filepath.Join(dir, "linked.stop")
	if err := os.Symlink(other, linked+".abort"); err != nil {
		t.Fatal(err)
	}
	traceAbort(map[string]any{"readahead_trace_stop": linked})
	if _, err := os.Lstat(other); err == nil {
		t.Error("the abort was made through a link")
	}
	for _, rec := range []map[string]any{{"readahead_trace_stop": filepath.Join(dir, "a"), "first_ui": 1.0}, {"readahead_trace_stop": stop}} {
		_ = os.Remove(stop + ".abort")
		mustWrite(t, stop, "") // the tracer's own stop file is there
		traceAbort(rec)
		if _, err := os.Lstat(filepath.Join(dir, "a.abort")); err == nil {
			t.Error("an abort after a first UI")
		}
	}
	if _, err := os.Lstat(stop + ".abort"); err == nil {
		t.Error("an abort beside the tracer's own stop file")
	}
}

// Stops that end together in the one core each keep their learned row: the file is never a mix of two writes.
func TestLearnedRowsOfStopsThatEndTogetherAreAllKept(t *testing.T) {
	b := newTailBox(t)
	s, _ := b.stopper(t, "")
	var wg sync.WaitGroup
	for i := range 16 {
		wg.Add(1)
		go func() {
			defer wg.Done()
			rec := b.record()
			rec["app"] = map[string]any{"bundle_id": fmt.Sprintf("com.demo%d", i)}
			rec["id"] = fmt.Sprintf("s%d", i)
			s.learnServices(t.Context(), "d1", rec, false)
		}()
	}
	wg.Wait()
	raw, err := os.ReadFile(filepath.Join(statelayout.AgentRoot(b.state), learnedFile)) //nolint:gosec // the fixture
	var all map[string]any
	if err != nil || json.Unmarshal(raw, &all) != nil || len(all) != 16 {
		t.Fatalf("%d rows, %v: %s", len(all), err, raw)
	}
}

// One job runs at a time: a stop's job asked while the last one still runs is not started (it would find the same work); once that
// one has ended, or did not start, the next stop's is. A core that is stopping (Background answers false) starts none.
func TestOneJobRunsAtATime(t *testing.T) {
	b := tdFixture(t)
	b.build(t)
	s, _, _ := b.stopper()
	var later []func()
	stopping := false
	s.Background = func(f func()) bool {
		if stopping {
			return false
		}
		later = append(later, f)
		return true
	}
	exited := make(chan struct{})
	var starts atomic.Int32
	fail := false
	s.Jobs = &fake.Runtime{StartFn: func(ports.RunAs, ports.Job) (ports.Started, error) {
		starts.Add(1)
		if fail {
			return ports.Started{}, errors.New("fork: resource temporarily unavailable")
		}
		return ports.Started{PID: 7, Exited: exited}, nil
	}}
	stop := func() {
		t.Helper()
		b.build(t)
		if _, err := b.finish(t, s); err != nil {
			t.Fatal(err)
		}
		for _, f := range later {
			f()
		}
		later = nil
	}
	stop() // starts the job
	stop() // while it runs: not started, and not even asked of the drain
	if got := starts.Load(); got != 1 {
		t.Fatalf("%d starts while the first job runs", got)
	}
	close(exited)
	for deadline := time.Now().Add(5 * time.Second); s.kicking.Load(); {
		if time.Now().After(deadline) {
			t.Fatal("the ended job still counts as running")
		}
		runtime.Gosched()
	}
	fail = true
	stop() // starts (and fails)
	stop() // a start that failed holds nothing: this one is asked again
	if got := starts.Load(); got != 3 {
		t.Fatalf("%d starts, want 3 (a failed start must not hold the next)", got)
	}
	stopping = true
	stop()
	if got := starts.Load(); got != 3 || s.kicking.Load() {
		t.Fatalf("a stopping core started a job (%d) or kept it marked (%v)", got, s.kicking.Load())
	}
	stopping, fail = false, true
	stop()
	if got := starts.Load(); got != 4 {
		t.Fatalf("%d starts after the core's refusal, want 4", got)
	}
	// a job that never ends holds the next one back for JobHold only. The hold is long enough that a busy box's two
	// stops never outlast it (50 ms did, in a full check under load: 6 starts).
	s.JobHold, fail, exited = 2*time.Second, false, make(chan struct{})
	stop()
	stop()
	if got := starts.Load(); got != 5 {
		t.Fatalf("%d starts, want 5: the hung job holds the next back", got)
	}
	for deadline := time.Now().Add(15 * time.Second); s.kicking.Load(); {
		if time.Now().After(deadline) {
			t.Fatal("a hung job holds every later one back")
		}
		time.Sleep(10 * time.Millisecond)
	}
	stop()
	if got := starts.Load(); got != 6 {
		t.Fatalf("%d starts after the hold, want 6", got)
	}
}

// Rows of the file before learnedFile were learned by a stop that took every live app for gone: none of them is read.
func TestRowsOfTheOlderLearnedFileAreNotRead(t *testing.T) {
	b := newTailBox(t)
	mustWrite(t, filepath.Join(statelayout.AgentRoot(b.state), "services-learned.json"), `{"com.demo": {"state": "off"}}`)
	s, _ := b.stopper(t, "")
	rows, err := s.learnedAll()
	if err != nil || len(rows) != 0 {
		t.Fatalf("the older file's rows were read: %v %v", rows, err)
	}
}
