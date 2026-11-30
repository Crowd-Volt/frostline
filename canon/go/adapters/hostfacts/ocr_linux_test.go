package hostfacts

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"sort"
	"strings"
	"sync"
	"testing"
	"time"

	"frostline/adapters/pyruntime"
	"frostline/domain/observe"
	"frostline/ports"
)

// The OCR adapter against Python's own runs (domain/observe/testdata/ocr_oracle.json, made by ocr_oracle_gen.py): the engine
// lookup, the four tesseract passes (arguments, environment, the PGM each reads), the fetch's tool runs, and a real read when a
// tesseract is at hand.

type ocrOracleRun struct {
	Name string   `json:"name"`
	Omp  string   `json:"omp"`
	Sha  string   `json:"sha"`
	Argv []string `json:"argv"`
}

type ocrAdapterOracle struct {
	Passes struct {
		Frame string         `json:"frame"`
		Runs  []ocrOracleRun `json:"runs"`
	} `json:"passes"`
	Images []struct {
		Name string `json:"name"`
		RGBA string `json:"rgba"`
		W    int    `json:"w"`
		H    int    `json:"h"`
	} `json:"images"`
	Engines []struct {
		Engine *struct {
			Bin      string `json:"bin"`
			From     string `json:"from"`
			LD       string `json:"ld"`
			Tessdata string `json:"tessdata"`
		} `json:"engine"`
		Layout  string   `json:"layout"`
		Entries []string `json:"entries"`
		OnPath  bool     `json:"on_path"`
	} `json:"engines"`
	Real []struct {
		Name    string `json:"name"`
		RGBA    string `json:"rgba"`
		Version string `json:"version"`
		Lines   []struct {
			Text  string `json:"text"`
			Words []struct {
				Text string     `json:"text"`
				Pass string     `json:"pass"`
				Box  [4]float64 `json:"box"`
				Conf float64    `json:"conf"`
			} `json:"words"`
			Box  [4]float64 `json:"box"`
			Conf float64    `json:"conf"`
		} `json:"lines"`
		W int `json:"w"`
		H int `json:"h"`
	} `json:"real"`
	Fetch struct {
		Tools  map[string]string `json:"tools"`
		From   string            `json:"from"`
		Log    []string          `json:"log"`
		Notes  []string          `json:"notes"`
		Record int               `json:"record"`
	} `json:"fetch"`
}

func loadOCRAdapterOracle(t *testing.T) *ocrAdapterOracle {
	t.Helper()
	raw, err := os.ReadFile(filepath.Join("..", "..", "domain", "observe", "testdata", "ocr_oracle.json"))
	if err != nil {
		t.Fatal(err)
	}
	var o ocrAdapterOracle
	if err := json.Unmarshal(raw, &o); err != nil {
		t.Fatal(err)
	}
	return &o
}

func envValue(env []string, name string) string {
	value := ""
	for _, kv := range env {
		if v, ok := strings.CutPrefix(kv, name+"="); ok {
			value = v
		}
	}
	return value
}

func writeExecutable(t *testing.T, path, body string) {
	t.Helper()
	if err := os.MkdirAll(filepath.Dir(path), 0o750); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(body), 0o755); err != nil { //nolint:gosec // a test tool
		t.Fatal(err)
	}
}

func TestOCREngineLookupEqualsPython(t *testing.T) {
	t.Parallel()
	o := loadOCRAdapterOracle(t)
	extra := ""
	if have := os.Getenv("LD_LIBRARY_PATH"); have != "" {
		extra = ":" + have
	}
	for _, tc := range o.Engines {
		dir := t.TempDir()
		home, bin := filepath.Join(dir, "home"), filepath.Join(dir, "pathbin")
		for _, e := range tc.Entries {
			if strings.HasSuffix(e, "/") {
				if err := os.MkdirAll(filepath.Join(home, e), 0o750); err != nil {
					t.Fatal(err)
				}
			} else {
				writeExecutable(t, filepath.Join(home, e), "#!/bin/sh\n")
			}
		}
		if err := os.MkdirAll(bin, 0o750); err != nil {
			t.Fatal(err)
		}
		if tc.OnPath {
			writeExecutable(t, filepath.Join(bin, "tesseract"), "#!/bin/sh\n")
		}
		ocr := &OCR{home: home, path: bin}
		got, ok := ocr.engine()
		name := fmt.Sprintf("%s (on PATH %v)", tc.Layout, tc.OnPath)
		if tc.Engine == nil {
			if ok {
				t.Errorf("%s: engine %+v, Python finds none", name, got)
			}
			continue
		}
		rel := strings.NewReplacer(home, "<home>", bin, "<path>")
		ld, data := "", ""
		if got.from == "fetched" {
			ld, data = rel.Replace(strings.TrimSuffix(envValue(got.env, "LD_LIBRARY_PATH"), extra)), rel.Replace(envValue(got.env, "TESSDATA_PREFIX"))
		}
		if !ok || rel.Replace(got.bin) != tc.Engine.Bin || got.from != tc.Engine.From || ld != tc.Engine.LD || data != tc.Engine.Tessdata {
			t.Errorf("%s: engine %s from %s (LD %q, tessdata %q), Python %+v", name, got.bin, got.from, ld, data, *tc.Engine)
		}
	}
	if len(o.Engines) < 10 {
		t.Fatalf("only %d recorded lookups", len(o.Engines))
	}
}

