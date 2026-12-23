package logs

import (
	"math/rand/v2"
	"regexp"
	"slices"
	"strings"
	"testing"
)

const (
	lookupHead = "2026-12-22 23:59:39.033173+0000 Hello[290:290] [AXRuntimeCommon] AX Lookup problem - errorCode:1102 " +
		"error:Unknown service name portName:'com.apple.iphone.axserver' PID:0 ("
	lookupCalls = "\t0   AXRuntime                           0x00000007a7002c14 _AXGetPortFromCache + 756\n" +
		"\t1   UIKitCore                           0x000000078621c4cc -[UIApplication _run] + 776\n" +
		"\t2   Hello                               0x00000001000824a4 $sSo21UIApplicationDelegateP5UIKitE4mainyyFZ + 128\n" +
		"\t3   ???                                 0x0000000000000001 0x0 + 1"
	lookupMessage = lookupHead + "\n" + lookupCalls + "\n)"
)

// everyReader reads a whole log with the runtime's lines left out, by each way there is to read one.
func everyReader(t *testing.T, log string, check func(t *testing.T, lines []string, hidden, lookups int64)) {
	t.Helper()
	f := memFile(log)
	live := func(o Live) func() ([]string, int64, int64, error) {
		o.Hide, o.Level = true, -1
		return func() ([]string, int64, int64, error) {
			got, err := ReadLive(f, f.Size(), &o)
			return got.Text, got.Hidden, got.Lookups, err
		}
	}
	run := func(o RunRead) func() ([]string, int64, int64, error) {
		o.Drop = RuntimeLine
		return func() ([]string, int64, int64, error) {
			got, err := ReadRun(f, &o)
			return got.Lines, got.Hidden, got.Lookups, err
		}
	}
	start := int64(0)
	for name, read := range map[string]func() ([]string, int64, int64, error){
		"live window": live(Live{}), "live cursor": live(Live{Cursor: &start}), "live tail": live(Live{Tail: 1000}),
		"run tail": run(RunRead{Tail: 1000}), "run head": run(RunRead{Head: 1000}),
	} {
		t.Run(name, func(t *testing.T) {
			t.Parallel()
			lines, hidden, messages, err := read()
			if err != nil {
				t.Fatal(err)
			}
			check(t, lines, hidden, messages)
		})
	}
}

func TestAWholeLookupMessageIsLeftOutAndCounted(t *testing.T) {
	t.Parallel()
	log := "app one\n" + lookupMessage + "\n" + lookupMessage + "\napp two\n" + lookupMessage + "\napp three\n"
	everyReader(t, log, func(t *testing.T, lines []string, hidden, messages int64) {
		t.Helper()
		if want := []string{"app one", "app two", "app three"}; !slices.Equal(lines, want) {
			t.Errorf("lines %q, want %q", lines, want)
		}
		if messages != 3 || hidden != 18 {
			t.Errorf("%d messages of %d lines, want 3 of 18", messages, hidden)
		}
	})
}

// What is no whole message of iOS's stays: the app's own list of calls, a message with another line in it, one without its start or its
// end, one about another service, and one that is longer than such a message ever is.
func TestWhatIsNoWholeLookupMessageStays(t *testing.T) {
	t.Parallel()
	for name, log := range map[string]string{
		"the app's own calls": "app: (\n" + lookupCalls + "\n)",
		"a line inside":       lookupHead + "\n" + strings.Replace(lookupCalls, "\n", "\nHello says\n", 1) + "\n)",
		"no start":            lookupCalls + "\n)\nafter",
		"no end":              "before\n" + lookupHead + "\n" + lookupCalls,
		"no end, then an app": lookupHead + "\n" + lookupCalls + "\nafter",
		"another service":     strings.Replace(lookupMessage, "axserver", "other", 1),
		"another subsystem":   strings.Replace(lookupMessage, "AXRuntimeCommon", "Hello", 1),
		"too many calls":      lookupHead + strings.Repeat("\n"+lookupCalls, 40) + "\n)",
		"two starts":          lookupHead + "\n" + lookupHead + "\nafter",
		"two ends":            ")\n)\nafter",
	} {
		t.Run(name, func(t *testing.T) {
			t.Parallel()
			everyReader(t, log+"\n", func(t *testing.T, lines []string, hidden, messages int64) {
				t.Helper()
				if got := strings.Join(lines, "\n"); got != log || hidden != 0 || messages != 0 {
					t.Errorf("%d messages, %d lines hidden, shown:\n%s", messages, hidden, got)
				}
			})
		})
	}
}

