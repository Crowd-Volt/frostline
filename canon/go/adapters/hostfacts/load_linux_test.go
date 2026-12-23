package hostfacts

import (
	"cmp"
	"context"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"runtime"
	"slices"
	"strconv"
	"testing"
	"time"

	"golang.org/x/sys/unix"

	"frostline/domain/load"
)

const (
	unitA = "ios-linux-app-h85-I-20261214T072541Z-f82adb"
	unitB = "ios-linux-app-h85-I-20261214T071954Z-a48e9c"
)

type loadBox struct {
	t     *testing.T
	roots ProcRoots
	uid   uint32
}

func newLoadBox(t *testing.T) *loadBox {
	t.Helper()
	root := t.TempDir()
	b := &loadBox{t: t, roots: ProcRoots{Proc: filepath.Join(root, "proc"), Cgroup: filepath.Join(root, "cg")}, uid: 1001}
	b.write("proc/pressure/cpu", "some avg10=74.10 avg60=70.00 avg300=50.00 total=1\nfull avg10=0.00 avg60=0.00 avg300=0.00 total=0\n")
	b.write("cg/user.slice/user-1001.slice/user@1001.service/app.slice/app-frostline.slice/cpu.pressure",
		"some avg10=0.04 avg60=0.20 avg300=0.10 total=9\nfull avg10=0.01 avg60=0.00 avg300=0.00 total=1\n")
	b.write("proc/pressure/memory", "some avg10=1.50 avg60=0.10 avg300=0.00 total=1\nfull avg10=0.75 avg60=0.00 avg300=0.00 total=1\n")
	b.write("proc/meminfo", "MemTotal:       32505856 kB\nMemFree:  100 kB\nMemAvailable:   20131840 kB\n")
	b.stat(1000, 800)
	for _, u := range []string{unitA, unitB} {
		b.write("cg/user.slice/user-1001.slice/user@1001.service/app.slice/"+u+".service/memory.current", "2362232012\n")
		b.write("cg/user.slice/user-1001.slice/user@1001.service/app.slice/"+u+".service/cpu.pressure",
			"some avg10=14.80 avg60=1.00 avg300=1.00 total=5\nfull avg10=2.00 avg60=0.00 avg300=0.00 total=1\n")
		b.write("cg/user.slice/user-1001.slice/user@1001.service/app.slice/"+u+".service/memory.stat",
			"anon 2029060096\nfile 494927872\nkernel 1\nshmem 209715200\nfile_mapped 3\n")
	}
	b.usage(unitA, 1_000_000)
	b.usage(unitB, 5_000_000)
	return b
}

func (b *loadBox) write(rel, body string) {
	p := filepath.Join(filepath.Dir(b.roots.Proc), rel)
	if err := os.MkdirAll(filepath.Dir(p), 0o750); err != nil {
		b.t.Fatal(err)
	}
	if err := os.WriteFile(p, []byte(body), 0o600); err != nil {
		b.t.Fatal(err)
	}
}

// stat writes /proc/stat with 8 cpuN lines: total jiffies and idle (idle + iowait) as given.
func (b *loadBox) stat(total, idle int64) {
	user := total - idle
	body := "cpu  " + i64s(user) + " 0 0 " + i64s(idle) + " 0 0 0 0 0 0\n"
	for i := range 8 {
		body += "cpu" + i64s(int64(i)) + " 1 0 0 1 0 0 0 0 0 0\n"
	}
	b.write("proc/stat", body+"intr 1\nctxt 2\n")
}

func (b *loadBox) usage(unit string, usec int64) {
	b.write("cg/user.slice/user-1001.slice/user@1001.service/app.slice/"+unit+".service/cpu.stat",
		"usage_usec "+i64s(usec)+"\nuser_usec 1\nsystem_usec 1\n")
}

func i64s(n int64) string { return strconv.FormatInt(n, 10) }

