package main

// The runner's live shader counters (run.py record_writer: shader_inputs_changed + shader_counts), kept while the runner is
// parked. Every 5 s the same stat signature (stderr.log identity, gl-shaders-*.json names/sizes/mtimes) is compared; on a
// change the counters are computed exactly as shader_counts() computes them and frames/shader-counters.json is replaced
// with the same bytes json.dumps writes. stderr.log is read incrementally (complete lines once; a trailing partial line
// is counted but not committed, as a full re-read would count it). result.json's copy is refreshed by run.py's next save().
// The app can write frames/ and stderr.log, so each is opened beneath its folder by openRegularAt's rules (no link, no FIFO,
// one link, the service user's) and read within a bound: a gl-shaders file whole up to shaderJSONMax, stderr.log at most
// stderrTickBudget per pass (the next pass goes on where it stopped) with a partial line kept to its first stderrLineMax bytes.

import (
	"bytes"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"syscall"
)

const (
	shaderJSONMax    = 4096
	stderrTickBudget = 32 << 20
	stderrLineMax    = 64 << 10
)

var cvmsStages = []string{"gl_shader_build_count", "gl_shader_content_count", "gl_shader_content_failed",
	"gl_shader_function_count", "gl_shader_function_failed"}

var shaderFailRx = regexp.MustCompile(`frostline-gl-shader-build-failed pid=\d+ failure=\d+ shader_sha256=([0-9a-f]{64}|unavailable) flags=(0x[0-9a-f]+) rc=(\d+)`)

type lineCounts struct{ metal, metalShader, logged int64 }

type shaderGate struct {
	frames, stderr, target string
	forced                 any
	next                   float64
	sig                    string
	// incremental stderr.log state: off is the next byte to read, carry the line it is in (at most stderrLineMax bytes of
	// it), behind that the last pass stopped at its budget
	ino, off int64
	carry    []byte
	behind   bool
	done     lineCounts
	buf      []byte
}

func newShaderGate(m map[string]any) *shaderGate {
	g := &shaderGate{next: monoNow()}
	if m == nil {
		return g
	}
	g.frames, g.stderr = rStr(m, "frames"), rStr(m, "stderr")
	if g.frames != "" {
		g.target = filepath.Join(g.frames, "shader-counters.json")
	}
	g.forced = m["interpreter_forced"]
	return g
}

// glFiles lists the gl-shaders-*.json names in the frames folder DFD is open on.
func glFiles(dfd int) []string {
	ents, err := guestFolderNames(dfd)
	if err != nil {
		return nil
	}
	var names []string
	for _, n := range ents {
		if strings.HasPrefix(n, "gl-shaders-") && strings.HasSuffix(n, ".json") {
			names = append(names, n)
		}
	}
	sort.Strings(names)
	return names
}

// signature is shader_inputs_changed()'s tuple, as a string
func (g *shaderGate) signature() string {
	var b strings.Builder
	var st syscall.Stat_t
	if syscall.Stat(g.stderr, &st) == nil {
		fmt.Fprintf(&b, "%d/%d/%d;", st.Ino, st.Size, st.Mtim.Nano())
	} else {
		b.WriteString("-;")
	}
	var sigs []string
	if dfd, err := openGuestFolder(g.frames); err == nil {
		for _, n := range glFiles(dfd) {
			if statBeneath(dfd, n, &st) == nil {
				sigs = append(sigs, fmt.Sprintf("%s/%d/%d", n, st.Size, st.Mtim.Nano()))
			}
		}
		_ = syscall.Close(dfd)
	}
	sort.Strings(sigs)
	if len(sigs) > 256 {
		sigs = sigs[:256]
	}
	b.WriteString(strings.Join(sigs, "|"))
	return b.String()
}

func (g *shaderGate) tick(force bool) {
	if g.target == "" {
		return
	}
	now := monoNow()
	if !force && now < g.next {
		return
	}
	g.next = now + 5
	sig := g.signature()
	if !force && sig == g.sig && !g.behind {
		return
	}
	g.sig = sig
	g.write()
	if g.behind {
		g.next = now // stderr.log is not read through yet: go on at the next pass
	}
}

// pyInt: a JSON number Python's json.loads turns into an int (no fraction or exponent)
func pyInt(v any) (int64, bool) {
	n, ok := v.(json.Number)
	if !ok || strings.ContainsAny(string(n), ".eE") {
		return 0, false
	}
	i, err := strconv.ParseInt(string(n), 10, 64)
	return i, err == nil
}

// pyStrip is str.strip(): Python's whitespace set
func pyStrip(s string) string {
	return strings.TrimFunc(s, func(r rune) bool {
		switch {
		case r >= 0x09 && r <= 0x0d, r >= 0x1c && r <= 0x20, r == 0x85, r == 0xa0, r == 0x1680, r >= 0x2000 && r <= 0x200a,
			r == 0x2028, r == 0x2029, r == 0x202f, r == 0x205f, r == 0x3000:
			return true
		}
		return false
	})
}

func countLine(c *lineCounts, line []byte) {
	s := string(line)
	if pyStrip(s) == "frostline-metal-pipeline-failed" || (strings.Contains(s, "Indium: compute pipeline ") && strings.Contains(s, "was not created (VkResult ")) {
		c.metal++
	}
	if strings.HasPrefix(s, "FLIndiumMetal: newLibraryWithSource:") && strings.Contains(s, " failed after ") {
		c.metalShader++
	}
	if shaderFailRx.Match(line) {
		c.logged++
	}
}