// The three ways to read agree on any mix of whole messages, parts of them and other lines.
func TestEveryReaderLeavesOutTheSameLookups(t *testing.T) {
	t.Parallel()
	pieces := []string{lookupMessage, lookupHead, lookupCalls, ")", "app: (", "app line", "darling: tick", lookupMessage}
	rng := rand.New(rand.NewPCG(1, 2)) //nolint:gosec // a test's fixed sequence
	for range 200 {
		var parts []string
		for range 1 + rng.IntN(12) {
			parts = append(parts, pieces[rng.IntN(len(pieces))])
		}
		f := memFile(strings.Join(parts, "\n") + "\n")
		forward, err := ReadRun(f, &RunRead{Head: 1000, Drop: RuntimeLine})
		if err != nil {
			t.Fatal(err)
		}
		back, err := ReadRun(f, &RunRead{Tail: 1000, Drop: RuntimeLine})
		if err != nil {
			t.Fatal(err)
		}
		live, err := ReadLive(f, f.Size(), &Live{Tail: 1000, Level: -1, Hide: true})
		if err != nil {
			t.Fatal(err)
		}
		if !slices.Equal(forward.Lines, back.Lines) || forward.Hidden != back.Hidden || forward.Lookups != back.Lookups {
			t.Fatalf("from the start %d hidden, %d messages, from the end %d and %d, of:\n%s", forward.Hidden, forward.Lookups, back.Hidden,
				back.Lookups, f)
		}
		for tail := range min(4, len(forward.Lines)) {
			last, err := ReadLive(f, f.Size(), &Live{Tail: int64(tail + 1), Level: -1, Hide: true})
			if err != nil {
				t.Fatal(err)
			}
			if want := forward.Lines[len(forward.Lines)-tail-1:]; !slices.Equal(last.Text, want) {
				t.Fatalf("the last %d lines are %q, want %q, of:\n%s", tail+1, last.Text, want, f)
			}
		}
		if !slices.Equal(live.Text, back.Lines) || live.Hidden != back.Hidden || live.Lookups != back.Lookups {
			t.Fatalf("the live log %d hidden, %d messages, a run's %d and %d, of:\n%s", live.Hidden, live.Lookups, back.Hidden, back.Lookups, f)
		}
	}
}

func TestTailCountsNoLookupLines(t *testing.T) {
	t.Parallel()
	f := memFile("app one\napp two\n" + strings.Repeat(lookupMessage+"\n", 30))
	live, err := ReadLive(f, f.Size(), &Live{Tail: 1, Level: -1, Hide: true})
	if err != nil {
		t.Fatal(err)
	}
	run, err := ReadRun(f, &RunRead{Tail: 1, Drop: RuntimeLine})
	if err != nil {
		t.Fatal(err)
	}
	if want := []string{"app two"}; !slices.Equal(live.Text, want) || !slices.Equal(run.Lines, want) {
		t.Errorf("the last line is %q of a live log and %q of a run's, want %q", live.Text, run.Lines, want)
	}
	if live.Lookups != 30 || run.Lookups != 30 {
		t.Errorf("%d and %d messages, want 30", live.Lookups, run.Lookups)
	}
}

func TestLookupsAreThereWhenAskedFor(t *testing.T) {
	t.Parallel()
	f := memFile(lookupMessage + "\n")
	all, err := ReadLive(f, f.Size(), &Live{Tail: 100, Level: -1})
	if err != nil {
		t.Fatal(err)
	}
	if got := strings.Join(all.Text, "\n"); got != lookupMessage {
		t.Errorf("without Hide: %q", got)
	}
	found, err := ReadRun(f, &RunRead{Grep: regexp.MustCompile("AX Lookup")})
	if err != nil {
		t.Fatal(err)
	}
	if found.Matches != 1 {
		t.Errorf("a pattern finds %d lines, want the message's first", found.Matches)
	}
}

func TestHiddenNoteNamesTheLookupsOnlyWhenThereAreSome(t *testing.T) {
	t.Parallel()
	const plain = "7 runtime lines (frostline-*, linux-display, darling: and their dumps) were skipped: --all shows them, --grep RE searches them"
	for lookups, want := range map[int64]string{
		0: plain,
		1: plain + `; among them 1 "AX Lookup problem" message of iOS about com.apple.iphone.axserver, which a device does not run`,
		2: plain + `; among them 2 "AX Lookup problem" messages of iOS about com.apple.iphone.axserver, which a device does not run`,
	} {
		if got := HiddenNote(7, lookups); got != want {
			t.Errorf("%d: %q, want %q", lookups, got, want)
		}
	}
}
