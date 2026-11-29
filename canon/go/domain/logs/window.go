package logs

import (
	"bytes"
	"fmt"
	"io"
	"strings"
	"unicode/utf8"

	"frostline/domain/redact"
)

// Reading a log from its end. The view without --tail or --cursor is the last window of a file; --tail N reads back from the end
// until N lines are found; --cursor continues from where an earlier read stopped.
const (
	// Window is the view of a log without --tail or --cursor: its last 1 MiB, reported as truncated.
	Window = 1 << 20
	// CursorRead is the most a read from a cursor returns.
	CursorRead = 8 << 20
	// TailMax is how far back --tail reads, at most.
	TailMax = 256 << 20
	// Block is how much a backwards read takes at once.
	Block = 1 << 20
)

// File is a log opened for reading at offsets.
type File interface {
	io.ReaderAt
	Size() int64
}

func readRange(f File, from, n int64) ([]byte, error) {
	if n <= 0 {
		return []byte{}, nil
	}
	buf := make([]byte, n)
	got, err := f.ReadAt(buf, from)
	if err != nil && err != io.EOF { //nolint:errorlint // io.EOF is the sentinel ReaderAt returns
		return buf[:got], err
	}
	return buf[:got], nil
}

// WindowRead is the old view: from cursor (at most 8 MiB), or the last window bytes (Window). Both start at the start of a line: half a
// line says nothing of what its second half is (a value whose "password=" was cut off), so a cursor in the middle of one moves to the
// next. It returns the complete lines (a last one still being written is left for the next read), where the view starts and the cursor
// to continue from. A line ends at \n and nowhere else, as in every other read: whatever else Python's splitlines breaks at stays in
// its line, so the line is scrubbed whole.
func WindowRead(f File, size int64, cursor *int64, window int64) (lines []string, start, end int64, err error) {
	if cursor != nil {
		start = *cursor
	} else {
		start = max(0, size-window)
	}
	data, err := readRange(f, start, min(CursorRead, max(0, size-start)))
	if err != nil {
		return nil, 0, 0, err
	}
	end = start + int64(len(data))
	aligned := start == 0
	if cursor != nil && start > 0 {
		before, err := readRange(f, start-1, 1)
		if err != nil {
			return nil, 0, 0, err
		}
		aligned = len(before) != 1 || before[0] == '\n'
	}
	if !aligned {
		cut := int64(bytes.IndexByte(data, '\n') + 1)
		switch {
		case cut != 0:
			data, start = data[cut:], start+cut
		case cursor == nil: // the window holds no start of a line
			return []string{}, start, start, nil
		case int64(len(data)) == CursorRead && end < size: // a line longer than a read: the cursor must still move
			return []string{}, end, end, nil
		default: // the line the cursor is in is still being written
			return []string{}, start, start, nil
		}
	}
	complete := bytes.LastIndexByte(data, '\n') + 1
	end -= int64(len(data) - complete)
	lines = []string{}
	if complete != 0 {
		lines = strings.Split(redact.DecodeReplace(data[:complete-1]), "\n")
		for i, line := range lines {
			lines[i] = strings.TrimSuffix(line, "\r")
		}
	}
	return lines, start, end, nil
}

// lastNewline is the offset just after the last newline of f[:size], 0 when there is none within TailMax of the end.
func lastNewline(f File, size, block int64) (int64, error) {
	buf := make([]byte, block)
	for p := size; p > 0 && size-p < TailMax; {
		n := min(block, p)
		p -= n
		got, err := f.ReadAt(buf[:n], p)
		if err != nil && err != io.EOF { //nolint:errorlint // io.EOF is the sentinel ReaderAt returns
			return 0, fmt.Errorf("read log: %w", err)
		}
		if i := bytes.LastIndexByte(buf[:got], '\n'); i >= 0 {
			return p + int64(i) + 1, nil
		}
	}
	return 0, nil
}

// SplitLines is Python's str.splitlines(): it breaks at \n, \r, \r\n, \v, \f, \x1c-\x1e, \x85,   and  , and keeps no empty
// piece after a final break.
func SplitLines(s string) []string {
	out := []string{}
	from := 0
	for i := 0; i < len(s); {
		r, size := utf8.DecodeRuneInString(s[i:])
		switch r {
		case '\n', '\v', '\f', '\x1c', '\x1d', '\x1e', '\u0085', ' ', ' ':
			out = append(out, s[from:i])
			i += size
			from = i
		case '\r':
			out = append(out, s[from:i])
			i += size
			if i < len(s) && s[i] == '\n' {
				i++
			}
			from = i
		default:
			i += size
		}
	}
	if from < len(s) {
		out = append(out, s[from:])
	}
	return out
}
