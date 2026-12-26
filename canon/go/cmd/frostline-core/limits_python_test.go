package main

import (
	"bytes"
	"encoding/json"
	"math"
	"math/rand/v2"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
	"time"

	"frostline/domain/limits"
)

type limitsCase struct {
	Lines [][2]any `json:"lines"` // [file, base64 line from the mark on]
}

type limitsAnswer struct {
	Note    *string          `json:"note"`
	Rows    []map[string]any `json:"rows"`
	Entries []map[string]any `json:"entries"`
	Texts   []string         `json:"texts"`
	Hits    int              `json:"hits"`
	Present bool             `json:"present"`
}

func runLimitsOracle(t *testing.T, cases []limitsCase) []limitsAnswer {
	t.Helper()
	if _, err := exec.LookPath("python3"); err != nil {
		t.Skip("no python3")
	}
	in, err := json.Marshal(cases)
	if err != nil {
		t.Fatal(err)
	}
	cmd := exec.CommandContext(t.Context(), "python3", "-I", filepath.Join("testdata", "limits_oracle.py"), //nolint:gosec // the kit's own oracle
		filepath.Join("..", "..", "..", "stack", "tools"))
	cmd.Stdin = bytes.NewReader(in)
	cmd.Env = append(os.Environ(), "TMPDIR="+t.TempDir())
	var stderr bytes.Buffer
	cmd.Stderr = &stderr
	raw, err := cmd.Output()
	if err != nil {
		t.Fatalf("oracle: %v\n%s", err, stderr.String())
	}
	var out []limitsAnswer
	if err := json.Unmarshal(raw, &out); err != nil || len(out) != len(cases) {
		t.Fatalf("oracle output: %v (%d)", err, len(out))
	}
	return out
}

func rowJSON(t *testing.T, r *limits.Row) map[string]any {
	t.Helper()
	m := map[string]any{"name": r.Name, "lane": r.Lane, "pid": r.PID, "proc": r.Proc, "value": r.Value, "limit": r.Limit,
		"real": r.Real, "action": r.Action, "n": r.N, "t_us": r.TUS, "file": r.File}
	b, err := json.Marshal(m)
	if err != nil {
		t.Fatal(err)
	}
	var back map[string]any
	if err := json.Unmarshal(b, &back); err != nil {
		t.Fatal(err)
	}
	return back
}

func asJSON(t *testing.T, v any) any {
	t.Helper()
	b, err := json.Marshal(v)
	if err != nil {
		t.Fatal(err)
	}
	var back any
	if err := json.Unmarshal(b, &back); err != nil {
		t.Fatal(err)
	}
	return back
}

func line(fields string) []byte { return []byte(fields) }

// A number beyond 64 bits is read as absent; Python keeps it (no Frostline layer writes one).
func TestLimitsReadAnOutOfRangeNumberAsAbsent(t *testing.T) {
	t.Parallel()
	r, ok := limits.ParseLine([]byte("name=unit-memory n=99999999999999999999 value=9223372036854775808"))
	if !ok || r.N != 1 || r.Value != nil {
		t.Fatalf("%+v %v", r, ok)
	}
}

