package logs

import (
	"slices"

	"frostline/domain/redact"
)

// tailRead says which lines to take from the end of a log.
type tailRead struct {
	// show is a line as the read returns it, or false to leave it out.
	show func(rawLine) (string, bool)
	// over says the read has run as long as it may; it is asked before every line.
	over func() bool
	// count, when set, counts every line the read accepts, and the read goes on to the start of the file after want are taken.
	count *int64
	// want is how many lines to take.
	want int
	// limit is the offset the read goes back from, and trailing says the byte before it is the last line's newline.
	limit    int64
	block    int64
	capBytes int64
	maxLine  int64
	trailing bool
	// skipEmpty leaves empty lines out before anything sees them.
	skipEmpty bool
	// onePast says the read goes on to the next line it would accept, so what it left out on the way is counted, as read_log does;
	// otherwise it stops at the want-th line, as read_log_tail does.
	onePast bool
	// keys hides private key blocks, each one <redacted> line; markers says that line is one of the read's (it answers no pattern).
	keys    bool
	markers bool
	// lookups leaves out iOS's messages about its accessibility server, and counts them.
	lookups bool
}

// tailLines is what a read from the end found.
type tailLines struct {
	lines []string
	// start is the offset of the earliest line the read needed.
	start int64
	// pos is the offset the file was read down to.
	pos int64
	// lookups is how many of iOS's messages about its accessibility server were left out, hidden how many lines they had.
	lookups, hidden int64
	// full says the reply's byte bound stopped the read, over that its time did.
	full, over bool
}

type taken struct {
	text string
	// body says the line looks like a key's by itself.
	body bool
}

// readTail walks a log from limit back until it has want lines, the newest last.
func readTail(f File, o *tailRead) (tailLines, error) {
	out := tailLines{start: o.limit}
	got := []taken{}
	var kept int64
	over := func() bool {
		if !out.over && o.over != nil && o.over() {
			out.over = true
		}
		return out.over
	}
	withheld := 0 // none of got[:withheld] looks like a key's: each line is asked once, however many BEGIN lines a log has
	// withhold takes back the lines from got[from:] that look like a key's by themselves
	withhold := func(from int) {
		from = max(from, withheld)
		kept := slices.DeleteFunc(got[from:], func(t taken) bool { return t.body })
		if o.count != nil {
			*o.count -= int64(len(got) - from - len(kept))
		}
		got = got[:from+len(kept)]
		withheld = len(got)
	}
	// take adds a line the read accepts; false when the read has all it came for.
	take := func(t taken, at int64) bool {
		if o.count != nil {
			*o.count++
		}
		if len(got) >= o.want || kept > ReplyMax {
			return o.count != nil
		}
		got = append(got, t)
		if kept += int64(len(t.text)); len(got) >= o.want || kept > ReplyMax {
			out.full, out.start = kept > ReplyMax, at
			return o.onePast || o.count != nil
		}
		return true
	}
	stopped := false
	unseen := 0 // got[unseen:] were taken before the walk met any BEGIN or END line older than them
	keys := backKeys{
		line: func(l rawLine) bool {
			if over() {
				return false
			}
			text, ok := o.show(l)
			if !ok {
				return true
			}
			return take(taken{text, o.keys && redact.LooksLikeKey(string(l.text))}, l.at)
		},
		block: func(at int64, unfinished bool) bool {
			if unfinished { // another writer's line may stand between this BEGIN and lines of its key already taken
				withhold(0)
			}
			more := !o.markers || take(taken{text: redact.Redacted}, at)
			unseen = len(got)
			return more
		},
	}
	next := keys.push
	if !o.keys {
		next = keys.line
	}
	ax := lookups{line: next, back: true}
	if o.lookups {
		next = ax.push
	}
	examined := o.limit
	pos, walkStopped, err := backwards(f, o.limit, backOpts{block: o.block, capBytes: o.capBytes, maxLine: o.maxLine, trailing: o.trailing,
		over: over}, func(prefix []byte, off, length int64) bool {
		examined = off
		if o.skipEmpty && len(prefix) == 0 {
			return true
		}
		l := rawLine{text: prefix, at: off, more: length > int64(len(prefix))}
		stopped = !next(l)
		return !stopped
	})
	if err != nil {
		return tailLines{}, err
	}
	if !stopped {
		stopped = !ax.release()
	}
	out.lookups, out.hidden = ax.messages, ax.lines
	if !stopped && o.keys {
		keys.end(pos == 0 && !walkStopped)
	}
	if len(got) < o.want && !out.full {
		out.start = examined
	}
	// the walk stopped short of the file's start: the BEGIN of a key still being written may stand before where it stopped
	if o.keys && examined > 0 && slices.ContainsFunc(got[unseen:], func(t taken) bool { return t.body }) {
		_, unfinished, err := KeyBefore(f, examined)
		if err != nil {
			return tailLines{}, err
		}
		if unfinished {
			withhold(unseen)
		}
	}
	out.pos = pos
	out.lines = make([]string, len(got))
	for i, t := range got {
		out.lines[len(got)-1-i] = t.text
	}
	return out, nil
}

// liveText is a line of an app's live log as it is shown: scrubbed, and cut to LiveLineMax after. scrub may be nil.
func liveText(raw []byte, more bool, scrub func([]byte) []byte) string {
	if scrub == nil {
		return redact.DecodeReplace(raw[:min(len(raw), LiveLineMax)])
	}
	return redact.DecodeReplace(redact.Cut([]byte(redact.DecodeReplace(raw)), more, LiveLineMax+redact.CutMargin, LiveLineMax, scrub))
}
