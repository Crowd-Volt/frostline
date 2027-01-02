package rn

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"

	"frostline/cli/refusal"
	"frostline/domain/nextstep"
)

// forPeople says whether this call answers a person in a terminal. Every other caller gets one JSON object.
func (e *Env) forPeople() bool {
	return !e.JSON && e.getenv("FROSTLINE_JSON") != "1" && e.CLI.Getenv("FROSTLINE_JSON") != "1"
}

// peopleOutput takes the JSON answers of a call and shows a person what they can use: a refusal as the front prints its own,
// nothing for an `rn up` that worked, whose summary is on stderr already, and one word for an `rn down` that left nothing behind. Any
// other answer passes as it is.
type peopleOutput struct {
	out, notes io.Writer
	verb       string
	line       []byte
}

func (p *peopleOutput) Write(data []byte) (int, error) {
	p.line = append(p.line, data...)
	for {
		end := bytes.IndexByte(p.line, '\n')
		if end < 0 {
			return len(data), nil
		}
		if err := p.show(p.line[:end+1]); err != nil {
			return 0, err
		}
		p.line = p.line[end+1:]
	}
}

// flush passes on a last line without its end.
func (p *peopleOutput) flush() {
	if len(p.line) > 0 {
		_ = p.show(p.line)
		p.line = nil
	}
}

func (p *peopleOutput) show(line []byte) error {
	var answer map[string]any
	message := ""
	if json.Unmarshal(line, &answer) == nil {
		message = text(answer, "message")
	}
	switch said, _ := answer["ok"].(bool); {
	case !said && message != "":
		said := nextIn(answer)
		if said.IsZero() {
			said = nextstep.Help("rn").Said("")
		}
		return (&refusal.Answer{Message: message, Said: said}).Write(p.out, p.notes, false) //nolint:wrapcheck // the front's own printer
	case said && p.verb == "up":
		return nil
	case said && p.verb == "renders":
		if lines, isCount := renderLines(line); isCount {
			line = []byte(lines)
		}
	case said && p.verb == "tree":
		if lines, isTree := treeLines(line); isTree {
			line = []byte(lines)
		}
	case said && p.verb == "down":
		if left, _ := answer["leftover"].([]any); len(left) == 0 && text(answer, "rn_session") == "ended" {
			line = []byte("Stopped.\n")
		}
	}
	if _, err := p.out.Write(line); err != nil {
		return fmt.Errorf("rn: %w", err)
	}
	return nil
}
