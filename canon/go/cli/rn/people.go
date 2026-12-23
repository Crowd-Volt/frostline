package rn

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"

	"frostline/render"
)

// forPeople says whether this call answers a person in a terminal. Every other caller gets one JSON object.
func (e *Env) forPeople() bool {
	return !e.JSON && e.getenv("FROSTLINE_JSON") != "1" && e.CLI.Getenv("FROSTLINE_JSON") != "1"
}

// peopleOutput takes the JSON answers of a call and shows a person what they can use: a refusal as the front prints its own,
// and nothing for an `rn up` that worked, whose summary is on stderr already. Any other answer passes as it is.
type peopleOutput struct {
	out, notes io.Writer
	line       []byte
	up         bool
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
		refusal := render.ClientError{Message: message, Next: text(answer, "next")}
		if refusal.Next == "" {
			refusal.Next = "frostline help rn"
		}
		return refusal.Write(p.out, p.notes, false) //nolint:wrapcheck // the front's own printer
	case said && p.up:
		return nil
	}
	if _, err := p.out.Write(line); err != nil {
		return fmt.Errorf("rn: %w", err)
	}
	return nil
}
