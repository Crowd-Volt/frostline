package suite

import (
	"cmp"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"math"
	"os"
	"slices"
	"strconv"
	"strings"
)

// Listing is what `test xctest --list` says of a test bundle: the tests that can be read from it without a device.
type Listing struct {
	Classes  map[string]int `json:"classes"`
	Target   string         `json:"target"`
	Selected []string       `json:"selected"`
	// OwnSuites are the classes that say themselves, when they run, which tests they have.
	OwnSuites []string `json:"own_suites"`
	// SameName are the names that two classes have, of two modules: a name cannot send one of them somewhere else than the other.
	SameName []string `json:"same_name_classes"`
	// Unmatched are the names the .xctestrun chooses that the list does not have.
	Unmatched    []string `json:"only_identifiers_unmatched"`
	OnlyNamed    bool     `json:"only_named"` // the .xctestrun names the tests to run
	SwiftTesting bool     `json:"swift_testing"`
	SwiftShares  bool     `json:"swift_shares"` // the XCTest of this device host tells of Swift tests by name: each part can run a share of them
}

// class is one test class: the smallest thing a split moves, so what its class-level setUp made is there for all of its tests.
type class struct {
	name   string
	tests  []string // Class/method
	place  int      // among the sorted classes of the selection: how a part names it to the runner
	weight int64    // milliseconds by an earlier run, or its number of tests
}

// testPlan is how one suite is shared out. The same listing, the same number of shards and the same earlier times give the same plan
// on every machine: the jobs of a CI matrix each work it out for themselves.
type testPlan struct {
	own    map[string]bool // the classes that choose their tests themselves
	stays  map[string]bool // own and the classes that share a name: they run in the part that is told what not to run
	digest string          // the listing's: a part of other test products is refused by the runner
	id     string          // the whole plan's: two shards belong together when it is the same
	shards [][]int         // the classes of each shard, by place
	all    []class
	// looseWeight is what that took in the earlier run, swiftWeight what the Swift tests took that are shared out.
	looseWeight int64
	swiftWeight int64
	// loose says that something may run that no class of the list names (Swift Testing, a class whose parent is in another library, one
	// that chooses its tests itself). It runs in the one part that is told what not to run, on shard 1.
	loose bool
	// swift says that the Swift tests are shared out over all shards and devices. How many there are only a device can tell, so a part names
	// no test: it asks for every so-and-so-many-th of them.
	swift bool
	timed bool
}

// key is a test's class without its module, as the static list names it.
func key(class string) string { return class[strings.LastIndexByte(class, '.')+1:] }

// newTestPlan shares the listing's classes out over n shards: the heaviest first, each to the shard with the least so far.
func newTestPlan(l *Listing, n int, times map[string]float64) *testPlan {
	sum := sha256.Sum256([]byte(strings.Join(l.Selected, "\n")))
	p := &testPlan{digest: hex.EncodeToString(sum[:])[:16], shards: make([][]int, n), loose: !l.OnlyNamed || len(l.Unmatched) != 0,
		swift: l.SwiftTesting && l.SwiftShares && !l.OnlyNamed}
	byName := map[string][]string{}
	for _, test := range l.Selected {
		name, _, _ := strings.Cut(test, "/")
		byName[name] = append(byName[name], test)
	}
	names := make([]string, 0, len(byName))
	for name := range byName {
		names = append(names, name)
	}
	slices.Sort(names)
	// Whole milliseconds: these maps come in another order on each machine, and a sum of fractions depends on its order.
	known, all := int64(0), int64(0)
	perClass := map[string]int64{}
	for test, s := range times {
		name, _, _ := strings.Cut(test, "/")
		ms := int64(math.Round(s * 1000))
		if _, ours := byName[name]; !ours {
			if p.swift && strings.HasSuffix(test, ")") {
				p.swiftWeight += ms
			} else {
				p.looseWeight += ms
			}
			continue
		}
		perClass[name] += ms
		known, all = known+1, all+ms
	}
	p.timed = known != 0
	p.own = map[string]bool{}
	p.stays = map[string]bool{}
	for _, name := range l.OwnSuites {
		p.own[name], p.stays[name] = true, true
	}
	for _, name := range l.SameName {
		p.stays[name] = true
	}
	var free []int
	for i, name := range names {
		c := class{name: name, tests: byName[name], place: i, weight: int64(len(byName[name]))}
		if p.timed { // a class the earlier run did not have counts as so many average tests
			ms, had := perClass[name]
			if !had {
				ms = all * int64(len(c.tests)) / known
			}
			c.weight = max(1, ms)
		}
		p.all = append(p.all, c)
		if p.stays[name] {
			p.loose = true
			p.shards[0] = append(p.shards[0], i)
		} else {
			free = append(free, i)
		}
	}
	load := make([]int64, n)
	for _, i := range p.shards[0] {
		load[0] += p.all[i].weight
	}
	if p.timed {
		load[0] += p.looseWeight
	}
	p.heavyFirst(free)
	for _, i := range free {
		least := 0
		for s := range load {
			if load[s] < load[least] {
				least = s
			}
		}
		p.shards[least] = append(p.shards[least], i)
		load[least] += p.all[i].weight
	}
	for _, s := range p.shards {
		slices.Sort(s)
	}
	of := []any{p.digest, p.shards}
	if p.swift { // a machine whose XCTest cannot share them out runs all of them on shard 1: its plan is another one
		of = append(of, "swift")
	}
	whole, _ := json.Marshal(of)
	sum = sha256.Sum256(whole)
	p.id = hex.EncodeToString(sum[:])[:16]
	return p
}