func (b *loadBox) reader(between func()) *LoadReader {
	clock := time.Date(2026, 12, 14, 7, 0, 0, 0, time.UTC)
	return &LoadReader{Roots: b.roots, UID: b.uid, Window: 2 * time.Second, Now: func() time.Time { return clock },
		Sleep: func(_ context.Context, d time.Duration) error {
			between()
			clock = clock.Add(d)
			return nil
		}}
}

// One reading over the window: the box's busy share from /proc/stat's delta, PSI avg10, MemTotal/MemAvailable, and per unit the
// cores it used over the window, anon (shmem included: it cannot be dropped), file cache without shmem, current memory and its
// cpu wait.
func TestALoadReadingTakesTheWindowsDeltas(t *testing.T) {
	b := newLoadBox(t)
	units := []load.Unit{{Device: "d1", Name: unitA, Role: load.RoleDevice}, {Device: "bgcache", Name: unitB, Role: load.RoleBuild}}
	s, err := b.reader(func() {
		b.stat(2000, 860) // 1000 jiffies in the window, 60 of them idle: busy 0.94
		b.usage(unitA, 1_000_000+880_000)
		b.usage(unitB, 5_000_000+40_000)
	}).Sample(t.Context(), units)
	if err != nil {
		t.Fatal(err)
	}
	h := s.Host
	if h.VCPUs != 8 || h.Busy != 0.94 || h.CPUSome != 74.1 || h.DevicesCPUSome != 0.04 || h.CPUFull != 0 || h.MemSome != 1.5 || h.MemFull != 0.75 || h.PSIUnreadable {
		t.Fatalf("host %+v", h)
	}
	if h.MemTotal != 32505856<<10 || h.MemAvailable != 20131840<<10 {
		t.Fatalf("memory %d / %d", h.MemAvailable, h.MemTotal)
	}
	if len(s.Units) != 2 {
		t.Fatalf("units %+v", s.Units)
	}
	a := s.Units[0]
	if a.Device != "d1" || a.AnonBytes != 2029060096+209715200 || a.FileBytes != 494927872-209715200 || a.CurrentBytes != 2362232012 ||
		a.WaitAvg10 != 14.8 {
		t.Fatalf("unit A %+v", a)
	}
	if a.Cores != 0.44 || s.Units[1].Cores != 0.02 || h.WindowS != 2 { // 0.88 s of CPU in the 2 s window; the build 0.04 s
		t.Fatalf("cores A %v B %v (window %v)", a.Cores, s.Units[1].Cores, h.WindowS)
	}
}

// A container started with a CPU limit shows the machine's CPUs in /proc/stat: at its limit of 2 CPUs on an idle box of 8 it is full,
// not a quarter busy. The machine's own share counts when it is the larger, and a group with no limit changes nothing.
func TestAContainersCPULimitIsTheBoxItIsBusyOf(t *testing.T) {
	for name, tc := range map[string]struct {
		limit string
		idle  int64   // of 1000 jiffies in the window
		used  float64 // CPU seconds of the container in the window of 2 s
		want  float64
	}{
		"at its limit":                 {limit: "200000 100000", idle: 750, used: 4, want: 1},
		"half of its limit":            {limit: "200000 100000", idle: 875, used: 2, want: 0.5},
		"the machine below it is full": {limit: "200000 100000", idle: 30, used: 1, want: 0.97},
		"more than its limit by a bit": {limit: "200000 100000", idle: 740, used: 4.1, want: 1},
		"no limit":                     {limit: "max 100000", idle: 750, used: 4, want: 0.25},
		"not to be read":               {limit: "200000", idle: 750, used: 4, want: 0.25},
	} {
		b := newLoadBox(t)
		b.write("cg/cpu.max", tc.limit+"\n")
		b.write("cg/cpu.stat", "usage_usec 7000000\nuser_usec 1\n")
		s, err := b.reader(func() {
			b.stat(2000, 800+tc.idle)
			b.write("cg/cpu.stat", fmt.Sprintf("usage_usec %.0f\nuser_usec 1\n", 7e6+1e6*tc.used))
		}).Sample(t.Context(), nil)
		if err != nil || s.Host.Busy != tc.want {
			t.Errorf("%s: busy %v (%v), want %v", name, s.Host.Busy, err, tc.want)
		}
	}
}