func TestOCRPassesEqualPython(t *testing.T) {
	t.Parallel()
	o := loadOCRAdapterOracle(t)
	var rgba []byte
	var w, h int
	for _, im := range o.Images {
		if im.Name == o.Passes.Frame {
			var err error
			if rgba, err = base64.StdEncoding.DecodeString(im.RGBA); err != nil {
				t.Fatal(err)
			}
			w, h = im.W, im.H
		}
	}
	bin := t.TempDir()
	writeExecutable(t, filepath.Join(bin, "tesseract"), "#!/bin/sh\n")
	var mu sync.Mutex
	var runs []ocrOracleRun
	ocr := &OCR{home: filepath.Join(t.TempDir(), "ocr"), path: bin, timeout: time.Minute,
		run: func(_ context.Context, c *toolCmd) (toolResult, error) {
			pgm, err := os.ReadFile(c.Args[0])
			if err != nil {
				return toolResult{}, fmt.Errorf("read the pass's image: %w", err)
			}
			sum := sha256.Sum256(pgm)
			argv := slices.Clone(c.Args)
			argv[0] = filepath.Base(argv[0])
			mu.Lock()
			defer mu.Unlock()
			runs = append(runs, ocrOracleRun{Name: argv[0], Omp: envValue(c.Env, "OMP_THREAD_LIMIT"), Sha: hex.EncodeToString(sum[:]), Argv: argv})
			if c.Bin != filepath.Join(bin, "tesseract") {
				return toolResult{}, fmt.Errorf("ran %s", c.Bin)
			}
			return toolResult{Stdout: "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"}, nil
		}}
	lines, err := ocr.ReadText(t.Context(), ports.Pixels{RGBA: rgba, Width: w, Height: h}, false, nil)
	if err != nil || len(lines) != 0 {
		t.Fatalf("read %v %v", lines, err)
	}
	sort.Slice(runs, func(i, j int) bool { return runs[i].Name+runs[i].Argv[3] < runs[j].Name+runs[j].Argv[3] })
	want := slices.Clone(o.Passes.Runs)
	sort.Slice(want, func(i, j int) bool { return want[i].Name+want[i].Argv[3] < want[j].Name+want[j].Argv[3] })
	if len(runs) != len(want) {
		t.Fatalf("%d passes, Python %d", len(runs), len(want))
	}
	for i := range want {
		if runs[i].Name != want[i].Name || runs[i].Omp != want[i].Omp || runs[i].Sha != want[i].Sha || !slices.Equal(runs[i].Argv, want[i].Argv) {
			t.Errorf("pass %+v, Python %+v", runs[i], want[i])
		}
	}
}

func TestOCRFailsWithoutAnEngineWhenFetchIsOff(t *testing.T) {
	t.Parallel()
	ocr := &OCR{home: filepath.Join(t.TempDir(), "ocr"), path: t.TempDir(), timeout: time.Minute, run: runTool}
	if _, err := ocr.ReadText(t.Context(), ports.Pixels{RGBA: make([]byte, 16), Width: 2, Height: 2}, false, nil); err == nil {
		t.Fatal("an OCR with no engine read text")
	}
}

