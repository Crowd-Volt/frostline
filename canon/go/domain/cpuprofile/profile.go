// Package cpuprofile turns what the app's sampler saw (runtime/linux-ui-observer/cpu_profile.m) into an answer: which of the app's
// functions used the CPU, and what held its main thread up.
package cpuprofile

import (
	"bytes"
	"cmp"
	"encoding/json"
	"errors"
	"fmt"
	"maps"
	"math"
	"regexp"
	"slices"
	"strings"
)

// seen is the sampler's answer as it writes it.
type seen struct { //nolint:govet // wire order
	MS        float64                          `json:"ms"`
	CPUMS     float64                          `json:"cpu_ms"` // of the whole app but the sampler, with the threads that were never counted by themselves
	Ticks     int64                            `json:"ticks"`
	Looks     int64                            `json:"looks"`
	Missed    int64                            `json:"missed"`
	SpentMS   float64                          `json:"spent_ms"`
	Functions []pair[string, int]              `json:"functions"` // name, library
	Libraries []pair[string, bool]             `json:"libraries"` // name, whether it is the app's
	Stacks    []stack                          `json:"stacks"`
	LeftOut   int64                            `json:"left_out"`
	Threads   map[string]pair[string, float64] `json:"threads"` // number -> name, ms of CPU
	Main      string                           `json:"main"`
	Stalls    []pair[float64, float64]         `json:"stalls"` // since when, how long
	Full      bool                             `json:"full"`
	TimedOut  bool                             `json:"timed_out"`
}

// pair is a JSON array of two.
type pair[A, B any] struct {
	A A
	B B
}

func (p *pair[A, B]) UnmarshalJSON(data []byte) error {
	return json.Unmarshal(data, &[]any{&p.A, &p.B}) //nolint:wrapcheck // the decoder's own words
}

// stack is one chain of callers, innermost first, and how often it was seen.
type stack struct {
	thread string
	frames []int
	times  []float64 // when, for the main thread
	count  float64
	held   bool // the thread did not run: it held the main loop up
}

func (s *stack) UnmarshalJSON(data []byte) error {
	var thread json.Number
	err := json.Unmarshal(data, &[]any{&thread, &s.held, &s.frames, &s.count, &s.times})
	s.thread = thread.String()
	return err //nolint:wrapcheck // the decoder's own words
}

// Function is one of the app's functions in the answer. Shares are in 100 of the app's CPU time.
type Function struct {
	Name    string  `json:"name"`
	Library string  `json:"library"`
	Itself  float64 `json:"itself"` // its own work and the system's functions it called
	All     float64 `json:"all"`    // also what it called in the app
	Looks   int64   `json:"looks"`
}

// Share is a part of the CPU time.
type Share struct {
	Name    string  `json:"name"`
	Library string  `json:"library,omitempty"`
	Share   float64 `json:"share"`
}

// Stall is a time in which the main thread answered nothing.
type Stall struct { //nolint:govet // wire order
	AtMS int64 `json:"at_ms"`
	MS   int64 `json:"ms"`
	// In is the app's function it was in most of the time, "" when only the system's were there; Waits says that it waited there and did not work.
	In    string   `json:"in,omitempty"`
	Waits bool     `json:"waits"`
	Stack []string `json:"stack,omitempty"` // the callers of the look seen most, innermost first
}

// Report is the answer.
type Report struct { //nolint:govet // wire order
	Seconds    float64    `json:"seconds"`
	CPUSeconds float64    `json:"cpu_seconds"`
	Looks      int64      `json:"looks"`
	Functions  []Function `json:"functions"`
	Stalls     []Stall    `json:"stalls"`
	Threads    []Share    `json:"threads"`
	// System is the share with none of the app's functions above it, by the library it was in.
	System []Share `json:"system"`
	// Inside is where the time was spent in truth, the system's functions too.
	Inside []Share `json:"inside"`
	// FrostlineSeconds is CPU time in which Frostline read the app's screen; no other number here has it.
	FrostlineSeconds float64  `json:"frostline_seconds,omitempty"`
	Notes            []string `json:"notes,omitempty"`
	folded           map[string]float64
}