// A container's own limit and one for a group in it: each is full by its own use. The group's limit is reached while the container has
// room, or the other way round, and neither use is held against the other's limit.
func TestTheUseIsJudgedAgainstEachLimit(t *testing.T) {
	const slice = "cg/user.slice/user-1001.slice/user@1001.service/app.slice/app-frostline.slice/"
	for name, tc := range map[string]struct {
		box, devices float64 // CPU seconds each has used in the window of 2 s; the limits are 6 and 2 CPUs
		want         float64
	}{
		"the devices' limit is reached":       {box: 5, devices: 4, want: 1},
		"the container's limit is reached":    {box: 12, devices: 1, want: 1},
		"neither, the devices' is the fuller": {box: 3, devices: 2, want: 0.5},
		"neither, the container's is":         {box: 9, devices: 1, want: 0.75},
	} {
		b := newLoadBox(t)
		b.write("cg/cpu.max", "600000 100000\n")
		b.write(slice+"cpu.max", "200000 100000\n")
		used := func(box, devices float64) {
			b.write("cg/cpu.stat", fmt.Sprintf("usage_usec %.0f\n", 5e7+1e6*box))
			b.write(slice+"cpu.stat", fmt.Sprintf("usage_usec %.0f\n", 7e6+1e6*devices))
		}
		used(0, 0)
		s, err := b.reader(func() { b.stat(2000, 800+990); used(tc.box, tc.devices) }).Sample(t.Context(), nil)
		if err != nil || s.Host.Busy != tc.want {
			t.Errorf("%s: busy %v (%v), want %v", name, s.Host.Busy, err, tc.want)
		}
	}
}

// A container may be given more or fewer CPUs while the service runs in it: each look asks the kernel again.
func TestTheCPUsAreAskedForAtEachLook(t *testing.T) {
	runtime.LockOSThread() // the answer is this thread's; it ends with the test, its set of CPUs with it
	var all, one unix.CPUSet
	if err := unix.SchedGetaffinity(0, &all); err != nil || all.Count() < 2 {
		t.Skipf("needs two CPUs: %d (%v)", all.Count(), err)
	}
	for i := range 1024 {
		if all.IsSet(i) {
			one.Set(i)
			break
		}
	}
	b := newLoadBox(t)
	r := b.reader(func() {})
	r.Affinity = nil
	look := func(set *unix.CPUSet) float64 {
		t.Helper()
		if err := unix.SchedSetaffinity(0, set); err != nil {
			t.Fatal(err)
		}
		s, err := r.Instant(nil)
		if err != nil {
			t.Fatal(err)
		}
		return s.Host.CPUs
	}
	most := float64(min(all.Count(), 8)) // the box of the test shows 8
	if a, c, d := look(&all), look(&one), look(&all); a != most || c != 1 || d != most {
		t.Fatalf("all, one, all again: %v, %v, %v of %v", a, c, d, most)
	}
}

