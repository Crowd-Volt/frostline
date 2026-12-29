package main

// The worker runs outside the app's file confinement, so what it opens in a folder the app can write it opens beneath that
// folder, never through a link, a second link or a FIFO the app planted.

import (
	"bytes"
	"encoding/binary"
	"encoding/json"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"testing"
	"time"
)

func TestShaderCountersIgnoreALinkAtTheTempName(t *testing.T) {
	for _, hostile := range []bool{false, true} {
		root := t.TempDir()
		frames := filepath.Join(root, "frames")
		must2605(t, os.Mkdir(frames, 0o755))
		canary := filepath.Join(root, "canary")
		put2605(t, canary, "keep")
		if hostile {
			for _, n := range []string{"shader-counters.tmp", "shader-counters.json"} {
				must2605(t, os.Symlink(canary, filepath.Join(frames, n)))
			}
		}
		g := newShaderGate(map[string]any{"frames": frames, "stderr": filepath.Join(root, "stderr.log")})
		g.tick(true)
		if b, _ := os.ReadFile(canary); string(b) != "keep" {
			t.Fatalf("hostile=%v: canary changed to %q", hostile, b)
		}
		st, err := os.Lstat(filepath.Join(frames, "shader-counters.json"))
		if err != nil || !st.Mode().IsRegular() || st.Mode().Perm() != 0o644 {
			t.Fatalf("hostile=%v: counters file %v %v", hostile, st, err)
		}
	}
}

func TestShaderCountersSkipASwappedFramesFolder(t *testing.T) {
	root := t.TempDir()
	elsewhere := filepath.Join(root, "elsewhere")
	must2605(t, os.Mkdir(elsewhere, 0o755))
	must2605(t, os.Symlink(elsewhere, filepath.Join(root, "frames")))
	g := newShaderGate(map[string]any{"frames": filepath.Join(root, "frames"), "stderr": filepath.Join(root, "stderr.log")})
	g.tick(true)
	if ents, _ := os.ReadDir(elsewhere); len(ents) != 0 {
		t.Fatalf("wrote through the swapped folder: %v", ents)
	}
}

func TestFrameLogsDoNotFollowASwappedFramesFolder(t *testing.T) {
	for _, swapped := range []bool{false, true} {
		root := t.TempDir()
		realDir := filepath.Join(root, "real")
		must2605(t, os.Mkdir(realDir, 0o755))
		put2605(t, filepath.Join(realDir, "x.stderr"), "hello")
		frames := filepath.Join(root, "frames")
		if swapped {
			must2605(t, os.Symlink(realDir, frames))
		} else {
			must2605(t, os.Rename(realDir, frames))
		}
		out := filepath.Join(root, "frames-logs")
		f := &frameLogs{On: true, Frames: frames, Out: out, FileCap: 100, TotalCap: 1000, Head: 50, Period: 2,
			Files: map[string]*flFile{}, clock: func() float64 { return 1 }}
		f.sync(true)
		b, err := os.ReadFile(filepath.Join(out, "x.stderr"))
		if swapped && err == nil {
			t.Fatalf("copied %q through a swapped frames folder", b)
		}
		if !swapped && string(b) != "hello" {
			t.Fatalf("normal case: %q %v", b, err)
		}
	}
}

func TestFrameLogsRefuseLinksAndReadALargeFileBounded(t *testing.T) {
	frames := t.TempDir()
	other := filepath.Join(t.TempDir(), "secret")
	put2605(t, other, "secret")
	must2605(t, os.Symlink(other, filepath.Join(frames, "a.stderr")))
	must2605(t, syscall.Mkfifo(filepath.Join(frames, "b.stderr"), 0o600))
	// a large sparse file: only its last bytes are read
	big := filepath.Join(frames, "c.stderr")
	fh, err := os.Create(big)
	must2605(t, err)
	_, _ = fh.WriteString("HEAD")
	must2605(t, fh.Truncate(1<<40))
	_, _ = fh.WriteAt([]byte("TAIL"), 1<<40-4)
	must2605(t, fh.Close())
	out := filepath.Join(t.TempDir(), "fl")
	f := &frameLogs{On: true, Frames: frames, Out: out, FileCap: 20, TotalCap: 1000, Head: 10, Period: 2,
		Files: map[string]*flFile{}, clock: func() float64 { return 1 }}
	done := make(chan struct{})
	go func() { f.sync(true); close(done) }()
	select {
	case <-done:
	case <-time.After(10 * time.Second):
		t.Fatal("sync did not finish")
	}
	for _, n := range []string{"a.stderr", "b.stderr"} {
		if _, err := os.Stat(filepath.Join(out, n)); err == nil {
			t.Fatalf("%s was copied", n)
		}
	}
	head, _ := os.ReadFile(filepath.Join(out, "c.stderr"))
	tail, _ := os.ReadFile(filepath.Join(out, "c.stderr.tail"))
	if !bytes.HasPrefix(head, []byte("HEAD")) || len(tail) != 10 || !bytes.HasSuffix(tail, []byte("TAIL")) {
		t.Fatalf("head %q tail %q", head, tail)
	}
}