var (
	entry = regexp.MustCompile(`^(static \w+(\.\w+)*\.)?(\$main\(\)|main(\(\))?|__debug_main_executable_dylib_entry_point)$|^@main`)
	// wait is where a thread stands that waits; the second line is how Frostline's system library does it.
	wait = regexp.MustCompile(`^(mach_msg|__psynch|semaphore_|__semwait|__ulock_wait|kevent|__workq_kernreturn|__select|__read|poll|__sigsuspend|swtch_pri|thread_switch|_*nanosleep|__recvfrom|__wait4|_dispatch_sema|_pthread_cond_wait|start_wqthread|thread_start)` +
		`|^(__linux_(epoll_p?wait|futex|p?poll|p?select|(clock_)?nanosleep|rt_sigsuspend|rt_sigtimedwait)|sem_down|dserver_rpc_hooks_receive_message)`)
	// handsOn is where Frostline stands in front of a system function and only hands on: what runs below it is the app's own work.
	handsOn = regexp.MustCompile(`^__CFRunLoopDoObservers$|[ :](sendEvent:|layoutSubviews|viewWillAppear:|becomeFirstResponder|willMove\w+:|displayLinkWithTarget:selector:|setPreferredFrame\w+:|resume)\]$`)
	// passesOn are Frostline's own functions that stand around the app's work and do none of their own (runtime/app-runner: press_ledger.h,
	// press_answer.h, text_input.m), by their names in the library.
	passesOn = []string{"__fl_press_counted_block_block_invoke", "fl_press_work", "fl_press_thread", "ax_host_view_will_appear"}
	// helper is what everybody calls: it counts for the library that called it.
	helper = regexp.MustCompile(`^(lib(system_|objc|swift|dispatch|c\+\+|icu|xpc)|CoreFoundation$|Foundation$|Linux|Frostline|\?)`)
)

const (
	kernel    = "libsystem_kernel.dylib"
	listed    = 40
	fewLooks  = 30
	stallKept = 20
	stackKept = 24
)

// ErrNoLooks is an answer that is no profile.
var ErrNoLooks = errors.New("the app's answer is no profile")

// Read judges a sampler's answer.
func Read(raw []byte) (*Report, error) {
	var s seen
	decoder := json.NewDecoder(bytes.NewReader(raw))
	if err := decoder.Decode(&s); err != nil {
		return nil, fmt.Errorf("%w: %w", ErrNoLooks, err)
	}
	if !s.sane() {
		return nil, ErrNoLooks
	}
	for i := range s.Stacks {
		for _, f := range s.Stacks[i].frames {
			if f < 0 || f >= len(s.Functions) {
				return nil, ErrNoLooks
			}
		}
	}
	for i := range s.Libraries {
		s.Libraries[i].A = Clip(s.Libraries[i].A)
	}
	for id, t := range s.Threads {
		t.A = Clip(t.A)
		s.Threads[id] = t
	}
	return newJudge(&s).report(), nil
}

// What the sampler sends at most (runtime/linux-ui-observer/cpu_profile.m: STACKS, DEEP, STALLS, KNOWN), and of its functions and of the
// lines made of them more than any app has.
const (
	stacksMost    = 6000
	deepMost      = 256
	stallsMost    = 256
	threadsMost   = 1024
	functionsMost = 1 << 16
	timesMost     = 600 * 250 // of the main thread's looks: LONGEST_S at the highest rate
	foldedMost    = 32 << 20
)

// sane says that the answer is one that the sampler can have written. It comes from the app's process, and an app can write another: lists
// that are long enough to keep the service busy for minutes, or times that are none.
func (s *seen) sane() bool {
	time := func(ms float64) bool { return ms >= 0 && ms < 1e12 }
	if len(s.Stacks) > stacksMost || len(s.Stalls) > stallsMost || len(s.Threads) > threadsMost || len(s.Functions) > functionsMost ||
		!time(s.MS) || !time(s.CPUMS) || !time(s.SpentMS) {
		return false
	}
	for _, t := range s.Threads {
		if !time(t.B) {
			return false
		}
	}
	times := 0
	for i := range s.Stacks {
		k := &s.Stacks[i]
		if times += len(k.times); times > timesMost || len(k.frames) > deepMost || !(k.count > 0 && k.count < 1e12) {
			return false
		}
	}
	return !slices.ContainsFunc(s.Stalls, func(at pair[float64, float64]) bool { return !time(at.A) || !time(at.B) })
}

type judge struct {
	*seen
	names []string // short
	// What each function is, asked once of each: one stands in thousands of looks.
	authors, waiting, hands, passes []bool
	folded                          int // bytes of the lines so far
}

func newJudge(s *seen) *judge {
	n := len(s.Functions)
	j := &judge{seen: s, names: make([]string, n), authors: make([]bool, n), waiting: make([]bool, n), hands: make([]bool, n), passes: make([]bool, n)}
	for i, f := range s.Functions {
		j.names[i] = Short(f.A, strings.TrimSuffix(j.library(i), ".debug.dylib"))
		j.authors[i] = f.B >= 0 && f.B < len(s.Libraries) && s.Libraries[f.B].B && j.names[i] != glue && !entry.MatchString(j.names[i])
		j.waiting[i], j.hands[i] = wait.MatchString(j.names[i]), handsOn.MatchString(j.names[i])
		j.passes[i] = j.frostlines(i) && slices.Contains(passesOn, j.names[i])
	}
	return j
}

