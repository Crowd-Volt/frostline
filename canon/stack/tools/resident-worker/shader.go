package main

// The runner's live shader counters (run.py record_writer: shader_inputs_changed + shader_counts), kept while the runner is
// parked. Every 5 s the same stat signature (stderr.log identity, gl-shaders-*.json names/sizes/mtimes) is compared; on a
// change the counters are computed exactly as shader_counts() computes them and frames/shader-counters.json is replaced
// with the same bytes json.dumps writes. stderr.log is read incrementally (complete lines once; a trailing partial line
// is counted but not committed, as a full re-read would count it). result.json's copy is refreshed by run.py's next save().

import (
	"bytes"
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

var cvmsStages = []string{"gl_shader_build_count", "gl_shader_content_count", "gl_shader_content_failed",
	"gl_shader_function_count", "gl_shader_function_failed"}

var shaderFailRx = regexp.MustCompile(`frostline-gl-shader-build-failed pid=\d+ failure=\d+ shader_sha256=([0-9a-f]{64}|unavailable) flags=(0x[0-9a-f]+) rc=(\d+)`)

type lineCounts struct{ metal, metalShader, logged int64 }

type shaderGate struct {
	frames, stderr, target string
	forced                 any
	next                   float64
	sig                    string
	// incremental stderr.log state
	ino, off int64
	done     lineCounts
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

func (g *shaderGate) glFiles() []string {
	ents, err := os.ReadDir(g.frames)
	if err != nil {
		return nil
	}
	var names []string
	for _, e := range ents {
		n := e.Name()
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
	for _, n := range g.glFiles() {
		if syscall.Lstat(filepath.Join(g.frames, n), &st) == nil {
			sigs = append(sigs, fmt.Sprintf("%s/%d/%d", n, st.Size, st.Mtim.Nano()))
		}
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
	if !force && sig == g.sig {
		return
	}
	g.sig = sig
	g.write()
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

// stderrCounts follows stderr.log; universal newlines (\n, \r, \r\n) end a line as in Python's text mode.
func (g *shaderGate) stderrCounts() lineCounts {
	f, err := os.Open(g.stderr)
	if err != nil {
		return lineCounts{}
	}
	defer func() { _ = f.Close() }()
	var st syscall.Stat_t
	if syscall.Fstat(int(f.Fd()), &st) != nil {
		return lineCounts{}
	}
	if int64(st.Ino) != g.ino || st.Size < g.off {
		g.ino, g.off, g.done = int64(st.Ino), 0, lineCounts{}
	}
	buf := make([]byte, 256<<10)
	var carry []byte
	pos := g.off
	for {
		n, err := f.ReadAt(buf, pos)
		if n > 0 {
			data := append(carry, buf[:n]...) //nolint:gocritic // appendAssign: carry is set from data's tail below
			start := 0
			for i := 0; i < len(data); i++ {
				if data[i] == '\n' || data[i] == '\r' {
					countLine(&g.done, data[start:i])
					start = i + 1
				}
			}
			g.off = pos + int64(n) - int64(len(data)-start)
			carry = append([]byte{}, data[start:]...)
			pos += int64(n)
		}
		if err != nil || n == 0 {
			break
		}
	}
	out := g.done
	if len(carry) > 0 {
		countLine(&out, carry) // counted now, read again once complete
	}
	return out
}

func (g *shaderGate) write() {
	glTotal, glActive := int64(0), false
	stages := make([]int64, len(cvmsStages))
	files := g.glFiles()
	if len(files) > 256 {
		files = files[:256]
	}
	for _, n := range files {
		p := filepath.Join(g.frames, n)
		var st syscall.Stat_t
		if syscall.Lstat(p, &st) != nil || st.Mode&syscall.S_IFMT == syscall.S_IFLNK {
			continue
		}
		if syscall.Stat(p, &st) != nil || st.Size > 4096 {
			continue
		}
		b, err := os.ReadFile(p)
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
	tmp := strings.TrimSuffix(g.target, ".json") + ".tmp"
	if os.WriteFile(tmp, pyJSON(keys, vals, false), 0o666) == nil {
		_ = os.Rename(tmp, g.target)
	}
}
