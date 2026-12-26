package compare

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"os"
	"path/filepath"
	"reflect"
	"regexp"
	"slices"
	"strings"
	"testing"

	"frostline/cli/lookdiff"
)

// The fixtures under testdata/parity were recorded from the Python frostline_compare on scripted passes (recorded observations in
// inputs/, replies of the verbs in scenario.json). expected.json holds what the Python produced: exit code, result.json, report.md,
// the files it left and the calls it made. The Go compare must give the same on the same inputs.

var pathPattern = regexp.MustCompile(`/[^\s'",]*/([^/\s'",]+)`)

func normText(s string) string { return pathPattern.ReplaceAllString(s, "$1") }

func normCall(root string, args []string) []string {
	out := make([]string, 0, len(args))
	for _, a := range args {
		switch {
		case strings.HasSuffix(a, "login.yaml"):
			a = "{flow}"
		case strings.HasSuffix(a, "Base.app"):
			a = "{base}"
		case strings.HasSuffix(a, "Head.app"):
			a = "{head}"
		}
		out = append(out, strings.ReplaceAll(a, root, "{root}"))
	}
	return out
}

func normResult(t *testing.T, raw []byte) map[string]any {
	t.Helper()
	res := map[string]any{}
	if err := json.Unmarshal(raw, &res); err != nil {
		t.Fatal(err)
	}
	for _, k := range []string{"took_s", "recipe", "report"} {
		delete(res, k)
	}
	artifacts := object(t, res["artifacts"])
	delete(artifacts, "dir")
	delete(artifacts, "bytes")
	if passes, ok := res["passes"].([]any); ok {
		for _, p := range passes {
			pass := object(t, p)
			delete(pass, "launch_s")
			delete(pass, "recipe_s")
			pass["app"] = normText(text(t, pass["app"]))
		}
	}
	for _, k := range []string{"flow", "error", "next"} {
		if v, ok := res[k].(string); ok {
			res[k] = normText(v)
		}
	}
	for _, side := range []string{"base", "head"} {
		b := object(t, res[side])
		b["app"] = normText(text(t, b["app"]))
	}
	return res
}

func makeApps(t *testing.T, root string) {
	t.Helper()
	for name, body := range map[string]string{"Base.app": "bin", "Head.app": "bin2"} {
		dir := filepath.Join(root, name)
		for path, content := range map[string]string{"Info.plist": "<plist/>", "App": body, "Res/a.txt": "a"} {
			err := os.MkdirAll(filepath.Dir(filepath.Join(dir, path)), 0o755) // #nosec G301 -- a test fixture
			if err != nil {
				t.Fatal(err)
			}
			err = os.WriteFile(filepath.Join(dir, path), []byte(content), 0o644) // #nosec G306 -- a test fixture
			if err != nil {
				t.Fatal(err)
			}
		}
	}
	for path, content := range map[string]string{
		"login.yaml":          "appId: com.x.App\n---\n- tapOn: \"Buy\"\n",
		".maestro/login.yaml": "appId: com.x.App\n---\n- runFlow: sub/a.yaml\n",
		".maestro/sub/a.yaml": "appId: com.x.App\n---\n- tapOn: \"Buy\"\n",
	} {
		err := os.MkdirAll(filepath.Dir(filepath.Join(root, path)), 0o755) // #nosec G301 -- a test fixture
		if err != nil {
			t.Fatal(err)
		}
		err = os.WriteFile(filepath.Join(root, path), []byte(content), 0o644) // #nosec G306 -- staged/fixture files are readable by design
		if err != nil {
			t.Fatal(err)
		}
	}
}

type scenario struct {
	Argv    []string `json:"argv"`
	Approve *struct {
		Name    string `json:"name"`
		Content string `json:"content"`
	} `json:"approve"`
	Replies []struct {
		RC  *int            `json:"rc"`
		Res json.RawMessage `json:"res"`
	} `json:"replies"`
}

type expectation struct {
	Result map[string]any    `json:"result"`
	Files  map[string]string `json:"files"`
	Error  *struct {
		Kind    string `json:"kind"`
		Message string `json:"message"`
		Code    int    `json:"code"`
	} `json:"error"`
	Report string     `json:"report"`
	Calls  [][]string `json:"calls"`
	Code   int        `json:"code"`
}

