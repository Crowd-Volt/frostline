package logs

import (
	"bytes"
	"fmt"
	"io"
	"regexp"

	"frostline/domain/redact"
)

// Reading one log of a run (frostline_runs.read_log): lines scrubbed, newest last. The pattern is applied to the scrubbed text, so
// a pattern can never be used to test for a secret's value. A line is scrubbed whole and cut after, and a private key block is one
// <redacted> line whose lines neither count for --tail nor answer --grep.
const (
	// TailDefault is the number of lines without --tail.
	TailDefault = 200
	// TailBytes is how far back a read without --grep goes.
	TailBytes = 8 << 20
	// GrepBytes is how much of a file --grep reads, from the end or the start.
	GrepBytes = 512 << 20
	// LineMax is the longest line shown; a line is scrubbed up to ScrubMax first.
	LineMax = 2000
	// ScrubMax is how much of a line is scrubbed whole before it is cut to LineMax, so a secret across the cut never shows its start.
	ScrubMax = 65536
	// GrepSeconds is how long a --grep read may run: every line is scrubbed before the pattern sees it.
	GrepSeconds = 25.0
)

// RunRead says what to read of a log.
type RunRead struct {
	// Grep is the pattern, nil for none.
	Grep *regexp.Regexp
	// Scrub is the secret scrubber a line passes through (nil: none).
	Scrub func([]byte) []byte
	// Drop leaves out a scrubbed line (the runtime's own), counted; nil keeps every line. With it iOS's messages about its
	// accessibility server are left out as well.
	Drop func(string) bool
	// Over says the read has run as long as it may; it is asked before every line.
	Over func() bool
	// Tail is the number of lines (0: TailDefault); with Head the first Head matches instead.
	Tail int64
	Head int64
}

// RunLines is what a read of one log found.
type RunLines struct {
	Lines []string
	// Size is the log's size when it was opened.
	Size int64
	// Matches is how many lines the pattern matched in the part that was read (only with a pattern).
	Matches int64
	// Hidden is how many runtime lines were left out, Lookups how many of iOS's messages about its accessibility server are among
	// them.
	Hidden  int64
	Lookups int64
	// Cut says the file was not read whole.
	Cut bool
}

type runReader struct {
	rx      *regexp.Regexp
	scrub   func([]byte) []byte
	drop    func(string) bool
	hidden  int64
	lookups int64
}

// clean is a line as it is shown: its first ScrubMax bytes scrubbed, and cut to LineMax after.
func (r *runReader) clean(raw []byte, more bool) string {
	return redact.DecodeReplace(redact.Cut(raw, more, ScrubMax, LineMax, r.scrub))
}

// show is a line that is no key's, as the read returns it, or false when it is not one of the lines asked for.
func (r *runReader) show(l rawLine) (string, bool) {
	text := r.clean(l.text, l.more)
	if r.drop != nil && r.drop(text) { // counted, and left out before --tail counts its lines
		r.hidden++
		return "", false
	}
	return text, r.rx == nil || r.rx.MatchString(text)
}

// ReadRun reads one log of a run as frostline_runs.read_log does. A private key block is one <redacted> line.
func ReadRun(f File, o *RunRead) (RunLines, error) {
	r := &runReader{rx: o.Grep, scrub: o.Scrub, drop: o.Drop}
	want := o.Head
	if want == 0 {
		want = o.Tail
	}
	if want == 0 {
		want = TailDefault
	}
	var count *int64
	var total int64
	if o.Grep != nil {
		count = &total
	}
	out := RunLines{Size: f.Size()}
	if o.Head != 0 {
		lines, cut, err := headLines(f, int(want), r, GrepBytes, count, o.Over)
		if err != nil {
			return RunLines{}, err
		}
		out.Lines, out.Cut = lines, cut
	} else {
		capBytes := int64(TailBytes)
		if o.Grep != nil {
			capBytes = GrepBytes
		}
		got, err := readTail(f, &tailRead{want: int(want), over: o.Over, count: count, limit: out.Size, block: Block, capBytes: capBytes,
			maxLine: ScrubMax, skipEmpty: true, keys: true, markers: o.Grep == nil, onePast: true, show: r.show, lookups: o.Drop != nil})
		if err != nil {
			return RunLines{}, err
		}
		r.hidden, r.lookups = r.hidden+got.hidden, got.lookups
		out.Lines, out.Cut = got.lines, got.over || got.pos > 0 && (len(got.lines) < int(want) || count != nil)
	}
	out.Hidden, out.Lookups = r.hidden, r.lookups
	if count != nil {
		out.Matches = total
	}
	return out, nil
}

