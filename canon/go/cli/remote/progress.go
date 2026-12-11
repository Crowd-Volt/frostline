package remote

import (
	"context"
	"fmt"
	"io"
	"strings"
	"sync"
	"time"

	"frostline/api/https"
	"frostline/api/wire"
	"frostline/cli/callerio"
	"frostline/domain/observe"
	"frostline/domain/status"
)

const (
	// uploadShown is the size from which an upload is worth a line.
	uploadShown = 1 << 20
	// uploadRedraw is the least time between two draws of the line.
	uploadRedraw = 200 * time.Millisecond
)

// terminal is where a call's upload is shown to a person. The zero value shows nothing.
type terminal struct {
	w    io.Writer
	cols int
}

// terminalOf is the call's terminal: its stderr when that is one and the answer is for a person, never when piped or --json.
func terminalOf(call *wire.Call, stderr io.Writer) terminal {
	if !call.TTY.Stderr || call.Output != wire.OutputHuman {
		return terminal{}
	}
	return terminal{w: stderr, cols: call.TTY.Cols}
}

// uploadLine is the one line shown while inputs go to the box, redrawn in place. A nil line does nothing.
type uploadLine struct {
	drawn       time.Time
	now         func() time.Time
	name        string
	term        terminal
	total, sent int64
	mu          sync.Mutex
	shown       bool
}

// upload draws the line for total bytes of name, or returns nil when there is no terminal or too little to send.
func (t terminal) upload(name string, total int64) *uploadLine {
	if t.w == nil || total < uploadShown {
		return nil
	}
	// The name is a file's: an invalid byte or an escape sequence in it must not reach the terminal.
	l := &uploadLine{term: t, name: observe.TerminalText(strings.ToValidUTF8(name, "?")), total: total, now: time.Now}
	l.add(0)
	return l
}

// count has the uploads made under ctx counted on the line.
func (l *uploadLine) count(ctx context.Context) context.Context {
	if l == nil {
		return ctx
	}
	return https.WithUploadProgress(ctx, l.add)
}

// add counts n more bytes on the box. The line goes away with the last one.
func (l *uploadLine) add(n int64) {
	l.mu.Lock()
	defer l.mu.Unlock()
	l.sent += n
	if l.sent >= l.total {
		l.eraseLocked()
		return
	}
	now := l.now()
	if now.Sub(l.drawn) < uploadRedraw {
		return
	}
	l.drawn, l.shown = now, true
	text := fmt.Sprintf("  Uploading %s  %s of %s (%d%%)", l.name, status.HumanBytes(float64(l.sent)), status.HumanBytes(float64(l.total)), l.sent*100/l.total)
	_, _ = fmt.Fprint(l.term.w, "\r\x1b[K"+fit(text, l.term.cols))
}

// fit cuts text to under cols columns, since a wrapped line cannot be redrawn in place. Zero cols is unknown: no cut.
func fit(text string, cols int) string {
	used := 0
	for i, r := range text {
		used++
		if r >= 0x1100 { // no rune below is wide; counting a narrow one above as two only cuts early
			used++
		}
		if cols > 0 && used >= cols {
			return text[:i]
		}
	}
	return text
}

// erase takes the line off the terminal.
func (l *uploadLine) erase() {
	if l == nil {
		return
	}
	l.mu.Lock()
	defer l.mu.Unlock()
	l.eraseLocked()
}

func (l *uploadLine) eraseLocked() {
	if l.shown {
		l.shown = false
		_, _ = fmt.Fprint(l.term.w, "\r\x1b[K")
	}
}

// fileInputs is what CallInputs will upload: the size of the file inputs, under the largest one's name.
func fileInputs(t *callerio.Transfer, inputs []https.Input) (string, int64) {
	var name string
	var total, largest int64
	for i, in := range inputs {
		if in.File == nil {
			continue
		}
		info, err := in.File.Stat()
		if err != nil {
			continue
		}
		total += info.Size()
		if info.Size() >= largest {
			largest, name = info.Size(), t.Name(i)
		}
	}
	return name, total
}