func listFiles(t *testing.T, out string) map[string]string {
	t.Helper()
	listing := map[string]string{}
	_ = filepath.WalkDir(out, func(path string, entry os.DirEntry, err error) error {
		rel, _ := filepath.Rel(out, path)
		if err != nil || entry.IsDir() || strings.HasPrefix(rel, "runs") || rel == "result.json" {
			return err
		}
		data, readErr := os.ReadFile(path) // #nosec G304 -- a recorded fixture
		if readErr != nil {
			t.Fatal(readErr)
		}
		if strings.HasSuffix(rel, ".png") {
			img, _ := lookdiff.DecodePNG(data)
			if img == nil {
				t.Fatalf("%s is not a picture we can read", rel)
			}
			sum := sha256.Sum256(img.Pix)
			listing[rel] = "png " + itoa(img.W) + "x" + itoa(img.H) + " " + hex.EncodeToString(sum[:])[:16]
		} else {
			listing[rel] = normText(string(data))
		}
		return nil
	})
	return listing
}

// under is the test's own reading of a path the caller gave, independent of the code under test.
func under(root, path string) string {
	if strings.HasPrefix(path, "/") {
		return path
	}
	return filepath.Join(root, path)
}

func itoa(n int) string { b, _ := json.Marshal(n); return string(b) }

// checkStaged fails unless the staged flow, and with a tree its sibling files, are readable by other users: the box's `flow` copies
// them again and drops what only their owner can read.
func checkStaged(t *testing.T, flow string, tree bool) {
	t.Helper()
	names := []string{flow}
	if tree {
		names = append(names, filepath.Join(filepath.Dir(flow), "sub", "a.yaml"))
	}
	for _, name := range names {
		info, err := os.Stat(name)
		if err != nil {
			t.Errorf("the flow call names %s, which is not staged: %v", name, err)
			continue
		}
		if info.Mode().Perm()&0o044 == 0 {
			t.Errorf("%s is %o: nobody but its owner can read it", name, info.Mode().Perm())
		}
	}
}

func TestParityWithThePythonCompare(t *testing.T) {
	names, _ := filepath.Glob("testdata/parity/*/scenario.json")
	if len(names) == 0 {
		t.Fatal("no parity scenarios recorded")
	}
	for _, name := range names {
		dir := filepath.Dir(name)
		t.Run(filepath.Base(dir), func(t *testing.T) {
			var sc scenario
			var want expectation
			read := func(file string, into any) {
				raw, err := os.ReadFile(filepath.Join(dir, file)) // #nosec G304 -- a recorded fixture
				if err != nil {
					t.Fatal(err)
				}
				if err := json.Unmarshal(raw, into); err != nil {
					t.Fatal(err)
				}
			}
			read("scenario.json", &sc)
			read("expected.json", &want)
			var inputs map[string]map[string]struct {
				Meta map[string]any `json:"meta"`
				PNG  []byte         `json:"png"`
			}
			read("inputs.json", &inputs)
			root := t.TempDir()
			makeApps(t, root)
			if sc.Approve != nil {
				err := os.WriteFile(filepath.Join(root, sc.Approve.Name), []byte(sc.Approve.Content), 0o644) // #nosec G306 -- a test fixture
				if err != nil {
					t.Fatal(err)
				}
			}
			for i, a := range sc.Argv {
				sc.Argv[i] = strings.ReplaceAll(a, "{root}", root)
			}
			outDir := filepath.Join(root, "out")
			if i := slices.Index(sc.Argv, "--out"); i >= 0 {
				outDir = under(root, sc.Argv[i+1])
			}
			var calls [][]string
			invoke := func(_ context.Context, args []string) (int, Answer) {
				args = asFlow(args)
				i := len(calls)
				calls = append(calls, normCall(root, args))
				rc, res := 0, Answer{OK: json.RawMessage("true")}
				if i < len(sc.Replies) {
					if r := sc.Replies[i]; r.RC != nil || r.Res != nil {
						if r.RC != nil {
							rc = *r.RC
						}
						if r.Res != nil {
							res = Answer{}
							_ = json.Unmarshal(r.Res, &res)
						}
					}
				}
				if args[0] == "flow" {
					// what the box's own `flow` sees: the staged flow (and its tree) must be there and readable by others
					checkStaged(t, args[1], strings.Contains(strings.Join(sc.Argv, " "), ".maestro"))
				}
				if args[0] == "flow" && rc == 0 {
					output := args[slices.Index(args, "--output")+1]
					dst := filepath.Join(under(root, output), "observe")
					for n, step := range inputs[filepath.Base(output)] {
						err := os.MkdirAll(dst, 0o700)
						if err != nil {
							t.Fatal(err)
						}
						meta, _ := json.Marshal(step.Meta)
						err = os.WriteFile(filepath.Join(dst, n+".json"), meta, 0o600) // #nosec G306 -- staged/fixture files are readable by design
						if err != nil {
							t.Fatal(err)
						}
						err = os.WriteFile(filepath.Join(dst, n+".png"), step.PNG, 0o600) // #nosec G306 -- staged/fixture files are readable by design
						if err != nil {
							t.Fatal(err)
						}
					}
				}
				return rc, res
			}
			options, problem := Parse(sc.Argv)
			if problem != nil {
				t.Fatalf("parse: %v", problem)
			}
			code, result, problem := Run(context.Background(), options, &Env{Invoke: invoke, Say: func(string) {}, Cwd: root, Home: root, TempDir: t.TempDir()})
			if want.Error != nil {
				if problem == nil || problem.Kind != want.Error.Kind || problem.Code != want.Error.Code || normText(problem.Message) != want.Error.Message {
					t.Fatalf("error = %+v, want %+v", problem, want.Error)
				}
				return
			}
			if problem != nil {
				t.Fatalf("run: %v", problem)
			}
			if code != want.Code {
				t.Errorf("exit code %d, want %d", code, want.Code)
			}
			if !reflect.DeepEqual(calls, want.Calls) {
				t.Errorf("calls\n got %v\nwant %v", calls, want.Calls)
			}
			raw, err := os.ReadFile(filepath.Join(outDir, "result.json")) // #nosec G304 -- a recorded fixture
			if err != nil {
				t.Fatal(err)
			}
			if got := normResult(t, raw); !reflect.DeepEqual(got, want.Result) {
				g, _ := json.MarshalIndent(got, "", " ")
				w, _ := json.MarshalIndent(want.Result, "", " ")
				t.Errorf("result.json differs\n got %s\nwant %s", g, w)
			}
			report, _ := os.ReadFile(filepath.Join(outDir, "report.md")) // #nosec G304 -- a recorded fixture
			if normText(string(report)) != normText(want.Report) {
				t.Errorf("report.md\n got %q\nwant %q", report, want.Report)
			}
			if got := listFiles(t, outDir); !reflect.DeepEqual(got, normFiles(want.Files)) {
				t.Errorf("files\n got %v\nwant %v", got, want.Files)
			}
			if strings.Join(result.Report, "\n")+"\n" != string(report) {
				t.Errorf("the printed report is not report.md")
			}
		})
	}
}