func TestOCRFetchRunsPythonsTools(t *testing.T) {
	t.Parallel()
	o := loadOCRAdapterOracle(t)
	work := t.TempDir()
	bin, log := filepath.Join(work, "bin"), filepath.Join(work, "log")
	for name, body := range o.Fetch.Tools {
		writeExecutable(t, filepath.Join(bin, name), fmt.Sprintf("#!/bin/sh\necho \"%s|$(pwd -P)|$*\" >> \"$FETCH_LOG\"\n%s", name, body))
	}
	if err := os.Mkdir(filepath.Join(work, "state"), 0o750); err != nil {
		t.Fatal(err)
	}
	ocr := &OCR{home: filepath.Join(work, "state", "ocr"), path: bin + ":/usr/bin:/bin", timeout: time.Minute,
		run: func(ctx context.Context, c *toolCmd) (toolResult, error) {
			c.Env = withEnv(c.Env, "FETCH_LOG", log)
			return runTool(ctx, c)
		}}
	var note bytes.Buffer
	eng, err := ocr.fetch(t.Context(), &note)
	if err != nil {
		t.Fatal(err)
	}
	cwd, err := os.Getwd()
	if err != nil {
		t.Fatal(err)
	}
	raw, err := os.ReadFile(log) //nolint:gosec // the test's own log
	if err != nil {
		t.Fatal(err)
	}
	stage := regexp.MustCompile(`ocr\.[A-Za-z0-9_]+`)
	var got []string
	for _, line := range strings.Split(strings.TrimSpace(string(raw)), "\n") {
		got = append(got, stage.ReplaceAllString(strings.NewReplacer(work, "<w>", cwd, "<cwd>").Replace(line), "ocr.X"))
	}
	if !slices.Equal(got, o.Fetch.Log) {
		t.Errorf("tool runs\n%s\nPython\n%s", strings.Join(got, "\n"), strings.Join(o.Fetch.Log, "\n"))
	}
	if eng.from != o.Fetch.From || eng.bin != filepath.Join(work, "state", "ocr", "usr", "bin", "tesseract") {
		t.Errorf("engine %+v", eng)
	}
	if strings.TrimSpace(note.String()) != o.Fetch.Notes[0] {
		t.Errorf("note %q, Python %q", note.String(), o.Fetch.Notes)
	}
	record, err := os.ReadFile(filepath.Join(work, "state", "ocr", "frostline-ocr.json")) //nolint:gosec // the test's own state
	var packages struct {
		Packages int `json:"packages"`
	}
	if err != nil || json.Unmarshal(record, &packages) != nil || packages.Packages != o.Fetch.Record {
		t.Errorf("record %q (%v), Python %d packages", record, err, o.Fetch.Record)
	}
	if again, err := ocr.fetch(t.Context(), nil); err != nil || again.bin != eng.bin {
		t.Errorf("a second fetch: %+v %v", again, err)
	}
	if _, err := os.Stat(filepath.Join(work, "state", "ocr.lock")); err != nil {
		t.Errorf("the fetch lock is Python's: %v", err)
	}
}

// realTesseract is a Tesseract to run: on the secure PATH, or the fetched package root FROSTLINE_OCR_TEST_HOME names (a test
// setting; the core reads only the PATH and the state's own copy).
func realTesseract(t *testing.T) *OCR {
	t.Helper()
	if home := os.Getenv("FROSTLINE_OCR_TEST_HOME"); home != "" {
		if _, ok := ocrHomeEngine(home); ok {
			return &OCR{home: home, path: t.TempDir(), timeout: time.Minute, run: runTool}
		}
	}
	if _, ok := lookTool(pyruntime.SecurePath, "tesseract"); ok {
		return &OCR{home: filepath.Join(t.TempDir(), "ocr"), path: pyruntime.SecurePath, timeout: time.Minute, run: runTool}
	}
	t.Skip("no tesseract on PATH and FROSTLINE_OCR_TEST_HOME names no fetched copy (the kit fetches one into STATE/ocr on first use)")
	return nil
}

func TestOCRReadsWhatPythonReadsWithTesseract(t *testing.T) {
	t.Parallel()
	o := loadOCRAdapterOracle(t)
	ocr := realTesseract(t)
	eng, _ := ocr.engine()
	version, err := runTool(t.Context(), &toolCmd{Bin: eng.bin, Args: []string{"--version"}, Env: eng.env})
	if err != nil || len(o.Real) == 0 {
		t.Fatalf("tesseract --version: %v (%d recorded reads)", err, len(o.Real))
	}
	for _, r := range o.Real {
		if first := strings.SplitN(strings.TrimSpace(version.Stdout), "\n", 2)[0]; first != r.Version {
			t.Skipf("%s here; Python's reads were recorded with %s", first, r.Version)
		}
		rgba, err := base64.StdEncoding.DecodeString(r.RGBA)
		if err != nil {
			t.Fatal(err)
		}
		lines, err := ocr.ReadText(t.Context(), ports.Pixels{RGBA: rgba, Width: r.W, Height: r.H}, false, nil)
		if err != nil {
			t.Fatal(err)
		}
		if len(lines) != len(r.Lines) {
			t.Fatalf("%s: lines %+v, Python %+v", r.Name, lines, r.Lines)
		}
		for i, want := range r.Lines {
			g := lines[i]
			words := make([]observe.OCRWord, len(want.Words))
			for j, w := range want.Words {
				words[j] = observe.OCRWord(w)
			}
			if g.Text != want.Text || g.Conf != want.Conf || g.Box != want.Box || !slices.Equal(g.Words, words) {
				t.Errorf("%s line %d: %+v, Python %+v", r.Name, i, g, want)
			}
		}
		if len(observe.OCRFind(lines, r.Lines[0].Text, true)) == 0 {
			t.Errorf("%s: find does not see %q in its own read", r.Name, r.Lines[0].Text)
		}
	}
}
