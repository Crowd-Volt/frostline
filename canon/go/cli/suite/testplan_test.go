package suite

import (
	"fmt"
	"math/rand/v2"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"testing"
)

// bundle is a listing of n classes of uneven length.
func bundle(n int) *Listing {
	l := &Listing{Target: "T", Classes: map[string]int{}}
	for i := range n {
		name := fmt.Sprintf("C%03dTests", i)
		l.Classes[name] = 1 + i*7%5
		for k := range l.Classes[name] {
			l.Selected = append(l.Selected, fmt.Sprintf("%s/test%d", name, k))
		}
	}
	return l
}

// placesOf reads the runner's words for a part back ("0-3,7").
func placesOf(t *testing.T, text string) []int {
	t.Helper()
	var out []int
	for piece := range strings.SplitSeq(text, ",") {
		first, last, isRange := strings.Cut(piece, "-")
		a, err := strconv.Atoi(first)
		if err != nil {
			t.Fatalf("%q: %v", text, err)
		}
		b := a
		if isRange {
			if b, err = strconv.Atoi(last); err != nil {
				t.Fatalf("%q: %v", text, err)
			}
		}
		for ; a <= b; a++ {
			out = append(out, a)
		}
	}
	return out
}

// ranBy is how often each class runs when every part of every shard is run as its words say, and how many parts run what the list cannot name.
func ranBy(t *testing.T, p *testPlan, devices int) (map[int]int, int) {
	t.Helper()
	ran, rest := map[int]int{}, 0
	for s := range p.shards {
		for _, pt := range p.parts(s, devices) {
			var places []int
			switch fields := strings.Split(pt.spec, ":"); {
			case pt.spec == "": // the whole bundle
				rest++
				for i := range p.all {
					places = append(places, i)
				}
			case fields[1] == "not":
				rest++
				left := placesOf(t, fields[2])
				for i := range p.all {
					if !slices.Contains(left, i) {
						places = append(places, i)
					}
				}
			default:
				places = placesOf(t, fields[2])
			}
			if !slices.Equal(places, pt.classes) {
				t.Fatalf("part %q runs %v and answers for %v", pt.spec, places, pt.classes)
			}
			for _, i := range places {
				ran[i]++
			}
		}
	}
	return ran, rest
}

func TestEveryClassRunsOnceOverAllShardsAndParts(t *testing.T) {
	for _, n := range []int{1, 2, 7, 60} {
		for _, shards := range []int{1, 2, 3, 9} {
			for devices := 1; devices <= MaxDevices; devices++ {
				for _, timed := range []bool{false, true} {
					l := bundle(n)
					l.OwnSuites = []string{"C000Tests"}
					times := map[string]float64{}
					if timed {
						for i, test := range l.Selected {
							times[test] = float64(i%13) * 3
						}
						times["SwiftTesting/adds()"] = 30
					}
					ran, rest := ranBy(t, newTestPlan(l, shards, times), devices)
					if len(ran) != n || rest != 1 {
						t.Fatalf("%d classes, %d shards, %d devices, timed %v: %d classes ran, %d parts run the unnamed", n, shards, devices, timed, len(ran), rest)
					}
					for i, times := range ran {
						if times != 1 {
							t.Fatalf("%d classes, %d shards, %d devices: class %d ran %d times", n, shards, devices, i, times)
						}
					}
				}
			}
		}
	}
}

// swiftBy is how often each of 50 Swift tests runs over all shards, whose jobs have DEVICES devices each, as the parts' words say.
func swiftBy(t *testing.T, p *testPlan, devices func(shard int) int) []int {
	t.Helper()
	ran := make([]int, 50)
	for s := range p.shards {
		for _, pt := range p.parts(s, devices(s)) {
			_, share, named := strings.Cut(pt.spec, ":swift:")
			k, n := 0, 1
			if named {
				if _, err := fmt.Sscanf(share, "%d/%d", &k, &n); err != nil {
					t.Fatalf("%q: %v", pt.spec, err)
				}
			} else if strings.Contains(pt.spec, ":only:") {
				continue
			}
			for i := k; i < len(ran); i += n {
				ran[i]++
			}
		}
	}
	return ran
}

