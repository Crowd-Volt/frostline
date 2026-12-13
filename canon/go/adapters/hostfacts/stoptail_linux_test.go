package hostfacts

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"runtime"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"frostline/internal/statelayout"
	"frostline/ports"
	"frostline/ports/fake"
)

// tailOracle runs the Python tail (testdata/stop_tail_oracle.py) on req and answers what it said.
func tailOracle(t *testing.T, req map[string]any) map[string]any {
	t.Helper()
	if _, err := exec.LookPath("python3"); err != nil {
		t.Skip("no python3")
	}
	body, err := json.Marshal(req)
	if err != nil {
		t.Fatal(err)
	}
	cmd := exec.CommandContext(t.Context(), "python3", "-I", filepath.Join("testdata", "stop_tail_oracle.py"), //nolint:gosec // the kit's own oracle
		filepath.Join("..", "..", "..", "stack", "tools"))
	cmd.Stdin = bytes.NewReader(body)
	cmd.Env = append(os.Environ(), "TMPDIR="+t.TempDir())
	var stderr bytes.Buffer
	cmd.Stderr = &stderr
	raw, err := cmd.Output()
	if err != nil {
		t.Fatalf("oracle: %v\n%s", err, stderr.String())
	}
	var out map[string]any
	if err := json.Unmarshal(raw, &out); err != nil {
		t.Fatalf("oracle answered %s: %v", raw, err)
	}
	return out
}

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
			learned := filepath.Join(statelayout.AgentRoot(b.state), "services-learned.json")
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
func TestALearnedFileThatIsNotAnObjectIsLeftAlone(t *testing.T) {
	b := newTailBox(t)
	learned := filepath.Join(statelayout.AgentRoot(b.state), "services-learned.json")
	mustWrite(t, learned, "[1]")
	s, _ := b.stopper(t, "")
	if row := s.learnServices(t.Context(), "d1", b.record(), false); row["error"] != "services-learned.json is not an object" {
		t.Fatalf("%v", row)
	}
	if got, _ := os.ReadFile(learned); string(got) != "[1]" { //nolint:gosec // the fixture
		t.Errorf("written over: %s", got)
	}
}

// The pool's policy reads as Python reads it, from the stop's environment or the box's file: a missing one is the default, and
// one that is there but unusable turns the pool off and says why.
func TestThePoolPolicyIsReadAsPythonReadsIt(t *testing.T) {
	cases := map[string]struct {
		env  map[string]string
		file string
		mode os.FileMode
	}{
		"none":           {},
		"size":           {env: map[string]string{"FROSTLINE_WARM_POOL": "2"}},
		"size and idle":  {env: map[string]string{"FROSTLINE_WARM_POOL": " 3, 30.5 "}},
		"capped":         {env: map[string]string{"FROSTLINE_WARM_POOL": "100"}},
		"negative":       {env: map[string]string{"FROSTLINE_WARM_POOL": "-1"}},
		"idle zero":      {env: map[string]string{"FROSTLINE_WARM_POOL": "2 0"}},
		"idle too long":  {env: map[string]string{"FROSTLINE_WARM_POOL": "2 1381"}},
		"idle infinite":  {env: map[string]string{"FROSTLINE_WARM_POOL": "2 inf"}},
		"words":          {env: map[string]string{"FROSTLINE_WARM_POOL": "lots of standbys, please, 'all' of them, every one"}},
		"three":          {env: map[string]string{"FROSTLINE_WARM_POOL": "1 2 3"}},
		"empty":          {env: map[string]string{"FROSTLINE_WARM_POOL": ""}},
		"file":           {file: "4 20\n", mode: 0o644},
		"file writable":  {file: "4\n", mode: 0o664},
		"file a folder":  {file: "/", mode: 0o755},
		"file unusable":  {file: "x\n", mode: 0o600},
		"file and env":   {file: "4\n", mode: 0o644, env: map[string]string{"FROSTLINE_WARM_POOL": "1"}},
		"file with tabs": {file: "\t5\t", mode: 0o644},
		"idle in hex":    {env: map[string]string{"FROSTLINE_WARM_POOL": "2 0x1p3"}},
		"idle fraction":  {env: map[string]string{"FROSTLINE_WARM_POOL": "2 .5"}},
	}
	for name, c := range cases {
		t.Run(name, func(t *testing.T) {
			b := newTailBox(t)
			s, _ := b.stopper(t, "")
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
			got := plain(t, s.poolConfig(c.env))
			py := tailOracle(t, map[string]any{"op": "config", "state": b.state, "policy": s.PoolPolicy, "now": epochS(b.now), "env": c.env})
			if !reflect.DeepEqual(got, py["config"]) {
				t.Errorf("go %v, python %v", got, py["config"])
			}
		})
	}
}