// headLines is frostline_runs._head: the first want lines the read returns, read from the start, and whether the file was not read to
// its end. A line is its first ScrubMax bytes. over is asked before every line.
func headLines(f File, want int, r *runReader, capBytes int64, count *int64, over func() bool) (got []string, notDone bool, err error) {
	size := f.Size()
	buf := make([]byte, Block)
	var frag []byte // the first bytes of the line that has no newline yet
	var fragMore bool
	var pos, read, kept int64
	done, late := false, false
	blocks := redact.KeyBlocks{Passes: RuntimeLine}
	var keyText []bool // which of got could be the text of a key whose END has not been seen
	// take adds a line the read accepts
	take := func(text string, maybeKey bool) {
		if count != nil {
			*count++
		}
		switch {
		case len(got) < want && kept <= ReplyMax:
			got, keyText, kept = append(got, text), append(keyText, maybeKey), kept+int64(len(text))
		case count == nil:
			done = true
		}
	}
	accept := func(l rawLine) bool {
		text := string(l.text)
		step := blocks.Step(text)
		if step.Dangling { // the lines just before this END are the key's
			for len(got) != 0 && keyText[len(got)-1] {
				got, keyText = got[:len(got)-1], keyText[:len(got)-1]
				if count != nil {
					*count--
				}
			}
		}
		for range step.Blocks {
			if r.rx == nil && !done { // the block's one line answers no pattern
				take(redact.Redacted, false)
			}
		}
		if step.Show && !done {
			if shown, ok := r.show(l); ok {
				take(shown, redact.KeyText(text))
			}
		}
		return !done
	}
	ax := lookups{line: accept}
	if r.drop != nil {
		accept = ax.push
	}
	line := func(raw []byte, more bool) {
		if late || over != nil && over() {
			late = true
			return
		}
		if len(raw) != 0 {
			accept(rawLine{text: raw, more: more})
		}
	}
	// add appends to the line that has no newline yet as far as a line is kept
	add := func(chunk []byte) {
		n := min(int64(len(chunk)), max(0, ScrubMax-int64(len(frag))))
		frag, fragMore = append(frag, chunk[:n]...), fragMore || n < int64(len(chunk))
	}
	for !done && !late && read < capBytes && (over == nil || !over()) {
		n := min(int64(Block), size-pos)
		have := 0
		if n > 0 {
			var readErr error
			have, readErr = f.ReadAt(buf[:n], pos)
			if readErr != nil && readErr != io.EOF { //nolint:errorlint // io.EOF is the sentinel ReaderAt returns
				return nil, false, fmt.Errorf("read log: %w", readErr)
			}
		}
		if have == 0 {
			line(frag, fragMore)
			frag = nil
			ax.release()
			done = true
			break
		}
		chunk := buf[:have]
		pos, read = pos+int64(have), read+int64(have)
		for !done && !late {
			i := bytes.IndexByte(chunk, '\n')
			if i < 0 {
				add(chunk)
				break
			}
			head, more := chunk[:i], false
			if len(frag) != 0 || fragMore {
				add(head)
				head, more = frag, fragMore
			} else if len(head) > ScrubMax {
				head, more = head[:ScrubMax], true
			}
			line(head, more)
			frag, fragMore = frag[:0], false
			chunk = chunk[i+1:]
		}
	}
	cut := !done || late
	if !done {
		ax.release() // the start of a message whose end was not read
	}
	r.hidden, r.lookups = r.hidden+ax.lines, ax.messages
	return got, cut, nil
}