// A container pinned to some CPUs shows them all in /proc/stat: only the rows of its own say how busy it is. A /proc/stat made for the
// container has no row for some of them and shows the container's own: then all of it counts.
func TestAPinnedContainersOwnCPUsAreTheBox(t *testing.T) {
	const manager = "cg/user.slice/user-1001.slice/user@1001.service/"
	for name, tc := range map[string]struct {
		files map[string]string
		busy  []int // the CPUs that are taken in the window; the others are idle
		want  float64
	}{
		"its two are taken":             {files: map[string]string{"cg/cpuset.cpus.effective": "0-1"}, busy: []int{0, 1}, want: 1},
		"one of its three":              {files: map[string]string{"cg/cpuset.cpus.effective": "0-1,7"}, busy: []int{7}, want: 0.33},
		"only others are taken":         {files: map[string]string{"cg/cpuset.cpus.effective": "0-1"}, busy: []int{2, 3, 4, 5, 6, 7}, want: 0},
		"the nearest group's":           {files: map[string]string{"cg/cpuset.cpus.effective": "0-7", manager + "cpuset.cpus.effective": "4"}, busy: []int{4}, want: 1},
		"all of them":                   {files: map[string]string{"cg/cpuset.cpus.effective": "0-7"}, busy: []int{0, 1}, want: 0.25},
		"counted from 0 for a guest":    {files: map[string]string{"cg/cpuset.cpus.effective": "6-13"}, busy: []int{6, 7}, want: 0.25},
		"a list that says nothing":      {files: map[string]string{"cg/cpuset.cpus.effective": "3-1"}, busy: []int{0, 1}, want: 0.25},
		"no list at all":                {busy: []int{0, 1}, want: 0.25},
		"pinned, and under a limit too": {files: map[string]string{"cg/cpuset.cpus.effective": "0-3", "cg/cpu.max": "100000 100000", "cg/cpu.stat": "usage_usec 5"}, busy: []int{0}, want: 0.25},
	} {
		b := newLoadBox(t)
		for f, body := range tc.files {
			b.write(f, body+"\n")
		}
		rows := func(window int64) {
			var user, idle int64
			body := ""
			for i := range 8 {
				u, d := int64(100), 100+window
				if slices.Contains(tc.busy, i) {
					u, d = 100+window, 100
				}
				user, idle = user+u, idle+d
				body += "cpu" + i64s(int64(i)) + " " + i64s(u) + " 0 0 " + i64s(d) + " 0 0 0 0 0 0\n"
			}
			b.write("proc/stat", "cpu  "+i64s(user)+" 0 0 "+i64s(idle)+" 0 0 0 0 0 0\n"+body)
		}
		rows(0)
		s, err := b.reader(func() { rows(200) }).Sample(t.Context(), nil)
		if err != nil || s.Host.Busy != tc.want || s.Host.VCPUs != 8 {
			t.Errorf("%s: busy %v of %d CPUs (%v), want %v", name, s.Host.Busy, s.Host.VCPUs, err, tc.want)
		}
	}
}

// Whether the devices wait is only known when their pressure can be read: with no folder yet none waits, with a folder and no pressure
// in it the box's pressure counts on a machine with idle CPUs too.
func TestTheDevicesPressureThatCannotBeReadHidesNothing(t *testing.T) {
	const slice = "user.slice/user-1001.slice/user@1001.service/app.slice/app-frostline.slice"
	for name, tc := range map[string]struct {
		drop string
		want float64
	}{
		"readable":  {want: 0.04},
		"no folder": {drop: slice, want: 0},
		"no file":   {drop: slice + "/cpu.pressure", want: 90},
	} {
		b := newLoadBox(t)
		b.write("proc/pressure/cpu", "some avg10=90.00 avg60=90.00 avg300=90.00 total=1\nfull avg10=0.00 avg60=0.00 avg300=0.00 total=0\n")
		if tc.drop != "" {
			if err := os.RemoveAll(filepath.Join(b.roots.Cgroup, tc.drop)); err != nil {
				t.Fatal(err)
			}
		}
		r := b.reader(func() { b.stat(2000, 800+750) })
		s, err := r.Sample(t.Context(), nil)
		if err != nil || s.Host.Busy != 0.25 || s.Host.Pressure() != tc.want {
			t.Errorf("%s: busy %v, the pressure that counts %v (%v), want %v", name, s.Host.Busy, s.Host.Pressure(), err, tc.want)
		}
		if s, err = r.Instant(nil); err != nil || s.Host.PressureOpen() != (tc.want < 83) {
			t.Errorf("%s: a window can tell: %v (%v)", name, s.Host.PressureOpen(), err)
		}
	}
}