func TestEverySwiftTestRunsOnceOverAllShardsAndDevices(t *testing.T) {
	for _, classes := range []int{0, 1, 7, 60} {
		for _, shards := range []int{1, 2, 5} {
			for devices := 1; devices <= MaxDevices; devices++ {
				for _, shares := range []bool{false, true} {
					l := bundle(classes)
					l.SwiftTesting, l.SwiftShares = true, shares
					p := newTestPlan(l, shards, map[string]float64{"C000Tests/test0": 3, "Cart/adds()": 40})
					// the jobs of a matrix need not have the same number of devices
					for i, times := range swiftBy(t, p, func(s int) int { return 1 + (devices+s)%MaxDevices }) {
						if times != 1 {
							t.Fatalf("%d classes, %d shards, %d devices, shared %v: Swift test %d ran %d times", classes, shards, devices, shares, i, times)
						}
					}
				}
			}
		}
	}
	l := bundle(0)
	l.SwiftTesting, l.SwiftShares = true, true
	if got := len(newTestPlan(l, 1, nil).parts(0, 3)); got != 3 {
		t.Errorf("a bundle of Swift tests alone has %d parts for 3 devices", got)
	}
	one := newTestPlan(l, 2, nil).id
	if l.SwiftShares = false; newTestPlan(l, 2, nil).id == one {
		t.Error("a machine that shares the Swift tests out and one that does not have the same plan: their shards would be put together")
	}
	if l.OnlyNamed, l.SwiftShares = true, true; newTestPlan(l, 1, nil).swift {
		t.Error("a selection by names is shared out as if it were every test")
	}
}

// A CI matrix has no server: each job works the plan out for itself, whatever order the listing or the maps come in.
func TestThePlanIsTheSameOnEveryMachine(t *testing.T) {
	times := map[string]float64{}
	for i, test := range bundle(40).Selected {
		times[test] = float64(i%7) + 0.1*float64(i%3)
	}
	want := newTestPlan(bundle(40), 4, times)
	for range 20 {
		got := newTestPlan(bundle(40), 4, times)
		if got.id != want.id || fmt.Sprint(got.shards) != fmt.Sprint(want.shards) {
			t.Fatalf("plan %s %v, then %s %v", want.id, want.shards, got.id, got.shards)
		}
	}
	other := bundle(40)
	other.Selected = other.Selected[1:]
	if newTestPlan(other, 4, times).id == want.id || newTestPlan(bundle(40), 5, times).id == want.id || newTestPlan(bundle(40), 4, nil).id == want.id {
		t.Error("another suite, another number of shards or other times has the same plan id: shards of two plans would be put together")
	}
}

// The times of a class are added up out of a map, whose order is another one on each machine, and a sum of fractions depends on it. Here every
// class adds up to half a millisecond exactly, where the last bit decides how it is rounded, and so which class goes first.
func TestThePlanDoesNotHangOnTheOrderOfASum(t *testing.T) {
	l, times := &Listing{Target: "T"}, map[string]float64{}
	random := rand.New(rand.NewPCG(1, 2)) //nolint:gosec // the same numbers in every run
	for i := range 60 {
		left := 100_005 + 10*(i%2) // tenths of a millisecond
		for k := range 9 {
			id := fmt.Sprintf("C%03dTests/test%d", i, k)
			some := left
			if k < 8 {
				some = random.IntN(left / 2)
			}
			left -= some
			l.Selected, times[id] = append(l.Selected, id), float64(some)/10_000
		}
	}
	l.Selected = append(l.Selected, "NewTests/test0", "NewTests/test1") // no time of its own: so many average tests
	want := newTestPlan(l, 7, times)
	for n := range 300 {
		again := make(map[string]float64, n)
		for id, s := range times {
			again[id] = s
		}
		if got := newTestPlan(l, 7, again); got.id != want.id {
			t.Fatalf("plan %s, and the %dth time %s", want.id, n+2, got.id)
		}
	}
}