// root 12-13: with no policy the pool keeps one standby on a box with the memory for it, and none on a small box or a team box,
// and `from` says why (frostline_warm_pool.warm_pool_config's same words).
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

// The refill is asked as Python asks it: the same request file, byte for byte, the same answer and the same refill started.
func TestTheRefillIsAskedAsPythonAsksIt(t *testing.T) {
	cases := map[string]struct {
		edit   func(rec map[string]any)
		device string
		policy string
		epoch  int
		ok     bool
	}{
		"asked":                       {edit: func(map[string]any) {}, ok: true, epoch: 3, policy: "2\n"},
		"an up began during the down": {edit: func(map[string]any) {}, ok: true, epoch: 2, policy: "2\n"},
		"the pool is off":             {edit: func(map[string]any) {}, ok: true, epoch: 3},
		"a stop that was not clean":   {edit: func(map[string]any) {}, epoch: 3, policy: "2\n"},
		"a doctor session":            {edit: func(r map[string]any) { r["doctor"] = true }, ok: true, epoch: 3, policy: "2\n"},
		"an unclaimed standby":        {edit: func(r map[string]any) { r["standby"] = map[string]any{"pid": 1} }, ok: true, epoch: 3, policy: "2\n"},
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
			canon := fmt.Sprint(tailOracle(t, map[string]any{"op": "config", "state": b.state, "policy": "/nonexistent", "now": 0})["canon"])
			s, started := b.stopper(t, filepath.Dir(canon))
			if c.policy != "" {
				mustWrite(t, s.PoolPolicy, c.policy)
			}
			epoch := c.epoch
			goPool := plain(t, s.requestRefill(t.Context(), ports.RunAs{Device: device}, rec, c.ok, &epoch))
			request := filepath.Join(dir, "pool-refill.json")
			goReq, _ := os.ReadFile(request) //nolint:gosec // the fixture
			_ = os.Remove(request)
			py := tailOracle(t, map[string]any{"op": "refill", "state": b.state, "policy": s.PoolPolicy, "now": epochS(b.now), "device": device,
				"device_dir": dir, "record": rec, "ok": c.ok, "epoch": c.epoch, "boot_id": "b-1"})
			pyReq, _ := os.ReadFile(request) //nolint:gosec // the fixture
			if !reflect.DeepEqual(goPool, py["pool"]) {
				t.Errorf("answer: go %v, python %v", goPool, py["pool"])
			}
			if !bytes.Equal(goReq, pyReq) {
				t.Errorf("request:\ngo:     %s\npython: %s", goReq, pyReq)
			}
			if !reflect.DeepEqual(plain(t, *started), plain(t, py["spawned"])) {
				t.Errorf("started: go %v, python %v", *started, py["spawned"])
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
	canon := fmt.Sprint(tailOracle(t, map[string]any{"op": "config", "state": b.state, "policy": "/nonexistent", "now": 0})["canon"])
	s, _ := b.stopper(t, filepath.Dir(canon))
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
	raw, err := os.ReadFile(filepath.Join(statelayout.AgentRoot(b.state), "services-learned.json")) //nolint:gosec // the fixture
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