// The devices may use the least of the CPUs shown, those the group or this process may run on, and every CPU limit above the devices; the
// reading says which one it was, in words, and never says 0.
func TestTheDevicesMayUseTheLeastOfAllLimits(t *testing.T) {
	const slice = "cg/user.slice/user-1001.slice/user@1001.service/app.slice/app-frostline.slice/"
	for name, tc := range map[string]struct {
		files    map[string]string
		why      string
		affinity int
		want     float64
	}{
		"no limit":               {files: map[string]string{"cg/cpu.max": "max 100000"}, want: 8},
		"a container's limit":    {files: map[string]string{"cg/cpu.max": "200000 100000"}, want: 2, why: "a CPU limit: this container may use 2 of 8 CPUs"},
		"a part of a CPU":        {files: map[string]string{"cg/cpu.max": "150000 100000"}, want: 1.5, why: "a CPU limit: this container may use 1.5 of 8 CPUs"},
		"less than one CPU":      {files: map[string]string{"cg/cpu.max": "50000 100000"}, want: 0.5, why: "a CPU limit: this container may use 0.5 of 8 CPUs"},
		"more than the machine":  {files: map[string]string{"cg/cpu.max": "1600000 100000"}, want: 8},
		"the devices' own slice": {files: map[string]string{"cg/cpu.max": "600000 100000", slice + "cpu.max": "400000 100000"}, want: 4, why: "a CPU limit: app-frostline.slice may use 4 of 8 CPUs"},
		"a level between":        {files: map[string]string{"cg/user.slice/cpu.max": "300000 100000"}, want: 3, why: "a CPU limit: user.slice may use 3 of 8 CPUs"},
		"a set of CPUs":          {files: map[string]string{"cg/user.slice/user-1001.slice/user@1001.service/cpuset.cpus.effective": "0-1,4"}, want: 3, why: "the devices may run on 3 of 8 CPUs"},
		"a set and a smaller limit": {files: map[string]string{"cg/cpuset.cpus.effective": "0-3", "cg/cpu.max": "250000 100000"}, want: 2.5,
			why: "a CPU limit: this container may use 2.5 of 8 CPUs"},
		"this process's set": {affinity: 5, want: 5, why: "the devices may run on 5 of 8 CPUs"},
		"files that say nothing": {files: map[string]string{"cg/cpu.max": "0 100000", "cg/user.slice/cpu.max": "100000", slice + "cpu.max": "x y",
			"cg/cpuset.cpus.effective": "3-1"}, want: 8},
	} {
		b := newLoadBox(t)
		for f, body := range tc.files {
			b.write(f, body+"\n")
		}
		r := b.reader(func() {})
		r.Affinity = func() int { return cmp.Or(tc.affinity, 8) }
		s, err := r.Instant(nil)
		if err != nil || s.Host.VCPUs != 8 || s.Host.CPUs != tc.want || s.Host.CPUsWhy != tc.why {
			t.Errorf("%s: %v of %d CPUs, %q (%v), want %v, %q", name, s.Host.CPUs, s.Host.VCPUs, s.Host.CPUsWhy, err, tc.want, tc.why)
		}
	}
}

// The machine this test runs on, whatever it is: the devices may use some of the CPUs it shows, never none and never more. In a
// container that was started with a limit (docker run --cpus 1.5) the log line says which.
func TestTheCPUsOfTheMachineItRunsOn(t *testing.T) {
	s, err := (&LoadReader{Roots: ProcRoots{Proc: "/proc", Cgroup: "/sys/fs/cgroup"}, UID: uint32(os.Getuid())}).Instant(nil) // #nosec G115 -- a uid fits
	if err != nil {
		t.Skipf("no /proc/stat here: %v", err)
	}
	h := s.Host
	if h.CPUs <= 0 || h.CPUs > float64(h.VCPUs) || (h.CPUsWhy == "") != (h.CPUs == float64(h.VCPUs)) {
		t.Fatalf("%v of %d CPUs, %q", h.CPUs, h.VCPUs, h.CPUsWhy)
	}
	t.Logf("%v of %d CPUs; %s; at most %d start at once, the knee is %v cores", h.CPUs, h.VCPUs, h.CPUsWhy, load.StartPace(h.Usable()), load.Assess(&s).KneeCores)
}