func TestClientPidFileIsReadBeneathItsFolderAndBounded(t *testing.T) {
	cases := []struct {
		name  string
		plant func(t *testing.T, path string)
		want  int
	}{
		{"a plain file", func(t *testing.T, p string) { put2605(t, p, strconv.Itoa(os.Getpid())+"\n") }, os.Getpid()},
		{"a symlink", func(t *testing.T, p string) {
			el := filepath.Join(t.TempDir(), "pid")
			put2605(t, el, strconv.Itoa(os.Getpid()))
			must2605(t, os.Symlink(el, p))
		}, 0},
		{"a FIFO", func(t *testing.T, p string) { must2605(t, syscall.Mkfifo(p, 0o600)) }, 0},
		{"an oversized file", func(t *testing.T, p string) {
			put2605(t, p, strconv.Itoa(os.Getpid())+strings.Repeat(" ", 4096))
		}, 0},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			path := filepath.Join(t.TempDir(), "client-pid.txt")
			c.plant(t, path)
			s := &supervisor{receipt: path, appUnit: "ios-linux-app-none", appPfd: -1}
			done := make(chan struct{})
			go func() { s.bindApp(); close(done) }()
			select {
			case <-done:
			case <-time.After(5 * time.Second):
				t.Fatal("bindApp blocked")
			}
			if s.appPid != c.want {
				t.Fatalf("appPid %d, want %d", s.appPid, c.want)
			}
		})
	}
}

// within runs fn and reports whether it returned inside d; a blocked fn is left behind, so the suite never hangs on it.
func within(d time.Duration, fn func()) bool {
	done := make(chan struct{})
	go func() { fn(); close(done) }()
	select {
	case <-done:
		return true
	case <-time.After(d):
		return false
	}
}

func shaderCounters(t *testing.T, frames string) map[string]any {
	t.Helper()
	b, err := os.ReadFile(filepath.Join(frames, "shader-counters.json"))
	must2605(t, err)
	var m map[string]any
	must2605(t, json.Unmarshal(b, &m))
	return m
}

func TestShaderGateReadsGlShaderFilesBeneathFramesAndNeverWaitsOnAFIFO(t *testing.T) {
	root := t.TempDir()
	frames := filepath.Join(root, "frames")
	must2605(t, os.Mkdir(frames, 0o755))
	must2605(t, syscall.Mkfifo(filepath.Join(frames, "gl-shaders-1.json"), 0o600))
	put2605(t, filepath.Join(frames, "gl-shaders-2.json"), `{"gl_shader_counter_active": true, "gl_shader_build_failed": 3}`)
	g := newShaderGate(map[string]any{"frames": frames, "stderr": filepath.Join(root, "stderr.log")})
	if !within(3*time.Second, func() { g.tick(true) }) {
		t.Fatal("the shader gate waited on a FIFO at a gl-shaders file")
	}
	if got := shaderCounters(t, frames)["gl_shader_build_failed"]; got != 3.0 {
		t.Fatalf("gl_shader_build_failed %v, want 3 from the plain file", got)
	}
}

func TestShaderGateReadsStderrBeneathItsFolderAndBounded(t *testing.T) {
	marker := "frostline-metal-pipeline-failed\n"
	cases := []struct {
		name  string
		plant func(t *testing.T, path string)
		want  float64
	}{
		{"a plain file", func(t *testing.T, p string) { put2605(t, p, marker+marker) }, 2},
		{"a symlink", func(t *testing.T, p string) {
			el := filepath.Join(t.TempDir(), "host.log")
			put2605(t, el, marker+marker)
			must2605(t, os.Symlink(el, p))
		}, 0},
		{"a FIFO", func(t *testing.T, p string) { must2605(t, syscall.Mkfifo(p, 0o600)) }, 0},
		{"a sparse file with no line end", func(t *testing.T, p string) {
			fh, err := os.Create(p)
			must2605(t, err)
			_, _ = fh.WriteString(marker)
			must2605(t, fh.Truncate(8<<30))
			must2605(t, fh.Close())
		}, 1},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			root := t.TempDir()
			frames := filepath.Join(root, "frames")
			must2605(t, os.Mkdir(frames, 0o755))
			c.plant(t, filepath.Join(root, "stderr.log"))
			g := newShaderGate(map[string]any{"frames": frames, "stderr": filepath.Join(root, "stderr.log")})
			if !within(3*time.Second, func() { g.tick(true) }) {
				t.Fatal("the shader gate did not finish a pass over stderr.log")
			}
			if got := shaderCounters(t, frames)["metal_pipeline_failed"]; got != c.want {
				t.Fatalf("metal_pipeline_failed %v, want %v", got, c.want)
			}
		})
	}
}

