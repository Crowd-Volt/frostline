package lifecycleverbs

import (
	"cmp"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"maps"
	"math/rand/v2"
	"reflect"
	"sync"
	"testing"
	"time"

	"frostline/domain/domaintest"
	"frostline/domain/load"
)

// windowBox is a box of vcpus with devs, each a session with a launch unit of its own. A reading with a window measures cores of each
// unit; one without reads 0. It counts both.
type windowBox struct {
	h            *Admit
	minute       map[string]*load.Minute
	cores        map[string]float64
	psi, busy    float64 // the box's CPU pressure, and the share of its CPUs in use that a window measures
	own          float64 // the CPU pressure of the devices alone
	free         int64
	windows, now int
}

func newWindowBox(t *testing.T, vcpus int, docs map[string]string, cost float64) *windowBox {
	t.Helper()
	b := &windowBox{h: &Admit{}, minute: map[string]*load.Minute{}, cores: map[string]float64{}, psi: 10, busy: 1, free: 24 << 30}
	at := time.Unix(1100, 0)
	burstBox(t, b.h, docs, vcpus, cost, &at)
	read := func(window bool) func(context.Context, []load.Unit) (load.Sample, error) {
		return func(_ context.Context, units []load.Unit) (load.Sample, error) {
			s := quietBox(units)
			s.Host.VCPUs, s.Host.CPUSome, s.Host.MemAvailable, s.Host.WindowS = vcpus, b.psi, b.free, 0
			s.Host.DevicesCPUSome, s.Host.Busy = b.own, 0
			if window {
				s.Host.Busy, s.Host.WindowS = b.busy, 1
			}
			for i := range s.Units {
				u := &s.Units[i]
				if u.Minute = b.minute[u.Device]; u.Minute != nil {
					u.Predicted = &load.Prediction{Source: load.FromApp, DemandCores: cost}
				}
				if window {
					u.Cores = b.cores[u.Device]
				}
			}
			if window {
				b.windows++
			} else {
				b.now++
			}
			return s, nil
		}
	}
	b.h.Load, b.h.LoadNow = read(true), read(false)
	return b
}

func windowDoc(i int, state string) (dev, doc string) {
	dev = fmt.Sprintf("d%02d", i)
	return dev, fmt.Sprintf(`{"id":"s-%s","device":"%s","unit":"ios-linux-app-h85-I-20261214T072541Z-%06x","state":"%s","prefix":"/s/dn-aaaaaa/p",`+
		`"t_up":1099,"bound_end":1300,"supervisor_pid":4242,"supervisor_t":1099.5}`, dev, dev, i, state)
}

