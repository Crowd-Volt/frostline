package rn

import (
	"bytes"
	"encoding/json"
	"strings"
	"sync"
	"unicode"

	"frostline/domain/nextstep"
)

const (
	saidHead = 1024 // the first bytes the agent put on the frame channel
	saidTail = 4096 // the last bytes it put on its standard error
	saidMax  = 300  // longest reason put in an answer
)

// agentSaid keeps what the box's `forward agent` printed outside its frames. A refusal of the privileged helper is one JSON
// line on its standard error (`{"ok": false, "error": KIND, "message": WHY, "next": HINT}`); a failure after the lease can
// be a line on the frame channel itself. Either way the first frame never comes, so this is the only place the box's reason
// reaches the caller.
type agentSaid struct {
	head []byte
	tail []byte
	mu   sync.Mutex
}

type saidSink struct {
	keep func(*agentSaid, []byte)
	said *agentSaid
}

func (s saidSink) Write(p []byte) (int, error) {
	s.said.mu.Lock()
	defer s.said.mu.Unlock()
	s.keep(s.said, p)
	return len(p), nil
}

func (a *agentSaid) stdout() saidSink {
	return saidSink{said: a, keep: func(a *agentSaid, p []byte) {
		if room := saidHead - len(a.head); room > 0 {
			a.head = append(a.head, p[:min(room, len(p))]...)
		}
	}}
}

func (a *agentSaid) stderr() saidSink {
	return saidSink{said: a, keep: func(a *agentSaid, p []byte) {
		a.tail = append(a.tail, p...)
		if extra := len(a.tail) - saidTail; extra > 0 {
			a.tail = a.tail[extra:]
		}
	}}
}

// reason is the agent's last words and its own hint for the next step ("" when it said nothing readable).
func (a *agentSaid) reason() (why string, next nextstep.Said) {
	a.mu.Lock()
	defer a.mu.Unlock()
	lines := bytes.Split(bytes.TrimSpace(a.tail), []byte("\n"))
	for i := len(lines) - 1; i >= 0; i-- {
		if why, next = sayingOf(lines[i]); why != "" {
			return why, next
		}
	}
	first, _, _ := bytes.Cut(a.head, []byte("\n"))
	return sayingOf(first)
}

// sayingOf reads one printed line: the JSON answer's message and next, else the line itself when it is plain text.
func sayingOf(line []byte) (why string, next nextstep.Said) {
	line = bytes.TrimSpace(line)
	if len(line) == 0 {
		return "", next
	}
	var answer struct {
		Error   string `json:"error"`
		Message string `json:"message"`
		Next    string `json:"next"`
		Hint    string `json:"hint"`
	}
	if line[0] == '{' {
		if json.Unmarshal(line, &answer) != nil || answer.Message == "" {
			return "", next
		}
		why = answer.Message
		if answer.Error != "" {
			why = answer.Error + ": " + why
		}
		if len(answer.Next) <= saidMax { // half a command is worse than none
			next.Next = clean(answer.Next)
		}
		next.Hint = clean(answer.Hint)
		return clean(why), next
	}
	if strings.IndexFunc(string(line), func(r rune) bool { return !unicode.IsPrint(r) && r != '\t' }) >= 0 {
		return "", next // frame bytes, not words
	}
	return clean(string(line)), next
}

// clean keeps printable text only and bounds it: the agent's words go into an answer and a terminal.
func clean(text string) string {
	text = strings.Map(func(r rune) rune {
		if unicode.IsPrint(r) {
			return r
		}
		return -1
	}, text)
	if len(text) > saidMax {
		text = text[:saidMax]
	}
	return strings.TrimSpace(text)
}