func (p *testPlan) heavyFirst(places []int) {
	slices.SortStableFunc(places, func(a, b int) int {
		return cmp.Or(cmp.Compare(p.all[b].weight, p.all[a].weight), cmp.Compare(a, b))
	})
}

// part is what one call of `test xctest` runs.
type part struct {
	spec    string // the runner's --part; "" is the whole bundle
	classes []int
	weight  int64
	loose   bool // it also runs what no class of the list names
}

const (
	// firstShare is how much of its even share a device is given at once. The rest is handed out to whichever device is done first: that
	// evens out what the weights did not know. Earlier times know more than a number of tests does.
	firstShare      = 0.65
	firstShareTimed = 0.85
	// worthAStart is the least work, in milliseconds, that a second start on a device is worth: a start costs about as much.
	worthAStart = 20_000
)

// parts cuts shard s for a number of devices, in the order they are to be started.
func (p *testPlan) parts(s, devices int) []part {
	mine := p.shards[s]
	loose := p.loose && s == 0
	if len(mine) == 0 && !loose && !p.swift {
		return nil
	}
	if devices == 1 {
		return []part{p.part(mine, loose, p.share(s, 0, 1))}
	}
	var pinned []int // the classes that no name can send away stay with the part that is told what not to run
	total := int64(0)
	var free []int
	for _, i := range mine {
		total += p.all[i].weight
		if loose && p.stays[p.all[i].name] {
			pinned = append(pinned, i)
		} else {
			free = append(free, i)
		}
	}
	if loose && p.timed {
		total += p.looseWeight
	}
	swift := int64(0)
	if p.timed {
		swift = p.share(s, 0, devices).weight
		total += swift * int64(devices)
	}
	share, second := firstShare, true
	if p.timed {
		share = firstShareTimed
		second = float64(total)*(1-share)/float64(devices) >= worthAStart
	}
	if !second {
		share = 1
	}
	even := float64(total) / float64(devices)
	room := make([]float64, 0, 2*devices)
	for range devices {
		room = append(room, even*share)
	}
	if second {
		for range devices {
			room = append(room, even*(1-share))
		}
	}
	bins := make([][]int, len(room))
	bins[0] = pinned
	for _, i := range pinned {
		room[0] -= float64(p.all[i].weight)
	}
	if loose && p.timed {
		room[0] -= float64(p.looseWeight)
	}
	for d := range devices {
		room[d] -= float64(swift)
	}
	p.heavyFirst(free)
	for _, i := range free {
		most := 0
		for b := range room {
			if room[b] > room[most] {
				most = b
			}
		}
		bins[most] = append(bins[most], i)
		room[most] -= float64(p.all[i].weight)
	}
	var out []part
	for b, places := range bins {
		var of swiftShare
		if b < devices {
			of = p.share(s, b, devices)
		}
		if len(places) != 0 || b == 0 && loose || of.spec != "" {
			out = append(out, p.part(places, b == 0 && loose, of))
		}
	}
	slices.SortStableFunc(out, func(a, b part) int { return cmp.Compare(b.weight, a.weight) })
	return out
}