// The Go limit reader answers as frostline_runs does, row for row and entry for entry, on fixed and generated lines.
func TestLimitsMatchThePythonReader(t *testing.T) {
	t.Parallel()
	fixed := [][]string{
		{"name=live-scenes lane=lab2 pid=41 proc=App value=7 limit=6 action=refused n=3 t_us=1000 real=unbounded"},
		{"name=live-scenes pid=41 proc=App n=1 t_us=50", "name=live-scenes pid=41 proc=App n=4 t_us=90 value=9",
			"name=live-scenes pid=42 proc=Ext n=2 t_us=20", "name=metal-drawable-pool action=high-water value=12 limit=16 pid=7 proc=App"},
		{"name=custom-bound lane=lab9 n=2", "name=other-bound n=0 value=-3", "name=guest-confinement-setup proc=lsd value=77 pid=9"},
		{"name=BAD n=1", "name=-x n=1", "name= n=1", "lane=lab3 n=1", "name=" + strings.Repeat("a", 65)},
		{"name=scene-layers value=1_000 limit=+5 n=٣ pid=0x10 t_us=1__0", "name=scene-layers value=_1 limit=1_ n=--2"},
		{"name=live-scenes name=scene-layers n=2 proc=first proc=" + strings.Repeat("é", 80), "name=a\tlane=x y n=1"},
		{"name=live-scenes n=1 real=" + strings.Repeat("r", 40) + " action=" + strings.Repeat("z", 40)},
		{"name=unit-memory n=922337203685477580 value=5", "name=unit-pids n=3 value=1\x1cvalue=2 xname=foo"},
		{"name=app-descriptors \xff\xfe n=2 value=8 \xc3"},
		{"name=workqueue-threads action=high-water n=5 pid=1 value=3", "name=workqueue-threads action=high-water n=5 pid=2 value=4"},
		// runs of letters the key pattern retries through (the scan skips a failed run in one step)
		{"abcname=live-scenes n=1", "zz_z= name=live-scenes x_name= n=2 lane=a=b", "name=live-scenes " + strings.Repeat("q", 560) + " n=3",
			"name=scene-layers proc=" + strings.Repeat("ab", 200) + "= n=4", "name=live-scenes n=5 " + strings.Repeat("k", 500) + "=v"},
	}
	var everyLimit []string // more than NoteMax characters of hits: the note is cut
	for _, name := range []string{"mach-msg2-refused", "workqueue-threads", "workqueue-request-queue", "workloop-table", "uis-daemon-clients",
		"ulock-waiter-table", "objc-thread-scan-snapshot", "scene-layers", "view-service-hid-slots", "live-scenes",
		"metal-drawable-pool", "metal-msl-compile-wait", "metal-shader-slow", "metal-drawables-in-flight", "unit-pids", "unit-memory"} {
		everyLimit = append(everyLimit, "name="+name+" n=1 value=2 limit=1 proc=App")
	}
	fixed = append(fixed, everyLimit)
	r := rand.New(rand.NewPCG(1, 2)) //nolint:gosec // reproducible test input
	keys := []string{"name", "lane", "pid", "proc", "value", "limit", "real", "action", "n", "t_us", "x_y"}
	vals := []string{"live-scenes", "scene-layers", "custom-1", "7", "-2", "0", "1_0", "high-water", "refused", "App", "é", "", "4" + strings.Repeat("0", 17)}
	for range 60 {
		var lines []string
		for range 1 + r.IntN(6) {
			var b strings.Builder
			for range 1 + r.IntN(8) {
				b.WriteString(keys[r.IntN(len(keys))] + "=" + vals[r.IntN(len(vals))] + []string{" ", "  ", "\t", " x "}[r.IntN(4)])
			}
			lines = append(lines, b.String())
		}
		fixed = append(fixed, lines)
	}
	cases := make([]limitsCase, len(fixed))
	for i, ls := range fixed {
		for j, l := range ls {
			cases[i].Lines = append(cases[i].Lines, [2]any{[]string{"stderr.log", "server.log"}[j%2], line(l)})
		}
	}
	py := runLimitsOracle(t, cases)
	for i, c := range cases {
		rows := []limits.Row{}
		for _, l := range c.Lines {
			raw, ok := l[1].([]byte)
			if !ok {
				t.Fatal("case line")
			}
			row, ok := limits.ParseLine(raw)
			if ok {
				row.File, _ = l[0].(string)
				rows = append(rows, row)
			}
		}
		gotRows := []map[string]any{}
		for k := range rows {
			gotRows = append(gotRows, rowJSON(t, &rows[k]))
		}
		if !reflect.DeepEqual(asJSON(t, gotRows), asJSON(t, py[i].Rows)) {
			t.Errorf("case %d rows:\n go %v\n py %v", i, gotRows, py[i].Rows)
			continue
		}
		entries := limits.Aggregate(rows)
		if !reflect.DeepEqual(asJSON(t, entries), asJSON(t, py[i].Entries)) {
			t.Errorf("case %d entries:\n go %v\n py %v", i, asJSON(t, entries), py[i].Entries)
			continue
		}
		texts := []string{}
		for k := range entries {
			texts = append(texts, limits.Text(&entries[k]))
		}
		if !reflect.DeepEqual(asJSON(t, texts), asJSON(t, py[i].Texts)) {
			t.Errorf("case %d texts:\n go %q\n py %q", i, texts, py[i].Texts)
		}
		hits, note, present := limits.Status(entries)
		if hits != py[i].Hits || present != py[i].Present || !reflect.DeepEqual(note, py[i].Note) {
			t.Errorf("case %d status: go %d %v %v, py %d %v %v", i, hits, note, present, py[i].Hits, py[i].Note, py[i].Present)
		}
	}
}

// A long run of letters costs about what a line of words of the same length does: the key scan does not retry through
// the run from each of its letters (REVIEW-1595 r2: that cost the line's length squared, per guest line).
func TestParseLineCostIsLinear(t *testing.T) {
	words := []byte("frostline-limit-hit name=live-scenes " + strings.Repeat("q ", 280))
	run := []byte("frostline-limit-hit name=live-scenes " + strings.Repeat("q", 560))
	cost := func(line []byte) time.Duration {
		best := time.Duration(math.MaxInt64)
		for range 5 {
			t0 := time.Now()
			for range 200 {
				limits.ParseLine(line)
			}
			best = min(best, time.Since(t0))
		}
		return best
	}
	if w, r := cost(words), cost(run); r > 8*w {
		t.Fatalf("a run of letters took %v, words %v", r, w)
	}
}