func TestParseMatchesThePythonParser(t *testing.T) {
	var cases []struct {
		OK *struct {
			BaseApp    string  `json:"base_app"`
			HeadApp    string  `json:"head_app"`
			Flow       string  `json:"flow"`
			Out        *string `json:"out"`
			Approve    *string `json:"approve"`
			HeadReady  *string `json:"head_ready"`
			Pixels     string  `json:"pixels"`
			Deadline   float64 `json:"deadline"`
			ReportOnly bool    `json:"report_only"`
		} `json:"ok"`
		Error *struct {
			Kind    string `json:"kind"`
			Message string `json:"message"`
			Code    int    `json:"code"`
		} `json:"error"`
		Argv []string `json:"argv"`
	}
	raw, err := os.ReadFile("testdata/parity/parse.json") // #nosec G304 -- a recorded fixture
	if err != nil {
		t.Fatal(err)
	}
	if err := json.Unmarshal(raw, &cases); err != nil {
		t.Fatal(err)
	}
	str := func(p *string) string {
		if p == nil {
			return ""
		}
		return *p
	}
	for _, c := range cases {
		o, problem := Parse(c.Argv)
		switch {
		case c.OK != nil:
			want := Options{BaseApp: c.OK.BaseApp, HeadApp: c.OK.HeadApp, Flow: c.OK.Flow, Out: str(c.OK.Out), Approve: str(c.OK.Approve),
				HeadReady: str(c.OK.HeadReady), Pixels: c.OK.Pixels, Deadline: c.OK.Deadline, ReportOnly: c.OK.ReportOnly}
			if problem != nil || *o != want {
				t.Errorf("%v: got %+v, %v; want %+v", c.Argv, o, problem, want)
			}
		case problem == nil:
			t.Errorf("%v: accepted, want %q", c.Argv, c.Error.Message)
		case problem.Kind != c.Error.Kind || problem.Code != c.Error.Code:
			t.Errorf("%v: %s/%d, want %s/%d", c.Argv, problem.Kind, problem.Code, c.Error.Kind, c.Error.Code)
		}
	}
}

func normFiles(files map[string]string) map[string]string {
	out := make(map[string]string, len(files))
	for name, content := range files {
		if !strings.HasPrefix(content, "png ") {
			content = normText(content)
		}
		out[name] = content
	}
	return out
}

func object(t *testing.T, v any) map[string]any {
	t.Helper()
	m, ok := v.(map[string]any)
	if !ok {
		t.Fatalf("%v is not an object", v)
	}
	return m
}

func text(t *testing.T, v any) string {
	t.Helper()
	s, ok := v.(string)
	if !ok {
		t.Fatalf("%v is not a string", v)
	}
	return s
}