// isOwn is whether class i chooses its own tests.
func (p *testPlan) isOwn(i int) bool { return p.own[p.all[i].name] }

// swiftShare is which of the bundle's Swift tests a part runs.
type swiftShare struct {
	spec   string // the runner's words behind --part
	weight int64
}

// share is what device d of shard s gets of them: of the shard's tests, which are every n-th for n shards, every devices-th. So no shard has
// to know how many devices another one has.
func (p *testPlan) share(s, d, devices int) swiftShare {
	n := len(p.shards)
	if !p.swift || n*devices == 1 {
		return swiftShare{}
	}
	return swiftShare{spec: fmt.Sprintf(":swift:%d/%d", s+n*d, n*devices), weight: p.swiftWeight / int64(n*devices)}
}

func (p *testPlan) part(places []int, loose bool, swift swiftShare) part {
	places = slices.Clone(places)
	slices.Sort(places)
	out := part{classes: places, loose: loose, weight: swift.weight}
	for _, i := range places {
		out.weight += p.all[i].weight
	}
	if !loose {
		out.spec = p.digest + ":only:" + numbers(places) + swift.spec
		return out
	}
	if p.timed {
		out.weight += p.looseWeight
	}
	var others []int
	for _, c := range p.all {
		if _, here := slices.BinarySearch(places, c.place); !here {
			others = append(others, c.place)
		}
	}
	if len(others) != 0 || swift.spec != "" {
		out.spec = p.digest + ":not:" + numbers(others) + swift.spec
	}
	return out
}

// tests are the tests of the list that part must answer for. A class that chooses its own tests is not among them: what it did not run
// it did not choose.
func (p *testPlan) tests(pt *part) []string {
	var out []string
	for _, i := range pt.classes {
		if !p.isOwn(i) {
			out = append(out, p.all[i].tests...)
		}
	}
	return out
}

// numbers writes sorted places as "0-3,7".
func numbers(places []int) string {
	var out []string
	for i := 0; i < len(places); {
		j := i
		for j+1 < len(places) && places[j+1] == places[j]+1 {
			j++
		}
		text := strconv.Itoa(places[i])
		if j > i {
			text += "-" + strconv.Itoa(places[j])
		}
		out = append(out, text)
		i = j + 1
	}
	return strings.Join(out, ",")
}

const maxTimings = 64 << 20

// testTimes reads the summary.json of an earlier run: the seconds of each test, by Class/method. Unlike a suite of flows, a file that
// cannot be read is an error: a shard that went on without it would run other classes than the shards that read it.
func testTimes(file string) (map[string]float64, error) {
	if file == "" {
		return map[string]float64{}, nil
	}
	f, err := os.Open(file) // #nosec G304 -- the timings file the caller named
	if err != nil {
		return nil, fmt.Errorf("--timings: %w", err)
	}
	defer func() { _ = f.Close() }()
	data, err := io.ReadAll(io.LimitReader(f, maxTimings))
	if err != nil {
		return nil, fmt.Errorf("--timings: %w", err)
	}
	var earlier struct {
		Tests []TestRow `json:"tests"`
	}
	if err := json.Unmarshal(data, &earlier); err != nil || len(earlier.Tests) == 0 {
		return nil, fmt.Errorf("--timings %s is not the summary.json of a test run", file)
	}
	times := map[string]float64{}
	for i := range earlier.Tests {
		if t := &earlier.Tests[i]; t.Seconds != nil && *t.Seconds >= 0 {
			times[key(t.Class)+"/"+t.Name] += *t.Seconds // two classes of one name have one weight
		}
	}
	return times, nil
}