// A reading at once has all that is read at one moment, and 0 where only a window tells.
func TestALoadReadingAtOnceWaitsForNoWindow(t *testing.T) {
	b := newLoadBox(t)
	r := b.reader(func() { t.Error("it waited for a window") })
	s, err := r.Instant([]load.Unit{{Device: "d1", Name: unitA, Role: load.RoleDevice}, {Device: "x", Name: "frostline-core", Role: load.RoleDevice}})
	if err != nil || len(s.Units) != 1 {
		t.Fatalf("%+v %v", s, err)
	}
	h, a := s.Host, s.Units[0]
	if h.VCPUs != 8 || h.CPUSome != 74.1 || h.DevicesCPUSome != 0.04 || h.MemAvailable != 20131840<<10 || h.Busy != 0 || h.WindowS != 0 {
		t.Fatalf("host %+v", h)
	}
	if a.AnonBytes != 2029060096+209715200 || a.WaitAvg10 != 14.8 || a.Cores != 0 {
		t.Fatalf("unit A %+v", a)
	}
	if err := os.Remove(filepath.Join(b.roots.Proc, "stat")); err != nil {
		t.Fatal(err)
	}
	if _, err := r.Instant(nil); err == nil {
		t.Fatal("no /proc/stat read as a reading")
	}
}

// Only a launch unit's name is read, and a unit whose cgroup is gone is left out: neither fails the reading.
func TestALoadReadingSkipsWhatIsNotALiveLaunchUnit(t *testing.T) {
	b := newLoadBox(t)
	gone := "ios-linux-app-h85-I-20261214T000000Z-000000"
	units := []load.Unit{
		{Device: "x", Name: "../../../../etc", Role: load.RoleDevice},
		{Device: "y", Name: "frostline-core", Role: load.RoleDevice},
		{Device: "z", Name: gone, Role: load.RoleDevice},
		{Device: "d1", Name: unitA, Role: load.RoleDevice},
	}
	s, err := b.reader(func() {}).Sample(t.Context(), units)
	if err != nil {
		t.Fatal(err)
	}
	if len(s.Units) != 1 || s.Units[0].Name != unitA {
		t.Fatalf("units %+v", s.Units)
	}
}

// A box without /proc/pressure still reads, marked; a box without /proc/stat is an error; a ctx that ends in the window is one.
func TestALoadReadingWithoutPressureOrStat(t *testing.T) {
	b := newLoadBox(t)
	if err := os.RemoveAll(filepath.Join(b.roots.Proc, "pressure")); err != nil {
		t.Fatal(err)
	}
	s, err := b.reader(func() {}).Sample(t.Context(), nil)
	if err != nil || !s.Host.PSIUnreadable || s.Host.CPUSome != 0 {
		t.Fatalf("no pressure: %+v %v", s.Host, err)
	}
	if err := os.Remove(filepath.Join(b.roots.Proc, "stat")); err != nil {
		t.Fatal(err)
	}
	if _, err := b.reader(func() {}).Sample(t.Context(), nil); err == nil {
		t.Fatal("no /proc/stat read as a reading")
	}
	b.stat(1000, 800)
	ctx, cancel := context.WithCancel(t.Context())
	cancel()
	r := &LoadReader{Roots: b.roots, UID: b.uid, Window: time.Hour}
	if _, err := r.Sample(ctx, nil); !errors.Is(err, context.Canceled) {
		t.Fatalf("a cancelled window: %v", err)
	}
}
