package logs

import (
	"bytes"
	"fmt"
	"io"
)

// Reading a log from its end walks its lines last to first, in blocks, and never holds more of a line than the caller can use: a
// line with no newline for hundreds of megabytes (a file the guest made sparse) is a prefix and a length, not a buffer that grows with
// every block. The first maxLine bytes of a line are what a caller sees; its offsets and length stay exact.
const (
	// LiveLineMax is the longest line a read of the running device's log shows whole; a longer one is cut to it.
	LiveLineMax = 1 << 20
	// ReplyMax is the most line bytes one read collects before it stops and says it was cut.
	ReplyMax = 64 << 20
)

type backOpts struct {
	over     func() bool
	block    int64
	capBytes int64
	maxLine  int64
	// trailing says the last byte before limit is the newline that ends the last line, and belongs to no line.
	trailing bool
}

// backwards walks the lines of f[:limit] from the last to the first, at most capBytes of it, reading o.block bytes at a time. fn gets
// the first o.maxLine bytes of each line (valid only during the call), where the line starts and how long it is, and says whether to
// go on. A line is given once its start is known: the walk stops short of the file's start, so of its first line, when it ends at
// the cap, on fn, or when o.over says the time is up, which it is asked before every block and every line. It returns the offset the
// blocks were read down to, and whether fn or the time stopped it.
func backwards(f File, limit int64, o backOpts, fn func(prefix []byte, start, length int64) bool) (pos int64, stopped bool, err error) {
	pos = limit
	buf := make([]byte, o.block)
	frag, spare := []byte{}, []byte{} // the first bytes of the line whose start has not been seen, and the buffer the next one is built in
	var fragLen int64
	isFirst, read := true, false
	for pos > 0 && limit-pos < o.capBytes {
		if o.over != nil && o.over() {
			return pos, true, nil
		}
		n := min(o.block, pos, o.capBytes-(limit-pos))
		pos -= n
		got, readErr := f.ReadAt(buf[:n], pos)
		if readErr != nil && readErr != io.EOF { //nolint:errorlint // io.EOF is the sentinel ReaderAt returns
			return pos, false, fmt.Errorf("read log: %w", readErr)
		}
		data := buf[:got]
		read = true
		i := int64(len(data))
		if isFirst && o.trailing && i > 0 {
			i--
		}
		isFirst = false
		for {
			j := int64(bytes.LastIndexByte(data[:i], '\n'))
			if j < 0 {
				break
			}
			whole := data[j+1 : i]
			length := int64(len(whole)) + fragLen
			prefix := whole
			if int64(len(prefix)) > o.maxLine {
				prefix = prefix[:o.maxLine]
			} else if fragLen != 0 && int64(len(prefix)) < o.maxLine {
				prefix = append(bytes.Clone(prefix), first(frag, o.maxLine-int64(len(prefix)))...)
			}
			frag, fragLen = frag[:0], 0
			if o.over != nil && o.over() || !fn(prefix, pos+j+1, length) {
				return pos, true, nil
			}
			i = j
		}
		rest := data[:i]
		fragLen += int64(len(rest))
		spare = append(spare[:0], first(rest, o.maxLine)...)
		if int64(len(spare)) < o.maxLine {
			spare = append(spare, first(frag, o.maxLine-int64(len(spare)))...)
		}
		frag, spare = spare, frag
	}
	if pos == 0 && read { // the first line of the file
		if o.over != nil && o.over() || !fn(frag, 0, fragLen) {
			return pos, true, nil
		}
	}
	return pos, false, nil
}

// first is the first n bytes of b, or all of it when it is shorter.
func first(b []byte, n int64) []byte {
	if n <= 0 || len(b) == 0 {
		return []byte{}
	}
	return b[:min(int64(len(b)), n)]
}
