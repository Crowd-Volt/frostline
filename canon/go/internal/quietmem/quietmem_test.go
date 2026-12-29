package quietmem

import (
	"os"
	"regexp"
	"runtime"
	"strconv"
	"testing"
)

// Memory goes back once after a burst, when some looks in a row found nothing going on, and not again before another burst.
func TestMemoryGoesBackOnceAfterEachBurst(t *testing.T) {
	var bytes uint64
	given := 0
	k := &Keeper{allocated: func() uint64 { return bytes }, giveBack: func() { given++ }}
	look := func(times int, each uint64) {
		for range times {
			bytes += each
			k.Look()
		}
	}
	look(6, 100) // it never did anything: nothing to give back
	if given != 0 {
		t.Fatalf("given back %d times by a process that did nothing", given)
	}
	look(4, 20<<20)
	if given != 0 {
		t.Fatal("given back while it worked")
	}
	look(calmLooks-1, 100)
	if given != 0 {
		t.Fatal("given back at the first quiet look")
	}
	look(1, 100)
	if given != 1 {
		t.Fatalf("given back %d times after the burst, want once", given)
	}
	look(50, 100)
	if given != 1 {
		t.Fatalf("given back %d times without another burst", given)
	}
	look(1, 20<<20)
	look(calmLooks, 100)
	if given != 2 {
		t.Fatalf("given back %d times after two bursts", given)
	}
}

// burst takes 64 MiB, touches them and lets them go. It says how much the process held with them.
func burst(t *testing.T) int {
	held := make([][]byte, 0, 64)
	for range 64 {
		b := make([]byte, 1<<20)
		for i := 0; i < len(b); i += 4096 {
			b[i] = 1
		}
		held = append(held, b)
	}
	high := anonymous(t)
	runtime.KeepAlive(held)
	return high
}

// What a burst left behind is really gone from the process.
func TestAQuietProcessIsSmallAgain(t *testing.T) {
	k := New()
	k.Look()
	high := burst(t)
	for range calmLooks + 1 {
		k.Look()
	}
	if low := anonymous(t); high-low < 48<<10 {
		t.Fatalf("held %d KiB in the burst and %d KiB after it: it did not go back", high, low)
	}
}

func anonymous(t *testing.T) int {
	t.Helper()
	status, err := os.ReadFile("/proc/self/status")
	if err != nil {
		t.Skip("no /proc")
	}
	m := regexp.MustCompile(`RssAnon:\s+(\d+) kB`).FindSubmatch(status)
	if m == nil {
		t.Skip("no RssAnon")
	}
	kib, err := strconv.Atoi(string(m[1]))
	if err != nil {
		t.Fatal(err)
	}
	return kib
}