// A stderr.log larger than one pass's budget is read on through the next passes, and a line longer than the kept part of it
// does not stop the count.
func TestShaderGateStderrGoesOnAfterItsBudget(t *testing.T) {
	root := t.TempDir()
	frames := filepath.Join(root, "frames")
	must2605(t, os.Mkdir(frames, 0o755))
	p := filepath.Join(root, "stderr.log")
	fh, err := os.Create(p)
	must2605(t, err)
	_, _ = fh.WriteString("frostline-metal-pipeline-failed\n")
	tail := "\nfrostline-metal-pipeline-failed\n"
	at := int64(stderrTickBudget + stderrTickBudget/2)
	_, err = fh.WriteAt([]byte(tail), at)
	must2605(t, err)
	must2605(t, fh.Close())
	g := newShaderGate(map[string]any{"frames": frames, "stderr": p})
	g.tick(true)
	if got := shaderCounters(t, frames)["metal_pipeline_failed"]; got != 1.0 {
		t.Fatalf("first pass: metal_pipeline_failed %v, want 1", got)
	}
	if !g.behind || len(g.carry) > stderrLineMax {
		t.Fatalf("first pass: behind %v, carry %d bytes", g.behind, len(g.carry))
	}
	g.tick(false)
	if got := shaderCounters(t, frames)["metal_pipeline_failed"]; got != 2.0 || g.behind || g.off != at+int64(len(tail)) {
		t.Fatalf("second pass: metal_pipeline_failed %v, behind %v, off %d", got, g.behind, g.off)
	}
}

// A frame log the app keeps growing is read to the size it had when the pass opened it, not after it.
func TestFrameLogsStopAtTheSizeTheyOpenedAt(t *testing.T) {
	frames := t.TempDir()
	fh, err := os.Create(filepath.Join(frames, "c.stderr"))
	must2605(t, err)
	defer func() { _ = fh.Close() }()
	_, _ = fh.WriteString("HEAD")
	stop, stopped := make(chan struct{}), make(chan struct{})
	go func() {
		defer close(stopped)
		size := int64(1 << 20)
		for {
			select {
			case <-stop:
				return
			default:
			}
			size += 1 << 30
			_ = fh.Truncate(size)
		}
	}()
	defer func() { close(stop); <-stopped }()
	time.Sleep(20 * time.Millisecond)
	out := filepath.Join(t.TempDir(), "fl")
	f := &frameLogs{On: true, Frames: frames, Out: out, FileCap: 20, TotalCap: 1000, Head: 10, Period: 2,
		Files: map[string]*flFile{}, clock: func() float64 { return 1 }}
	if !within(3*time.Second, func() { f.sync(true) }) {
		t.Fatal("the sync followed a growing frame log past its size at open")
	}
	if head, _ := os.ReadFile(filepath.Join(out, "c.stderr")); !bytes.HasPrefix(head, []byte("HEAD")) {
		t.Fatalf("head %q", head)
	}
}