func (j *judge) library(f int) string {
	if k := j.Functions[f].B; k >= 0 && k < len(j.Libraries) {
		return j.Libraries[k].A // Read has made it plain
	}
	return "?"
}

// apps says that f is a function that the app's author wrote: neither the program's beginning nor the compiler's glue.
func (j *judge) apps(f int) bool { return j.authors[f] }

func (j *judge) frostlines(f int) bool {
	lib := j.library(f)
	return lib == "LinuxUIObserver.dylib" || lib == "LinuxAXLookup.dylib"
}

// waits says that the thread had gone to wait between Linux's word and the look.
func (j *judge) waits(frames []int) bool {
	for i, f := range frames[:min(len(frames), 10)] {
		if i > 0 && j.library(f) != kernel {
			return false
		}
		if j.waiting[f] {
			return true
		}
	}
	return false
}

// ours says that Frostline read the screen there, for a look or a tap by name: the innermost of its functions decides.
func (j *judge) ours(frames []int) bool {
	k := slices.IndexFunc(frames, j.frostlines)
	return k >= 0 && (k == 0 || !j.hands[frames[k-1]]) && !j.passes[frames[k]]
}

// callers are the frames without those of Frostline's that only pass on.
func (j *judge) callers(frames []int) []int {
	return slices.DeleteFunc(slices.Clone(frames), func(f int) bool { return j.passes[f] })
}

func tenth(x float64) float64 { return math.Round(10*x) / 10 }
func cent(x float64) float64  { return math.Round(100*x) / 100 }

// report divides each thread's CPU time, Linux's own count, among the chains it was seen in.
func (j *judge) report() *Report {
	met := map[string]float64{} // looks at work per thread
	for i := range j.Stacks {
		if s := &j.Stacks[i]; !s.held && !j.waits(s.frames) {
			met[s.thread] += s.count
		}
	}
	var total, mine, unseen float64
	for id, t := range j.Threads {
		if total += t.B; met[id] == 0 {
			unseen += t.B
		}
	}
	if short := j.CPUMS - total; short > 0 { // threads that came and went between two counts
		total += short
		unseen += short
	}
	worth := func(s *stack) float64 { return j.Threads[s.thread].B * s.count / met[s.thread] }
	itself, all, looks, threads, system, inside := map[int]float64{}, map[int]float64{}, map[int]float64{}, map[string]float64{}, map[string]float64{}, map[int]float64{}
	out := &Report{Seconds: cent(j.MS / 1000), folded: map[string]float64{}}
	for i := range j.Stacks {
		s := &j.Stacks[i]
		if s.held || len(s.frames) == 0 || j.waits(s.frames) {
			continue
		}
		w := worth(s)
		if j.ours(s.frames) {
			mine += w
			continue
		}
		out.Looks += int64(s.count)
		threads[s.thread] += w
		inside[s.frames[0]] += w
		if j.folded < foldedMost {
			line := j.line(s)
			j.folded += len(line)
			out.folded[line] += w
		} else {
			j.Full = true
		}
		first, counted := true, map[int]bool{}
		for _, f := range s.frames {
			if !j.apps(f) {
				continue
			}
			if first {
				itself[f] += w
				looks[f] += s.count
				first = false
			}
			if !counted[f] {
				all[f] += w
				counted[f] = true
			}
		}
		if first {
			system[j.worker(s.frames)] += w
		}
	}
	left := total - mine
	share := func(x float64) float64 {
		if left <= 0 {
			return 0
		}
		return tenth(100 * x / left)
	}
	out.CPUSeconds, out.FrostlineSeconds = cent(left/1000), cent(mine/1000)
	out.Functions = []Function{}
	for f, w := range all {
		out.Functions = append(out.Functions, Function{Name: j.names[f], Library: j.library(f), Itself: share(itself[f]), All: share(w), Looks: int64(looks[f])})
	}
	slices.SortFunc(out.Functions, func(a, b Function) int {
		return cmp.Or(cmp.Compare(b.Itself, a.Itself), cmp.Compare(b.All, a.All), strings.Compare(a.Name, b.Name))
	})
	out.Functions = slices.DeleteFunc(out.Functions, func(f Function) bool { return f.Itself < .1 && f.All < 1 })
	out.Functions = out.Functions[:min(len(out.Functions), listed)]
	out.Threads = shares(threads, func(id string) Share { return Share{Name: j.thread(id), Share: share(threads[id])} })
	out.System = shares(system, func(lib string) Share { return Share{Name: lib, Share: share(system[lib])} })
	out.Inside = shares(inside, func(f int) Share { return Share{Name: j.names[f], Library: j.library(f), Share: share(inside[f])} })
	out.Stalls = j.stalls()
	j.notes(out, share(unseen))
	return out
}

