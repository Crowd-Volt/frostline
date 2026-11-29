package logs

import (
	"bytes"

	"frostline/domain/redact"
)

// Reading a log from its end meets a key's lines newest first. After an END line the lines are the key's until its BEGIN. A key that
// is still being written has no END: a line that could be its text is held until the line before it is known, and is the key's when
// that is a BEGIN, however few lines the read asked for.
const (
	// heldLines and heldBytes bound what is held: no key has so many lines, so a longer run of such lines is a log's own.
	heldLines = 1024
	heldBytes = 4 << 20
	// openLines and openBytes bound how far back a read that starts in the middle of a log looks for a BEGIN line.
	openLines = 4096
	openBytes = 4 << 20
)

// rawLine is one line of a log as it was written.
type rawLine struct {
	// text is the line, or its first bytes; it is valid only during the call it is given to.
	text []byte
	// at is the offset the line starts at.
	at int64
	// more says the line goes on after text.
	more bool
}

type heldLine struct {
	rawLine
	// passes says the line is the runtime's own: shown even when the lines around it turn out to be a key's.
	passes bool
}

// backKeys hides the key blocks of lines given last to first.
type backKeys struct {
	// line takes a line that is no key's; false stops the read.
	line func(rawLine) bool
	// block takes the one line that stands for a key block; unfinished says the block has no END, so lines already taken may be its
	// own. false stops the read.
	block func(at int64, unfinished bool) bool
	held  []heldLine
	size  int
	// inKey says an END was seen and its BEGIN not yet.
	inKey bool
}

// edges is redact.PEMEdges of a line, which converts only a line that can be one.
func edges(line []byte) (opens, closes bool) {
	if !bytes.Contains(line, []byte("PRIVATE KEY")) {
		return false, false
	}
	return redact.PEMEdges(string(line))
}

// push takes the line before the ones taken so far; false stops the read.
func (k *backKeys) push(l rawLine) bool {
	opens, closes := edges(l.text)
	switch {
	case closes && !opens:
		if !k.release() {
			return false
		}
		k.inKey = true
		return k.block(l.at, false)
	case opens:
		finished := k.inKey
		k.inKey = closes // the line also ends an older block
		if finished {
			return true
		}
		return k.drop() && k.block(l.at, true)
	}
	text := string(l.text[:min(len(l.text), heldBytes)])
	if k.inKey {
		switch {
		case redact.KeyText(text):
			return true
		case RuntimeLine(text):
			return k.line(l)
		}
		k.inKey = false
	}
	switch {
	case redact.KeyText(text):
		return k.hold(l, false)
	case len(k.held) != 0 && RuntimeLine(text):
		return k.hold(l, true)
	}
	return k.release() && k.line(l)
}

func (k *backKeys) hold(l rawLine, passes bool) bool {
	l.text = bytes.Clone(l.text)
	k.held = append(k.held, heldLine{l, passes})
	k.size += len(l.text)
	for len(k.held) > heldLines || k.size > heldBytes {
		oldest := k.held[0]
		k.held = k.held[1:]
		k.size -= len(oldest.text)
		if !k.line(oldest.rawLine) {
			return false
		}
	}
	return true
}

// release shows the held lines: no BEGIN stands before them.
func (k *backKeys) release() bool {
	held := k.held
	k.held, k.size = nil, 0
	for _, l := range held {
		if !k.line(l.rawLine) {
			return false
		}
	}
	return true
}

// drop hides the held lines, which are a key's.
func (k *backKeys) drop() bool {
	held := k.held
	k.held, k.size = nil, 0
	for _, l := range held {
		if l.passes && !k.line(l.rawLine) {
			return false
		}
	}
	return true
}

// end says the walk is over: at the file's start no BEGIN stands before the held lines; short of it one may, and they are hidden.
func (k *backKeys) end(atStart bool) {
	if atStart {
		k.release()
		return
	}
	k.drop()
}

// KeyBefore looks back from the line that starts at offset at for the nearest BEGIN or END line, past anything. unfinished says it is
// a BEGIN with no END, so what looks like key text from at on may be that key's; inside says besides that only lines that could be a
// key's stand between, so the line at at stands in the block.
func KeyBefore(f File, at int64) (inside, unfinished bool, err error) {
	if at <= 0 {
		return false, false, nil
	}
	contiguous, seen := true, 0
	_, _, err = backwards(f, at, backOpts{block: 64 << 10, capBytes: openBytes, maxLine: ScrubMax, trailing: true},
		func(prefix []byte, _, _ int64) bool {
			if opens, closes := edges(prefix); opens || closes {
				inside, unfinished = opens && contiguous, opens
				return false
			}
			if contiguous {
				text := string(prefix)
				contiguous = redact.KeyText(text) || RuntimeLine(text)
			}
			seen++
			return seen < openLines
		})
	return inside, unfinished, err
}