// stderrCounts follows stderr.log; universal newlines (\n, \r, \r\n) end a line as in Python's text mode. One pass reads at
// most stderrTickBudget bytes, to the size the file had when opened.
func (g *shaderGate) stderrCounts() lineCounts {
	g.behind = false
	fd, err := openRegular(g.stderr, syscall.O_RDONLY)
	if err != nil {
		return lineCounts{}
	}
	defer func() { _ = syscall.Close(fd) }()
	var st syscall.Stat_t
	if syscall.Fstat(fd, &st) != nil {
		return lineCounts{}
	}
	if int64(st.Ino) != g.ino || st.Size < g.off {
		g.ino, g.off, g.done, g.carry = int64(st.Ino), 0, lineCounts{}, nil
	}
	end := st.Size
	if end-g.off > stderrTickBudget {
		end, g.behind = g.off+stderrTickBudget, true
	}
	if g.buf == nil {
		g.buf = make([]byte, 256<<10)
	}
	for g.off < end {
		want := int64(len(g.buf))
		if r := end - g.off; r < want {
			want = r
		}
		n, err := syscall.Pread(fd, g.buf[:want], g.off)
		if err == syscall.EINTR {
			continue
		}
		if err != nil || n <= 0 {
			break
		}
		g.takeStderr(g.buf[:n])
		g.off += int64(n)
	}
	out := g.done
	if len(g.carry) > 0 {
		countLine(&out, g.carry) // counted now, committed once its line ends
	}
	return out
}

// takeStderr counts the lines data ends and keeps the start of the one it leaves open.
func (g *shaderGate) takeStderr(data []byte) {
	start := 0
	for i, c := range data {
		if c != '\n' && c != '\r' {
			continue
		}
		if len(g.carry) == 0 {
			line := data[start:i]
			if len(line) > stderrLineMax {
				line = line[:stderrLineMax]
			}
			countLine(&g.done, line)
		} else {
			g.keepStderr(data[start:i])
			countLine(&g.done, g.carry)
			g.carry = g.carry[:0]
		}
		start = i + 1
	}
	g.keepStderr(data[start:])
}

func (g *shaderGate) keepStderr(part []byte) {
	if room := stderrLineMax - len(g.carry); len(part) > room {
		part = part[:room]
	}
	g.carry = append(g.carry, part...)
}

func (g *shaderGate) write() {
	g.behind = false
	dfd, err := openGuestFolder(g.frames)
	if err != nil {
		return // the counters go in this folder: without it there is nothing to write
	}
	defer func() { _ = syscall.Close(dfd) }()
	glTotal, glActive := int64(0), false
	stages := make([]int64, len(cvmsStages))
	files := glFiles(dfd)
	if len(files) > 256 {
		files = files[:256]
	}
	for _, n := range files {
		b, err := readGuestFileAt(dfd, n, shaderJSONMax)
		if err != nil {
			continue
		}
		dec := json.NewDecoder(bytes.NewReader(b))
		dec.UseNumber()
		var data map[string]any
		if dec.Decode(&data) != nil || dec.More() {
			continue
		}
		if active, _ := data["gl_shader_counter_active"].(bool); !active {
			continue
		}
		failed, ok := pyInt(data["gl_shader_build_failed"])
		if !ok || failed < 0 {
			continue
		}
		glActive = true
		glTotal += failed
		for i, k := range cvmsStages {
			v, present := data[k]
			if !present {
				continue
			}
			if x, ok := pyInt(v); ok && x >= 0 {
				stages[i] += x
			}
		}
	}
	c := g.stderrCounts()
	vals := []any{nil, glActive || c.logged > 0, g.forced, c.metal, c.metalShader}
	if glActive || c.logged > 0 {
		m := glTotal
		if c.logged > m {
			m = c.logged
		}
		vals[0] = m
	}
	keys := []string{"gl_shader_build_failed", "gl_shader_counter_active", "gl_interpreter_forced", "metal_pipeline_failed",
		"metal_shader_build_failed"}
	for i, k := range cvmsStages {
		keys = append(keys, k)
		if glActive {
			vals = append(vals, stages[i])
		} else {
			vals = append(vals, nil)
		}
	}
	writeBeneath(dfd, filepath.Base(g.target), pyJSON(keys, vals, false))
}

// writeBeneath replaces NAME in the guest-writable folder DFD is open on (openGuestFolder: no link followed to it) with data:
// the temp file is created new (never an existing name or link) in it, and the rename is by that folder's descriptor. A
// refusal skips the write: the counters are a convenience.
func writeBeneath(dfd int, name string, data []byte) {
	var rnd [8]byte
	if _, err := rand.Read(rnd[:]); err != nil {
		return
	}
	tmp := "." + name + "." + hex.EncodeToString(rnd[:]) + ".tmp"
	fd, err := syscall.Openat(dfd, tmp, syscall.O_WRONLY|syscall.O_CREAT|syscall.O_EXCL|syscall.O_NOFOLLOW|syscall.O_CLOEXEC, 0o644)
	if err != nil {
		return
	}
	f := os.NewFile(uintptr(fd), tmp)
	_, werr := f.Write(data)
	cerr := f.Close()
	if werr != nil || cerr != nil || syscall.Renameat(dfd, tmp, dfd, name) != nil {
		_ = syscall.Unlinkat(dfd, tmp)
	}
}
