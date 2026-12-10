package hostfacts

import (
	"bytes"
	"encoding/xml"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"reflect"
	"runtime"
	"strings"
	"sync"
	"sync/atomic"
	"syscall"
	"testing"
	"time"

	"golang.org/x/sys/unix"

	"frostline/domain/observe"
)

// Ruling 36, rule 3: the Info.plist reader's hostile-input checklist. The bundle is guest-supplied, so each case below is
// something an app can ship or do while the look reads it. Every case must cost little, never read outside the bundle,
// and never hand back a half-read file.

func (f *appFixture) infoPath() string {
	return filepath.Join(f.dir, "expanded", "hello.app", "Info.plist")
}

// within runs one look and bounds the CPU time of the thread that ran it. Unlike wall time, that does not grow while a
// loaded box keeps the thread waiting for a CPU. The minute is only the guard against a read that blocks or never ends.
// The limits callers give are a thousand times what these small reads cost; a read of a plist near the file budget is
// held by linear instead.
func (f *appFixture) within(t *testing.T, limit time.Duration, label string) []string {
	t.Helper()
	got := f.measure(t, false, label)
	if got.cpu > limit {
		t.Fatalf("%s: the read took %v of CPU, more than %v", label, got.cpu, limit)
	}
	return got.schemes
}

// linearTimes bounds a look at a plist near the file budget by one encoding/xml token pass over the same bytes. Thread CPU
// still includes the kernel's page faults, and under -race each first write to the race detector's shadow memory is a
// copy-on-write fault that flushes the TLB (85 % of the time in ptep_clear_flush, perf on arm64). On the loaded check
// runner (12-10, load 17-32 on 8 CPUs) that flush cost up to 100 times what it costs on an idle VM, in bursts that also
// came and went on a quiet lab, so these two reads took 0.26 to 2.6 s of CPU and failed an absolute 2 s. The token pass
// reads and copies the same bytes on the same thread just before, so it pays most of the same faults: over 54 looks of each
// kind on the loaded runner and 30 on a lab, the look took a median 1.07 (one huge scheme) and 1.20 (many schemes) times
// the pass. A burst that hits the look and not its pass still lifts one try (at most 6.79: a 354 ms pass, then a 2.4 s
// look), so linear allows three tries. A look that compares each scheme with every other took 12.2 to 13.3 times the pass
// on every try, idle or loaded.
const linearTimes = 6

// linear runs one look at a plist near the file budget and bounds the CPU time of its thread by linearTimes times that of
// one token pass over the same bytes (tokenPass), made just before on the same thread. It passes on the first of three
// tries within that bound.
func (f *appFixture) linear(t *testing.T, label string) []string {
	t.Helper()
	var tries []string
	for range 3 {
		got := f.measure(t, true, label)
		ratio := float64(got.cpu) / float64(got.reference)
		if got.reference > 0 && ratio <= linearTimes {
			return got.schemes
		}
		tries = append(tries, fmt.Sprintf("%v (%.1f times %v)", got.cpu, ratio, got.reference))
	}
	t.Fatalf("%s: three reads took %s of CPU, each more than %d times one token pass over the same bytes", label,
		strings.Join(tries, ", "), linearTimes)
	return nil
}

type look struct {
	schemes        []string
	cpu, reference time.Duration
}

// measure runs one look on a locked thread and returns the CPU time that thread spent in it, and with reference, first the
// CPU time of tokenPass over the same plist.
func (f *appFixture) measure(t *testing.T, reference bool, label string) look {
	t.Helper()
	type result struct {
		err error
		look
	}
	done := make(chan result, 1)
	go func() {
		runtime.LockOSThread() // never unlocked: the thread ends with this goroutine
		got, err := f.lookOnThisThread(reference)
		done <- result{err, got}
	}()
	select {
	case got := <-done:
		if got.err != nil {
			t.Fatalf("%s: %v", label, got.err)
		}
		return got.look
	case <-time.After(time.Minute):
		t.Fatalf("%s: the read did not finish", label)
	}
	return look{}
}

// lookOnThisThread is measure's body, on the thread it locked.
func (f *appFixture) lookOnThisThread(reference bool) (look, error) {
	var got look
	start, err := threadCPU()
	if err == nil && reference {
		err = tokenPass(f.infoPath())
		passed := start
		if err == nil {
			passed, err = threadCPU()
		}
		got.reference, start = passed-start, passed
	}
	if err != nil {
		return got, err
	}
	got.schemes, _ = f.routes()
	end, err := threadCPU()
	got.cpu = end - start
	return got, err
}

// tokenPass reads path and decodes every XML token in it, the least any read of an XML plist does.
func tokenPass(path string) error {
	data, err := os.ReadFile(path) //nolint:gosec // the test's own fixture
	if err != nil {
		return fmt.Errorf("token pass: %w", err)
	}
	decoder := xml.NewDecoder(bytes.NewReader(data))
	for {
		if _, err := decoder.Token(); err != nil {
			if errors.Is(err, io.EOF) {
				return nil
			}
			return fmt.Errorf("token pass: %w", err)
		}
	}
}

