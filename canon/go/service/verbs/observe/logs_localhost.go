package observeverbs

import (
	"context"
	"encoding/json"
	"fmt"
	"strconv"

	"frostline/api/wire"
	"frostline/domain/nextstep"
)

// refusedPortLine is one port of this machine that the app was refused, and what opens it: a command, words, or both.
type refusedPortLine struct {
	Protocol string `json:"protocol"`
	Message  string `json:"message"`
	Next     string `json:"next,omitempty"`
	Hint     string `json:"hint,omitempty"`
	Port     int    `json:"port"`
}

// withRefused adds to a live read what no app can say itself: its "connection refused" at localhost is the wall that its launch asked for
// (up --own-localhost), and a server of the machine waits behind it. One line a port, whatever log was asked for: the person looks here first.
func (l *logsCall) withRefused(ctx context.Context, rec *record, out *object) *object {
	if l.Refused == nil || rec.Unit == "" {
		return out
	}
	refused := l.Refused(ctx, rec.Unit+".service")
	if len(refused) == 0 {
		return out
	}
	whose, at := "this machine's", "this machine's own address"
	far := l.c != nil && l.c.Origin == wire.OriginServe // a person at their own machine: a forward from there brings a port of theirs
	if far {
		whose, at = "the box's", "the box's own address"
	}
	lines := make([]refusedPortLine, 0, len(refused))
	for _, r := range refused {
		step := nextstep.Frostline("net", "forward", strconv.Itoa(r.Port), "--localhost")
		if far {
			step = nextstep.Words(fmt.Sprintf("a forward opens it that is started on the box itself: net forward %d --localhost", r.Port))
		}
		line := refusedPortLine{Port: r.Port, Protocol: r.Protocol,
			Message: fmt.Sprintf("the app asked for localhost:%d and was refused: this launch has a localhost of its own, and the server on that port is %s", r.Port, whose)}
		if r.Asked == "address" {
			line.Message = fmt.Sprintf("the app asked for port %d at %s and was refused: this launch has a localhost of its own and reaches the machine's servers through a forward only", r.Port, at)
			if !far {
				step = step.Hint(fmt.Sprintf("then the app asks for localhost:%d", r.Port))
			}
		}
		if r.Protocol != "tcp" { // a forward carries TCP
			line.Message += " (" + r.Protocol + ", which no forward carries)"
			step = nextstep.StartAgain("with --machine-localhost, which opens every server of this machine to it")
		}
		said := step.Said(l.cmdDevice())
		line.Next, line.Hint = said.Next, said.Hint
		lines = append(lines, line)
	}
	return out.set("localhost_refused", lines)
}

// refusedHuman is those lines for a person, each with the command that opens the port.
func refusedHuman(reply *object) string {
	var lines []refusedPortLine
	if json.Unmarshal(reply.values["localhost_refused"], &lines) != nil {
		return ""
	}
	text := ""
	for _, line := range lines {
		text += "\n  " + shownLine(line.Message)
		for _, way := range []string{line.Next, line.Hint} {
			if way != "" {
				text += "\n    " + shownLine(way)
			}
		}
	}
	return text
}
