package codemode

import (
	"bufio"
	"bytes"
	"encoding/json"
	"errors"
	"os"
	"os/exec"
	"slices"
	"strings"
	"testing"
)

// oracleLine is one rendering of the Python modules this package replaces.
type oracleLine struct {
	Kind    string       `json:"kind"`
	Text    string       `json:"text"`
	Execute string       `json:"execute"`
	Types   string       `json:"types"`
	Prelude string       `json:"prelude"`
	Body    string       `json:"body"`
	Caps    []Capability `json:"caps"`
	Entries []Entry      `json:"entries"`
}

// TestPythonParity checks that the Go surface renders exactly what frostline_code_mode.py and frostline_run.py render
// today: entries, the execute description, fl.d.ts and the worker prelude. Search is only here (search_test.go).
func TestPythonParity(t *testing.T) {
	if _, err := exec.LookPath("python3"); err != nil {
		t.Skip("Python supplied by the CLI check environment")
	}
	data, err := exec.CommandContext(t.Context(), "python3", "-B", "oracle.py").Output()
	if err != nil {
		var failure *exec.ExitError
		if errors.As(err, &failure) {
			t.Log(string(failure.Stderr))
		}
		t.Fatal(err)
	}
	surfaces := map[string]*Surface{}
	surfaceFor := func(caps []Capability) *Surface {
		key, _ := json.Marshal(caps)
		if surfaces[string(key)] == nil {
			loaded, loadErr := Load(caps)
			if loadErr != nil {
				t.Fatal(loadErr)
			}
			surfaces[string(key)] = loaded
		}
		return surfaces[string(key)]
	}
	scanner := bufio.NewScanner(bytes.NewReader(data))
	scanner.Buffer(make([]byte, 1<<16), 1<<24)
	var checked int
	for scanner.Scan() {
		var line oracleLine
		if err := json.Unmarshal(scanner.Bytes(), &line); err != nil {
			t.Fatal(err)
		}
		switch line.Kind {
		case "fl.d.ts":
			if got := surfaceFor(nil).Types(); got != line.Text {
				t.Errorf("Types() differs from the checked-in fl.d.ts:\n%s", firstDifference(got, line.Text))
			}
		case "surface":
			surface := surfaceFor(line.Caps)
			if got := surface.Entries(); !slices.Equal(got, line.Entries) {
				t.Errorf("caps %v: entries differ (%d vs %d)", line.Caps, len(got), len(line.Entries))
			}
			if got := surface.ExecuteDescription(); got != line.Execute {
				t.Errorf("caps %v: execute description differs:\n%s", line.Caps, firstDifference(got, line.Execute))
			}
			if got := surface.Types(); got != line.Types {
				t.Errorf("caps %v: types differ:\n%s", line.Caps, firstDifference(got, line.Types))
			}
			if got := surface.Prelude(1700000000123); got != line.Prelude {
				t.Errorf("caps %v: prelude differs:\n%s", line.Caps, firstDifference(got, line.Prelude))
			}
			checked++
		case "guest":
			if got := GuestBody(line.Text); got != line.Body {
				t.Errorf("guest body of %q: %q, want %q", line.Text, got, line.Body)
			}
		default:
			t.Fatalf("unknown oracle line %q", line.Kind)
		}
	}
	if err := scanner.Err(); err != nil {
		t.Fatal(err)
	}
	if checked != 2 {
		t.Fatalf("oracle covered %d surfaces", checked)
	}
}

func firstDifference(got, want string) string {
	i := 0
	for i < len(got) && i < len(want) && got[i] == want[i] {
		i++
	}
	start := max(0, i-80)
	return "at byte " + itoa(i) + "\n got: " + clip(got, start) + "\nwant: " + clip(want, start)
}

func clip(s string, start int) string {
	if start >= len(s) {
		return "<end>"
	}
	return s[start:min(len(s), start+200)]
}

func itoa(n int) string {
	b, _ := json.Marshal(n)
	return string(b)
}

// TestMCPToolsMatchTheRecordedPythonList compares the MCP tool list with frostline_mcp.listed_tools() as recorded
// before the Python server was deleted. The execute description and the namespace enum follow the catalog; they are
// placeholders in the recording and checked against frostline_code_mode by TestPythonParity.
func TestMCPToolsMatchTheRecordedPythonList(t *testing.T) {
	for _, recording := range []struct {
		file  string
		style JSONStyle
	}{
		{"testdata/mcp-tools.json", JSONStyle{Compact: true}},
		// The --list-tools schema hash is taken over this form (json.dumps sort_keys, ensure_ascii).
		{"testdata/mcp-tools-sorted.json", JSONStyle{Compact: true, ASCII: true, SortKeys: true}},
	} {
		recorded, err := os.ReadFile(recording.file)
		if err != nil {
			t.Fatal(err)
		}
		for _, caps := range [][]Capability{nil, {"network-tape"}} {
			surface, err := Load(caps)
			if err != nil {
				t.Fatal(err)
			}
			quoted := make([]string, 0, len(surface.Namespaces()))
			for _, namespace := range surface.Namespaces() {
				quoted = append(quoted, Quote(namespace, recording.style.ASCII))
			}
			want := strings.NewReplacer(
				`"{EXECUTE}"`, Quote(surface.ExecuteDescription(), recording.style.ASCII),
				`"{NAMESPACES}"`, "["+strings.Join(quoted, ",")+"]",
			).Replace(strings.TrimSuffix(string(recorded), "\n"))
			if got := surface.MCPToolsJSON(recording.style); got != want {
				t.Fatalf("%s caps %v: MCP tools differ from the recorded Python list:\n%s", recording.file, caps, firstDifference(got, want))
			}
		}
	}
}