func threadCPU() (time.Duration, error) {
	var ts unix.Timespec
	if err := unix.ClockGettime(unix.CLOCK_THREAD_CPUTIME_ID, &ts); err != nil {
		return 0, fmt.Errorf("thread CPU clock: %w", err)
	}
	return time.Duration(ts.Nano()), nil
}

// A huge directory: the reader opens the names it needs and never lists a directory, so a bundle or an app store with
// tens of thousands of entries costs the same as an empty one.
func TestURLRoutesDoNotListDirectories(t *testing.T) {
	f := newAppFixture(t)
	bundle := filepath.Dir(f.infoPath())
	for i := range 10_000 {
		if err := os.WriteFile(filepath.Join(bundle, fmt.Sprintf("Resource-%05d.bin", i)), nil, 0o644); err != nil { //nolint:gosec // readable by all
			t.Fatal(err)
		}
	}
	for i := range 3_000 {
		if err := os.Mkdir(filepath.Join(f.state, "frostline-apps", fmt.Sprintf("other-%04d", i)), 0o755); err != nil { //nolint:gosec // readable by all
			t.Fatal(err)
		}
	}
	if schemes := f.within(t, 2*time.Second, "huge directories"); !reflect.DeepEqual(schemes, []string{"myapp", "other"}) {
		t.Fatalf("schemes %v", schemes)
	}
}

// A huge line: one XML line of almost the whole 1 MiB budget, a single enormous scheme, and a plist of a hundred
// thousand schemes. Each stays inside the file budget, so the reply is bounded by it, and none is slow.
func TestURLRoutesBoundAHugeLine(t *testing.T) {
	f := newAppFixture(t)
	write := func(body string) {
		t.Helper()
		if err := os.WriteFile(f.infoPath(), []byte(body), 0o644); err != nil { //nolint:gosec // readable by all
			t.Fatal(err)
		}
	}
	wrap := func(inner string) string {
		return `<plist><dict><key>CFBundleURLTypes</key><array><dict><key>CFBundleURLSchemes</key><array>` + inner + `</array></dict></array></dict></plist>`
	}
	write(wrap("<string>" + strings.Repeat("a", observe.MaxPlistBytes-300) + "</string>"))
	schemes := f.linear(t, "one huge scheme")
	total := 0
	for _, s := range schemes {
		total += len(s)
	}
	if total > observe.MaxPlistBytes {
		t.Fatalf("a look can report %d bytes of schemes from a %d byte plist", total, observe.MaxPlistBytes)
	}
	var many strings.Builder
	for i := range 40_000 {
		fmt.Fprintf(&many, "<string>s%d</string>", i)
	}
	write(wrap(many.String()))
	if got := f.linear(t, "many schemes"); len(got) > observe.MaxPlistBytes {
		t.Fatalf("%d schemes", len(got))
	}
	write(wrap("<string>a<b/>c</string><string>ok</string>"))
	if got := f.within(t, time.Second, "an element inside a string"); len(got) != 0 {
		t.Fatalf("an element inside a string refuses the plist: %v", got)
	}
}

// Invalid UTF-8 in an XML plist never reaches a reply: the whole plist is refused. (The binary format is covered by the
// parser test, TestPlistParserSurvivesHostileDocuments.)
func TestURLRoutesRefuseInvalidUTF8(t *testing.T) {
	f := newAppFixture(t)
	xml := "<plist><dict><key>CFBundleURLTypes</key><array><dict><key>CFBundleURLSchemes</key><array><string>good</string><string>b\xff\xfead</string></array></dict></array></dict></plist>"
	if err := os.WriteFile(f.infoPath(), []byte(xml), 0o644); err != nil { //nolint:gosec // readable by all
		t.Fatal(err)
	}
	if got := f.within(t, time.Second, "invalid UTF-8 in XML"); len(got) != 0 {
		t.Fatalf("invalid UTF-8 in XML: %v", got)
	}
	if err := os.WriteFile(f.infoPath(), []byte(infoPlist), 0o644); err != nil { //nolint:gosec // readable by all
		t.Fatal(err)
	}
}