// shares are the parts of by that count, the largest first.
func shares[K cmp.Ordered](by map[K]float64, of func(K) Share) []Share {
	out := []Share{}
	for _, k := range slices.SortedFunc(maps.Keys(by), func(a, b K) int { return cmp.Or(cmp.Compare(by[b], by[a]), cmp.Compare(a, b)) }) {
		if s := of(k); s.Share >= .5 && len(out) < 20 {
			out = append(out, s)
		}
	}
	return out
}

func (j *judge) thread(id string) string {
	if name := j.Threads[id].A; name != "" {
		return name
	}
	return "thread " + id
}

// worker is the library that the work was done for: the innermost that is not everybody's helper.
func (j *judge) worker(frames []int) string {
	for _, f := range frames {
		if lib := j.library(f); !helper.MatchString(lib) && !j.Libraries[max(0, j.Functions[f].B)].B {
			return lib
		}
	}
	return j.library(frames[0])
}

// line is a chain in the form that flame graph tools read: the outermost caller first.
func (j *judge) line(s *stack) string {
	parts := []string{strings.ReplaceAll(j.thread(s.thread), ";", ",")}
	for _, f := range slices.Backward(j.callers(s.frames)) {
		parts = append(parts, strings.ReplaceAll(j.names[f], ";", ","))
	}
	return strings.Join(parts, ";")
}

// Folded is every chain with its milliseconds, one to a line: speedscope and flamegraph.pl read it.
func (r *Report) Folded() []byte {
	var out bytes.Buffer
	for _, line := range slices.Sorted(maps.Keys(r.folded)) {
		if ms := int64(math.Round(r.folded[line])); ms > 0 {
			fmt.Fprintf(&out, "%s %d\n", line, ms)
		}
	}
	return out.Bytes()
}

func (j *judge) stalls() []Stall {
	out := []Stall{}
	type look struct {
		waits, ours bool
		app         int // the innermost frame of the app's
	}
	looks := make([]look, len(j.Stacks))
	for i := range j.Stacks {
		if s := &j.Stacks[i]; s.thread == j.Main && len(s.times) != 0 {
			looks[i] = look{j.waits(s.frames), j.ours(s.frames), slices.IndexFunc(s.frames, j.apps)}
		}
	}
	for _, at := range j.Stalls {
		in, stacks := map[int]float64{}, map[int]float64{}
		var n, waits, ours float64
		for i := range j.Stacks {
			s := &j.Stacks[i]
			if s.thread != j.Main {
				continue
			}
			for _, t := range s.times {
				if t < at.A || t > at.A+at.B {
					continue
				}
				n++
				stacks[i]++
				if looks[i].waits {
					waits++
				}
				if looks[i].ours {
					ours++
				}
				if k := looks[i].app; k >= 0 {
					in[s.frames[k]]++
				}
			}
		}
		if n > 0 && ours > n/2 { // Frostline's own reading held it up
			continue
		}
		stall := Stall{AtMS: int64(at.A), MS: int64(at.B), Waits: waits > n/2}
		if f, ok := most(in); ok {
			stall.In = j.names[f]
		}
		if i, ok := most(stacks); ok {
			callers := j.callers(j.Stacks[i].frames)
			for _, f := range callers[:min(len(callers), stackKept)] {
				stall.Stack = append(stall.Stack, j.names[f])
			}
		}
		out = append(out, stall)
	}
	slices.SortStableFunc(out, func(a, b Stall) int { return cmp.Compare(b.MS, a.MS) })
	out = out[:min(len(out), stallKept)]
	slices.SortFunc(out, func(a, b Stall) int { return cmp.Compare(a.AtMS, b.AtMS) })
	return out
}

func most(of map[int]float64) (best int, ok bool) {
	for _, k := range slices.Sorted(maps.Keys(of)) {
		if !ok || of[k] > of[best] {
			best, ok = k, true
		}
	}
	return best, ok
}

func (j *judge) notes(r *Report, unseen float64) {
	say := func(format string, args ...any) { r.Notes = append(r.Notes, fmt.Sprintf(format, args...)) }
	if r.Looks < fewLooks {
		say("only %d looks met the app at work: do not trust a single number. Profile while it works, or for longer", r.Looks)
	}
	if unseen >= 5 {
		say("%g %% of the CPU time is of threads that ran only for moments and were never met", unseen)
	}
	if part := r.FrostlineSeconds / (r.FrostlineSeconds + r.CPUSeconds); part >= .25 {
		say("%.0f %% of the CPU time was spent in Frostline's own functions (frostline_seconds): no other number here has it", 100*part)
	}
	if slower := 300 * j.SpentMS / max(1, j.MS); slower > 5 {
		say("looking slowed the app by up to %.0f %%: a lower --rate disturbs less", slower)
	}
	if j.Full || j.LeftOut > 0 {
		say("too much for one answer: some looks are missing")
	}
	if j.TimedOut {
		say("it ended by itself: nobody stopped it")
	}
}