// After the park the monitor reads display.present and display.rgba beneath frames/: a link or a FIFO there is refused,
// never followed or waited on, and a plain frame is still hashed.
func TestParkedMonitorReadsTheFrameFilesBeneathFrames(t *testing.T) {
	present := make([]byte, 24)
	binary.LittleEndian.PutUint32(present[0:4], monPresentMagic)
	binary.LittleEndian.PutUint32(present[4:8], 1)
	frame := bytes.Repeat([]byte{7}, 402*874*4)
	cases := []struct {
		name   string
		plant  func(t *testing.T, frames string)
		frames int
	}{
		{"plain files", func(t *testing.T, d string) {
			put2605(t, filepath.Join(d, monPresentName), string(present))
			put2605(t, filepath.Join(d, monRgbaName), string(frame))
		}, 1},
		{"a FIFO at the present record", func(t *testing.T, d string) {
			must2605(t, syscall.Mkfifo(filepath.Join(d, monPresentName), 0o600))
			put2605(t, filepath.Join(d, monRgbaName), string(frame))
		}, 1},
		{"a FIFO at the frame", func(t *testing.T, d string) {
			put2605(t, filepath.Join(d, monPresentName), string(present))
			must2605(t, syscall.Mkfifo(filepath.Join(d, monRgbaName), 0o600))
		}, 0},
		{"a link at the frame", func(t *testing.T, d string) {
			put2605(t, filepath.Join(d, monPresentName), string(present))
			el := filepath.Join(t.TempDir(), "host.rgba")
			put2605(t, el, string(frame))
			must2605(t, os.Symlink(el, filepath.Join(d, monRgbaName)))
		}, 0},
		{"a link at the present record", func(t *testing.T, d string) {
			el := filepath.Join(t.TempDir(), "host.present")
			must2605(t, syscall.Mkfifo(el, 0o600))
			must2605(t, os.Symlink(el, filepath.Join(d, monPresentName)))
			put2605(t, filepath.Join(d, monRgbaName), string(frame))
		}, 1},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			prefix := t.TempDir()
			frames := filepath.Join(prefix, "frames")
			must2605(t, os.Mkdir(frames, 0o755))
			c.plant(t, frames)
			log, err := os.Create(filepath.Join(t.TempDir(), "timeline.jsonl"))
			must2605(t, err)
			defer func() { _ = log.Close() }()
			m := &monitorPark{logFd: int(log.Fd()), presentFd: -1, buf: make([]byte, 256<<10),
				st: monState{Prefix: prefix, T0: wall(), UniqueFrames: map[string]monFrame{}, FrameSize: [2]int64{402, 874}}}
			defer m.closePresent()
			if !within(3*time.Second, func() { m.framePass(1, false) }) {
				t.Fatal("the parked monitor waited on a frame file")
			}
			rows, _ := os.ReadFile(log.Name())
			if n := bytes.Count(rows, []byte(`"event": "frame"`)); n != c.frames {
				t.Fatalf("%d frame rows, want %d: %s", n, c.frames, rows)
			}
		})
	}
}

func TestEveryComponentBeneathTheStateRootIsChecked(t *testing.T) {
	for _, c := range []struct {
		name, link string // the component that is a link, "" for none
		opens      bool
	}{
		{"no link", "", true},
		{"the first component", "state/ns", false},
		{"a component between", "state/ns/p", false},
		{"the last component", "state/ns/p/frames", false},
		{"the state root itself", "state", true},
	} {
		t.Run(c.name, func(t *testing.T) {
			dir := t.TempDir()
			frames := filepath.Join(dir, "state", "ns", "p", "frames")
			must2605(t, os.MkdirAll(frames, 0o755))
			if c.link != "" {
				at, target := filepath.Join(dir, c.link), filepath.Join(dir, "target")
				must2605(t, os.Rename(at, target))
				must2605(t, os.Symlink(target, at))
			}
			t.Setenv("FROSTLINE_STATE", filepath.Join(dir, "state"))
			fd, err := openGuestFolder(frames)
			if err == nil {
				_ = syscall.Close(fd)
			}
			if (err == nil) != c.opens {
				t.Fatalf("opened: %t (%v), want %t", err == nil, err, c.opens)
			}
		})
	}
}

// A mount on the way is no link: a phone's views are mounted beneath the state root, and the root's folders can lie on other disks.
func TestAFolderBelowAMountBeneathTheStateRootOpens(t *testing.T) {
	var state, mounted syscall.Stat_t
	if syscall.Stat("/dev", &state) != nil || syscall.Lstat("/dev/shm", &mounted) != nil || mounted.Mode&syscall.S_IFMT != syscall.S_IFDIR ||
		mounted.Dev == state.Dev {
		t.Skip("/dev/shm is no mount of its own here")
	}
	dir, err := os.MkdirTemp("/dev/shm", "fl-folder-")
	if err != nil {
		t.Skip(err)
	}
	t.Cleanup(func() { _ = os.RemoveAll(dir) })
	frames := filepath.Join(dir, "frames")
	must2605(t, os.Mkdir(frames, 0o755))
	t.Setenv("FROSTLINE_STATE", "/dev")
	fd, err := openGuestFolder(frames)
	if err != nil {
		t.Fatalf("a folder below a mount was refused: %v", err)
	}
	_ = syscall.Close(fd)
	must2605(t, os.Rename(frames, frames+".1"))
	must2605(t, os.Symlink(frames+".1", frames))
	if fd, err := openGuestFolder(frames); err == nil {
		_ = syscall.Close(fd)
		t.Fatal("a link below the mount was followed")
	}
}