// Links and cycles: a symlink to itself, a directory link back to its parent, a named pipe and a directory in place of the
// file. None may block, loop or read outside the bundle.
func TestURLRoutesRefuseLinksCyclesAndNonFiles(t *testing.T) {
	f := newAppFixture(t)
	info := f.infoPath()
	bundle := filepath.Dir(info)
	swap := func(label string, arrange func() error) {
		t.Helper()
		if err := os.RemoveAll(info); err != nil {
			t.Fatal(err)
		}
		if err := arrange(); err != nil {
			t.Fatalf("%s: %v", label, err)
		}
		if got := f.within(t, time.Second, label); len(got) != 0 {
			t.Errorf("%s: schemes %v", label, got)
		}
	}
	swap("self-referencing link", func() error { return os.Symlink(info, info) })
	swap("link loop of two", func() error {
		other := filepath.Join(bundle, "Other.plist")
		_ = os.Remove(other)
		if err := os.Symlink(info, other); err != nil {
			return err //nolint:wrapcheck // test setup
		}
		return os.Symlink(other, info) //nolint:wrapcheck // test setup
	})
	swap("named pipe", func() error { return syscall.Mkfifo(info, 0o644) })
	swap("directory in place of the file", func() error { return os.Mkdir(info, 0o755) }) //nolint:gosec // readable by all
	// A directory link back up the tree in place of `expanded`.
	expanded := filepath.Join(f.dir, "expanded")
	if err := os.RemoveAll(info); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(info, []byte(infoPlist), 0o644); err != nil { //nolint:gosec // readable by all
		t.Fatal(err)
	}
	if err := os.Rename(expanded, expanded+".real"); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(f.dir, expanded); err != nil {
		t.Fatal(err)
	}
	if got := f.within(t, time.Second, "expanded linked back to its parent"); len(got) != 0 {
		t.Errorf("a directory link cycle: %v", got)
	}
}

// A file growing mid-read: a writer appends as fast as it can while the reader runs. The read is bounded by the budget
// whatever the writer does, so it ends and never returns more than the budget.
func TestURLRoutesBoundAFileThatGrowsWhileItIsRead(t *testing.T) {
	f := newAppFixture(t)
	file, err := os.OpenFile(f.infoPath(), os.O_WRONLY|os.O_APPEND, 0o644) //nolint:gosec // readable by all
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = file.Close() }()
	var stop atomic.Bool
	var writer sync.WaitGroup
	writer.Add(1)
	go func() {
		defer writer.Done()
		// The writer stops at 24 MiB, far past the 1 MiB budget but well inside a check's scratch allowance.
		chunk := []byte(strings.Repeat(" ", 64<<10))
		for written := 0; !stop.Load() && written < 24<<20; written += len(chunk) {
			if _, writeErr := file.Write(chunk); writeErr != nil {
				return
			}
		}
	}()
	defer func() { stop.Store(true); writer.Wait() }()
	type result struct {
		err  error
		size int
	}
	var before, after runtime.MemStats
	runtime.GC()
	runtime.ReadMemStats(&before)
	for i := range 200 {
		session := f.session
		done := make(chan result, 1)
		go func() {
			data, readErr := readAppPlist(t.Context(), &session)
			done <- result{readErr, len(data)}
		}()
		select {
		case got := <-done:
			if got.err == nil && got.size > observe.MaxPlistBytes {
				t.Fatalf("read %d returned %d bytes", i, got.size)
			}
		case <-time.After(3 * time.Second):
			t.Fatalf("read %d did not end while the file kept growing", i)
		}
	}
	runtime.ReadMemStats(&after)
	if per := (after.TotalAlloc - before.TotalAlloc) / 200; per > 6<<20 {
		t.Fatalf("a read of a growing file allocated %d bytes on average: the read is not bounded by the budget", per)
	}
}

// A file swapped mid-read: the path is replaced, over and over, by a link to another bundle's plist and by a different
// regular file. Every answer is the old file whole, the new file whole, or nothing; never a link's target.
func TestURLRoutesNeverFollowAFileSwappedWhileTheyRead(t *testing.T) {
	f := newAppFixture(t)
	info := f.infoPath()
	evil := filepath.Join(t.TempDir(), "evil.plist")
	if err := os.WriteFile(evil, []byte(strings.ReplaceAll(infoPlist, "MyApp", "evil")), 0o644); err != nil { //nolint:gosec // readable by all
		t.Fatal(err)
	}
	replacement := strings.ReplaceAll(infoPlist, "MyApp", "swapped")
	var stop atomic.Bool
	var swapper sync.WaitGroup
	swapper.Add(1)
	go func() {
		defer swapper.Done()
		for i := 0; !stop.Load(); i++ {
			tmp := info + ".tmp"
			_ = os.Remove(tmp)
			if i%2 == 0 {
				_ = os.Symlink(evil, tmp)
			} else if os.WriteFile(tmp, []byte(replacement), 0o644) != nil { //nolint:gosec // readable by all
				continue
			}
			_ = os.Rename(tmp, info)
		}
	}()
	defer func() { stop.Store(true); swapper.Wait() }()
	seen := map[string]int{}
	for range 400 {
		schemes := f.within(t, 2*time.Second, "swapped file")
		key := strings.Join(schemes, ",")
		seen[key]++
		if strings.Contains(key, "evil") {
			t.Fatalf("followed a swapped-in link: %v", schemes)
		}
		if key != "" && key != "myapp,other" && key != "other,swapped" {
			t.Fatalf("a half-read or foreign answer: %q", key)
		}
	}
	t.Logf("answers over the run: %v", seen)
}
