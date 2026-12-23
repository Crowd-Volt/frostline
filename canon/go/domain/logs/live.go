package logs

import (
	"encoding/json"
	"fmt"
	"regexp"
	"slices"

	"frostline/domain/redact"
)

// Live is what a read of the running device's log asks for (frostline_commands/logs.py).
type Live struct {
	// Cursor continues an earlier read from this offset.
	Cursor *int64
	// Since keeps the console rows written in the last Since seconds, relative to Now.
	Since *float64
	// Grep is the pattern, nil for none.
	Grep *regexp.Regexp
	// Scrub is the app's own lines' scrubber (the native and stdout logs); nil for the JS console.
	Scrub func([]byte) []byte
	// Over says the read has run as long as it may; it is asked before every line.
	Over func() bool
	// Secrets are the known secret values a console row is scrubbed of.
	Secrets [][]byte
	// Tail is the number of lines to read back from the end (0: the last window, or from the cursor).
	Tail int64
	// Now is the clock for Since.
	Now float64
	// Level keeps console rows of at least this rank; -1 keeps every row.
	Level int64
	// JS is the JS console: its lines are JSON rows. Otherwise the log is the app's own text.
	JS bool
	// Hide leaves out the runtime's own lines (the native log without --grep and --all).
	Hide bool
}

// LiveLines is what a read of the running device's log found.
type LiveLines struct {
	// Text holds the lines of an app log; Rows those of the JS console.
	Text []string
	Rows []*Line
	// Start is where the view starts, End the cursor to continue from.
	Start, End int64
	// Hidden is how many runtime lines were left out before --tail counted its lines, Lookups how many of iOS's messages about its
	// accessibility server are among them.
	Hidden    int64
	Lookups   int64
	Truncated bool
}

// consoleRow is a JSON line of the console log that holds an object, and not the http-origin note.
func consoleRow(line string) (*Row, bool) {
	var probe map[string]json.RawMessage
	if json.Unmarshal([]byte(line), &probe) != nil {
		return nil, false
	}
	var kind string
	if raw, ok := probe["kind"]; ok {
		_ = json.Unmarshal(raw, &kind)
		if kind == "http-origin" {
			return nil, false
		}
	}
	var row Row
	if json.Unmarshal([]byte(line), &row) != nil {
		return nil, false
	}
	return &row, true
}

// matches says whether the pattern is found in the line. It sees at most ScrubMax bytes, so one match is bounded work: a pattern costs
// its length times the line's.
func matches(rx *regexp.Regexp, line string) bool {
	return rx.MatchString(line[:min(len(line), ScrubMax)])
}

// ReadLive reads a live log of size bytes: the last lines (Tail), a window from a cursor, or the last window. No line of a private
// key block is returned or shown to the pattern: each block is one <redacted> line.
func ReadLive(f File, size int64, o *Live) (LiveLines, error) {
	late := false
	over := func() bool {
		if !late && o.Over != nil && o.Over() {
			late = true
		}
		return late
	}
	// L4-0141: --tail N reads back from the end until N lines (N matches with --grep) are found.
	if o.Cursor == nil && o.Tail != 0 && (!o.JS || o.Since == nil) {
		return o.fromEnd(f, size, over)
	}
	return o.window(f, size, over)
}

// shown is a console line as a row, when the line is one the read returns.
func (o *Live) shown(row *Row) (*Line, bool) {
	if o.Since != nil && rowTime(row) < o.Now-*o.Since {
		return nil, false
	}
	line := JSLine(row, o.Secrets)
	if o.Level >= 0 && line.Rank() < o.Level {
		return nil, false
	}
	return line, o.Grep == nil || line.Matches(o.Grep)
}

func (o *Live) fromEnd(f File, size int64, over func() bool) (LiveLines, error) {
	var out LiveLines
	end, err := lastNewline(f, size, Block)
	if err != nil {
		return LiveLines{}, fmt.Errorf("read log: %w", err)
	}
	var rows []*Line // newest first, as the read meets them
	read := tailRead{want: int(o.Tail), over: over, limit: end, block: Block, capBytes: TailMax, trailing: true,
		maxLine: LiveLineMax + redact.CutMargin, keys: !o.JS, markers: o.Grep == nil, lookups: o.Hide}
	read.show = func(l rawLine) (string, bool) {
		if o.JS {
			row, ok := consoleRow(redact.DecodeReplace(l.text))
			if !ok {
				return "", false
			}
			line := JSLine(row, o.Secrets)
			if o.Grep != nil && !line.Matches(o.Grep) {
				return "", false
			}
			rows = append(rows, line)
			return "", true
		}
		text := liveText(l.text, l.more, o.Scrub)
		if o.Hide && RuntimeLine(text) {
			out.Hidden++ // left out before --tail counts its lines
			return "", false
		}
		return text, o.Grep == nil || matches(o.Grep, text)
	}
	if end == 0 {
		out.Start, out.End = 0, 0
		if !o.JS {
			out.Text = []string{}
		}
		return out, nil
	}
	got, err := readTail(f, &read)
	if err != nil {
		return LiveLines{}, fmt.Errorf("read log: %w", err)
	}
	out.Hidden, out.Lookups = out.Hidden+got.hidden, got.lookups
	out.Start, out.End = got.start, end
	out.Truncated = got.over || (len(got.lines) < read.want || got.full) && got.start > 0
	if !o.JS {
		out.Text = got.lines
		return out, nil
	}
	slices.Reverse(rows)
	for _, line := range rows { // --level filters what --tail found
		if o.Level < 0 || line.Rank() >= o.Level {
			out.Rows = append(out.Rows, line)
		}
	}
	return out, nil
}

func (o *Live) window(f File, size int64, over func() bool) (LiveLines, error) {
	var out LiveLines
	lines, start, end, err := WindowRead(f, size, o.Cursor, Window)
	if err != nil {
		return LiveLines{}, fmt.Errorf("read log: %w", err)
	}
	out.Start, out.End, out.Truncated = start, end, start > 0 && o.Cursor == nil
	if o.JS {
		for _, line := range lines {
			if over() {
				out.Truncated = true
				break
			}
			if row, ok := consoleRow(line); ok {
				if shown, keep := o.shown(row); keep {
					out.Rows = append(out.Rows, shown)
				}
			}
		}
		if o.Tail > 0 && int64(len(out.Rows)) > o.Tail {
			out.Rows = out.Rows[int64(len(out.Rows))-o.Tail:]
		}
		return out, nil
	}
	inside, unfinished, err := KeyBefore(f, start)
	if err != nil {
		return LiveLines{}, fmt.Errorf("read log: %w", err)
	}
	if o.Hide {
		lines, out.Lookups, out.Hidden = withoutLookups(lines)
	}
	out.Text = []string{}
	for _, line := range (redact.Collapse{Open: inside, Unfinished: unfinished, Passes: RuntimeLine}).Lines(lines) {
		if over() {
			out.Truncated = true
			break
		}
		text := line
		if text != redact.Redacted {
			text = liveText([]byte(line), false, o.Scrub)
		}
		if o.Grep == nil || matches(o.Grep, text) {
			out.Text = append(out.Text, text)
		}
	}
	if o.Tail > 0 && int64(len(out.Text)) > o.Tail {
		out.Text = out.Text[int64(len(out.Text))-o.Tail:]
	}
	return out, nil
}

// rowTime is a row's "t" as a number (a missing or non-numeric one is 0, as Python's `r.get("t") or 0`).
func rowTime(row *Row) float64 {
	var t float64
	if json.Unmarshal(row.T, &t) != nil {
		return 0
	}
	return t
}