// An up waited a second for a window that could not change its answer (and a second time under the lock its session is written with).
// The window is taken only when a wait for CPU rests on a device that nobody has measured yet, or on a pressure that counts only
// while the CPUs are busy.
func TestAStartIsJudgedWithNoWindowUnlessOneCouldChangeTheAnswer(t *testing.T) {
	up := func(n int, state string) map[string]string {
		docs := map[string]string{}
		for i := range n {
			dev, doc := windowDoc(i, state)
			docs[dev] = doc
		}
		return docs
	}
	busy, idle := &load.Minute{Active: true, Used: 0.7}, &load.Minute{}
	for name, tc := range map[string]struct {
		minute  *load.Minute
		reason  string
		state   string
		cores   float64
		psi     float64
		busy    float64
		own     float64
		cost    float64
		devices int
		windows int
		admit   bool
	}{
		"an empty box":                            {admit: true},
		"one device just up":                      {devices: 1, admit: true},
		"twelve busy ones, measured":              {devices: 12, minute: busy, admit: true}, // 12 x 0.8 + 0.8 of 10.96
		"thirteen busy ones, measured":            {devices: 13, minute: busy, reason: "cpu"},
		"twenty idle ones, measured":              {devices: 20, minute: idle, admit: true},
		"twenty just up and idle":                 {devices: 20, windows: 1, admit: true},
		"twenty just up and busy":                 {devices: 20, cores: 0.7, windows: 1, reason: "cpu"},
		"twenty just up, the box's pressure over": {devices: 20, psi: 90, windows: 1, reason: "pressure"},
		// 5.6 + 5.6 cores of 10.96, though an active device nobody has priced counts for 0.79
		"one of a heavy app starting":                              {devices: 1, state: "launching", cost: 5.6, windows: 1, reason: "cpu"},
		"one just up, the box's pressure over":                     {devices: 1, psi: 90, windows: 1, reason: "pressure"},
		"the pressure of a group under a CPU limit, the CPUs idle": {devices: 1, psi: 90, busy: 0.4, own: 2, windows: 1, admit: true},
		"the devices themselves under a CPU limit":                 {devices: 1, psi: 90, busy: 0.4, own: 88, reason: "pressure"},
	} {
		b := newWindowBox(t, 8, up(tc.devices, cmp.Or(tc.state, "ready")), cmp.Or(tc.cost, 0.8))
		b.psi, b.busy, b.own = max(b.psi, tc.psi), cmp.Or(tc.busy, 1), tc.own
		for i := range tc.devices {
			dev, _ := windowDoc(i, "")
			b.minute[dev], b.cores[dev] = tc.minute, tc.cores
		}
		obj := ask(t, b.h, `{"for_device":"new","hold":true}`)
		reason, _ := obj["reason"].(string)
		if obj["admit"] != tc.admit || reason != tc.reason || b.windows != tc.windows || b.now != 1 {
			t.Errorf("%s: admit %v reason %q after %d windows, want %v %q after %d", name, obj["admit"], reason, b.windows, tc.admit, tc.reason, tc.windows)
		}
	}
	b := newWindowBox(t, 8, up(1, "ready"), 0.8)
	b.h.LoadNow = func(context.Context, []load.Unit) (load.Sample, error) {
		return load.Sample{}, errors.New("no /proc/stat")
	}
	if obj := ask(t, b.h, `{"for_device":"new"}`); obj["admit"] != true || b.windows != 1 {
		t.Fatalf("a reading at once that fails: want the window's answer, got %v after %d windows", obj, b.windows)
	}
}

// Whatever the box, an answer given with no window is the one a window would have given: the same start let in or the same reason.
func TestAnAnswerWithNoWindowIsTheWindowsAnswer(t *testing.T) {
	domaintest.NoneStarted(t)
	r := rand.New(rand.NewPCG(20261223, 1)) //nolint:gosec // a repeatable test
	c := rand.New(rand.NewPCG(20261223, 2)) //nolint:gosec // whose CPU limit it is, drawn apart
	states := []string{"ready", "ready", "ready", "booting", "launching", "relaunching", "launch-pending"}
	atOnce, answers := 0, map[string]int{}
	for range 600 {
		vcpus, cost := []int{4, 8, 16, 64}[r.IntN(4)], []float64{0.2, 0.79, 0.8, 2.5}[r.IntN(4)]
		docs, devs := map[string]string{}, []string{}
		for i := range r.IntN(3 * vcpus / 2) {
			dev, doc := windowDoc(i, states[r.IntN(len(states))])
			if r.IntN(5) > 0 {
				dev, doc = windowDoc(i, "ready")
			}
			docs[dev], devs = doc, append(devs, dev)
		}
		b := newWindowBox(t, vcpus, docs, cost)
		b.psi, b.free = []float64{10, 82.9, 83}[r.IntN(3)], int64(8+r.IntN(17))<<30
		b.busy, b.own = []float64{0.3, load.BusyFull, 1}[c.IntN(3)], []float64{0, 82.9, 83, 90}[c.IntN(4)]
		for _, dev := range devs {
			b.minute[dev] = []*load.Minute{nil, nil, {Active: true}, {}}[r.IntN(4)]
			b.cores[dev] = []float64{0, 0.02, load.ActiveCores, 0.7}[r.IntN(4)]
		}
		got := ask(t, b.h, `{"for_device":"new"}`)
		if b.windows == 0 {
			atOnce++
		}
		b.h.LoadNow = nil
		want := ask(t, b.h, `{"for_device":"new"}`)
		for _, key := range []string{"admit", "reason", "predicted", "preempt"} {
			if !reflect.DeepEqual(got[key], want[key]) {
				t.Fatalf("%s: %v, with a window %v\nminutes %v\ncores %v\n%d vCPUs, cost %v, psi %v, free %d", key, got[key], want[key], b.minute, b.cores, vcpus, cost, b.psi, b.free>>30)
			}
		}
		answers[fmt.Sprint(want["reason"])]++
	}
	for _, reason := range []string{"<nil>", "cpu", "pressure", "starting", "memory"} {
		if answers[reason] < 10 {
			t.Errorf("the boxes tried hardly ever answer %s: %v", reason, answers)
		}
	}
	if atOnce < 300 || atOnce == 600 {
		t.Errorf("%d of 600 answers needed no window: want most, not all", atOnce)
	}
	t.Logf("%d of 600 with no window; %v", atOnce, answers)
}