func TestEarlierTimesBalanceTheShards(t *testing.T) {
	l, times := bundle(30), map[string]float64{}
	for _, test := range l.Selected {
		times[test] = 1
	}
	times["C004Tests/test0"] = 60 // one long class among short ones
	p := newTestPlan(l, 3, times)
	load := make([]int64, 3)
	for s, places := range p.shards {
		for _, i := range places {
			load[s] += p.all[i].weight
		}
		if slices.Contains(places, 4) && len(places) != 1 {
			t.Errorf("the long class shares its shard with %d others: %v", len(places)-1, places)
		}
	}
	if d := load[1] - load[2]; load[0] < 60_000 || d > 5000 || d < -5000 {
		t.Errorf("loads %v", load)
	}
}

func TestAnXctestrunThatNamesItsTestsHasNothingUnnamed(t *testing.T) {
	l := bundle(6)
	l.OnlyNamed = true
	if _, rest := ranBy(t, newTestPlan(l, 2, nil), 2); rest != 0 {
		t.Error("a part runs what the .xctestrun does not name")
	}
	l.Unmatched = []string{"GoneTests"} // the list does not know it, so one part has to take it
	if _, rest := ranBy(t, newTestPlan(l, 2, nil), 2); rest != 1 {
		t.Error("a name that the list does not have runs nowhere")
	}
}

func TestMoreShardsThanClassesLeavesShardsEmpty(t *testing.T) {
	l := bundle(2)
	l.OnlyNamed = true
	p := newTestPlan(l, 5, nil)
	empty := 0
	for s := range p.shards {
		if len(p.parts(s, 3)) == 0 {
			empty++
		}
	}
	if empty != 3 {
		t.Errorf("%d empty shards, want 3", empty)
	}
}

// A second start on a device costs about 20 s: with earlier times that say a part is shorter, each device starts once.
func TestAShortSuiteStartsEachDeviceOnce(t *testing.T) {
	l, times := bundle(24), map[string]float64{}
	for _, test := range l.Selected {
		times[test] = 1
	}
	if got := len(newTestPlan(l, 1, times).parts(0, 4)); got != 4 {
		t.Errorf("a suite of a minute on 4 devices has %d parts, want 4", got)
	}
	for test := range times {
		times[test] = 60
	}
	if got := len(newTestPlan(l, 1, times).parts(0, 4)); got != 8 {
		t.Errorf("a suite of an hour on 4 devices has %d parts, want 8", got)
	}
}

func TestTimingsThatCannotBeReadAreRefused(t *testing.T) {
	dir := t.TempDir()
	for name, body := range map[string]string{"broken.json": "{", "flows.json": `{"flows":[]}`} {
		file := filepath.Join(dir, name)
		if err := os.WriteFile(file, []byte(body), 0o600); err != nil {
			t.Fatal(err)
		}
		if _, err := testTimes(file); err == nil {
			t.Errorf("%s was taken: this shard would run other classes than the others", name)
		}
	}
	if _, err := testTimes(filepath.Join(dir, "missing.json")); err == nil {
		t.Error("a missing file was taken")
	}
	file := filepath.Join(dir, "good.json")
	if err := os.WriteFile(file, []byte(`{"tests":[{"class":"App.ATests","name":"testA","seconds":2.5},{"class":"ATests","name":"testB","seconds":null}]}`), 0o600); err != nil {
		t.Fatal(err)
	}
	if times, err := testTimes(file); err != nil || len(times) != 1 || times["ATests/testA"] != 2.5 {
		t.Errorf("%v %v", times, err)
	}
}
