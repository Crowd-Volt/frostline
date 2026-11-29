package logs

import (
	"bytes"
	_ "embed"
	"encoding/base64"
	"encoding/json"
	"slices"
	"strings"
	"testing"

	"frostline/domain/redact"
)

// testdata/window_oracle.json is Python's read_log_window (with a 200-byte window) and read_log_tail over generated files
// (testdata/window_oracle_gen.py, run from canon/stack/tools with OUT set).
//
//go:embed testdata/window_oracle.json
var windowOracleJSON []byte

type memFile []byte

func (m memFile) ReadAt(p []byte, off int64) (int, error) {
	r := bytes.NewReader(m)
	return r.ReadAt(p, off)
}
func (m memFile) Size() int64 { return int64(len(m)) }

// lastLines is the last want complete lines of f that keep accepts, as a read of the live log takes them, without scrubbing or keys.
func lastLines(f File, want int, keep func(string) bool, block, capBytes int64) (lines []string, start, end int64, cut bool, err error) {
	if capBytes == 0 {
		capBytes = TailMax
	}
	if block == 0 {
		block = Block
	}
	if end, err = lastNewline(f, f.Size(), block); err != nil || end == 0 {
		return []string{}, end, end, false, err
	}
	got, err := readTail(f, &tailRead{want: want, limit: end, block: block, capBytes: capBytes, maxLine: LiveLineMax, trailing: true,
		show: func(l rawLine) (string, bool) {
			text := redact.DecodeReplace(l.text)
			return text, keep == nil || keep(text)
		}})
	return got.lines, got.start, end, (len(got.lines) < want || got.full) && got.start > 0, err
}

// Python read a cursor from wherever it stood; a read now starts at a line. cursorInALine says c's cursor is in the middle of one.
func cursorInALine(data []byte, cursor *int64) bool {
	return cursor != nil && *cursor > 0 && *cursor < int64(len(data)) && data[*cursor-1] != '\n'
}

func TestWindowAndTailEqualPython(t *testing.T) {
	var oracle struct {
		Cases []struct {
			Cursor *int64 `json:"cursor"`
			Cap    *int64 `json:"cap"`
			Sub    string `json:"sub"`
			Kind   string `json:"kind"`
			Data   string `json:"data"`
			Want   struct {
				Lines []string `json:"lines"`
				Start int64    `json:"start"`
				End   int64    `json:"end"`
				Cut   bool     `json:"cut"`
			} `json:"want"`
			WantLines int   `json:"want_lines"`
			Block     int64 `json:"block"`
		} `json:"cases"`
	}
	if err := json.Unmarshal(windowOracleJSON, &oracle); err != nil {
		t.Fatal(err)
	}
	for i, c := range oracle.Cases {
		data, derr := base64.StdEncoding.DecodeString(c.Data)
		if derr != nil || data == nil {
			t.Fatalf("case %d: %v", i, derr)
		}
		f := memFile(data)
		var lines []string
		var start, end int64
		var cut bool
		var err error
		if strings.HasPrefix(c.Kind, "window") {
			lines, start, end, err = WindowRead(f, f.Size(), c.Cursor, 200)
			// Python then broke each line wherever splitlines does; Go keeps it whole, and the same bytes are in the view
			var broken []string
			for _, line := range lines {
				broken = append(broken, SplitLines(line)...)
			}
			// of a last line still being written Python showed what splitlines had already broken off it
			if unfinished := data[bytes.LastIndexByte(data, '\n')+1:]; len(unfinished) != 0 && end == int64(len(data)-len(unfinished)) {
				extra := max(0, len(SplitLines(redact.DecodeReplace(unfinished)))-1)
				c.Want.Lines = c.Want.Lines[:max(0, len(c.Want.Lines)-extra)]
			}
			// the empty pieces between two breaks are all that the two ways of counting differ in
			empty := func(line string) bool { return line == "" }
			lines, c.Want.Lines = slices.DeleteFunc(broken, empty), slices.DeleteFunc(c.Want.Lines, empty)
		} else {
			var keep func(string) bool
			if c.Sub != "" {
				keep = func(l string) bool { return strings.Contains(l, c.Sub) }
			}
			var capBytes int64
			if c.Cap != nil {
				capBytes = *c.Cap
			}
			lines, start, end, cut, err = lastLines(f, c.WantLines, keep, c.Block, capBytes)
		}
		if err != nil {
			t.Fatal(err)
		}
		if strings.HasPrefix(c.Kind, "window") && cursorInALine(data, c.Cursor) {
			// the rest of Python's lines, from the next line on
			if start != c.Want.Start && (start == 0 || data[start-1] != '\n') || len(lines) > len(c.Want.Lines) ||
				!slices.Equal(lines, c.Want.Lines[len(c.Want.Lines)-len(lines):]) {
				t.Fatalf("case %d (%q, cursor %d): lines %q start %d end %d, Python %q", i, data, *c.Cursor, lines, start, end, c.Want.Lines)
			}
			continue
		}
		if !slices.Equal(lines, c.Want.Lines) && (len(lines) != 0 || len(c.Want.Lines) != 0) || start != c.Want.Start || end != c.Want.End ||
			(!strings.HasPrefix(c.Kind, "window") && cut != c.Want.Cut) {
			t.Fatalf("case %d (%s, %q): lines %q start %d end %d cut %v\n want lines %q start %d end %d cut %v", i, c.Kind, data, lines, start, end, cut,
				c.Want.Lines, c.Want.Start, c.Want.End, c.Want.Cut)
		}
	}
}