// Twelve ups that ask in the same moment, each asking again until it is let in: never more start than the pace, at any moment between
// being let in, having a session record and being ready. The records are read slowly, so an ask can hold old ones. No start is ready
// before as many as the pace are starting at once: starts of a few ms met by luck, and 3 at once was a red test (2026-12-23).
func TestTwelveAtOnceNeverStartMoreThanThePace(t *testing.T) {
	at := time.Unix(1100, 0)
	h := &Admit{Runs: func(int, uint64) bool { return true }}
	burstBox(t, h, map[string]string{}, 8, 0.5, &at)
	h.LoadNow = h.Load
	h.Load = func(context.Context, []load.Unit) (load.Sample, error) {
		return load.Sample{}, errors.New("a window was asked for")
	}
	var mu sync.Mutex
	docs, starting, most := map[string]json.RawMessage{}, 0, 0
	full := make(chan struct{})
	reached := sync.OnceFunc(func() { close(full) })
	defer time.AfterFunc(10*time.Second, reached).Stop() // a pace that is never reached ends the test too, red
	h.Sessions = func(context.Context) (map[string]json.RawMessage, error) {
		mu.Lock()
		read := maps.Clone(docs)
		mu.Unlock()
		time.Sleep(time.Duration(rand.IntN(3)) * time.Millisecond) //nolint:gosec // any delay
		return read, nil
	}
	write := func(i int, state string, by int) {
		dev, doc := windowDoc(i, state)
		mu.Lock()
		defer mu.Unlock()
		if state != "" {
			docs[dev] = json.RawMessage(doc)
		}
		starting += by
		if most = max(most, starting); most >= load.StartPace(8) {
			reached()
		}
	}
	var ups sync.WaitGroup
	for i := range 12 {
		ups.Go(func() {
			dev, _ := windowDoc(i, "")
			for {
				v, err := h.decide(t.Context(), &admitAsk{self: dev, at: at, pid: i + 1, hold: true})
				if err != nil {
					t.Error(err)
					return
				}
				if v.d.Admit {
					break
				}
				time.Sleep(time.Millisecond)
			}
			write(i, "", 1) // let in: no record yet
			time.Sleep(2 * time.Millisecond)
			write(i, "launching", 0)
			<-full
			time.Sleep(3 * time.Millisecond)
			write(i, "ready", -1)
		})
	}
	ups.Wait()
	if most != load.StartPace(8) || len(docs) != 12 {
		t.Fatalf("%d started at once on a pace of %d, %d of 12 came up", most, load.StartPace(8), len(docs))
	}
}
