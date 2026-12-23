package service

import (
	"bytes"
	"encoding/json"
	"io"
)

// A CLI --json answer names the contract its keys follow: every JSON object a Go verb writes as a line of its stdout starts with
// "schema": "frostline.<verb>/<version>" (STEAL-upstream-1208 #9: MCP results carry one since #2437; the idea is x86sim's
// 462c0f7f, reimplemented). A version moves when a key a script may read changes meaning or goes away; a new key does not move
// it. The Python verbs' answers carry the same key (frostline_core.emit). The stamp is a writer under the call's stdout, so
// every reply shape (each family's encoder, the pipeline's own failure answer, a stream's lines) gets it in one place.

// ReplySchema is the schema a verb's CLI --json answer carries.
func ReplySchema(verb string) string { return "frostline." + verb + "/1" }

// stampLineMax is the longest object line the stamp holds back whole; a longer one goes out as it is.
const stampLineMax = 64 << 20

// stamped puts the schema first in each line of its stream that is one whole JSON object which has none. A line that does not
// start with "{" passes through as it arrives (raw bytes are never held or changed); an object line is held until its newline.
type stamped struct {
	w       io.Writer
	opening []byte // `{"schema":"frostline.<verb>/1"`
	line    []byte // the object line held back
	last    []byte // the object line that went out last
	through bool   // in a line that passes through
}

func newStamped(w io.Writer, verb string) *stamped {
	opening, _ := json.Marshal(ReplySchema(verb))
	return &stamped{w: w, opening: append([]byte(`{"schema":`), opening...)}
}

func (s *stamped) Write(p []byte) (int, error) {
	n := len(p)
	for len(p) > 0 {
		end := bytes.IndexByte(p, '\n')
		switch {
		case s.through || len(s.line) == 0 && p[0] != '{':
			s.through = end < 0
			if end < 0 {
				end = len(p) - 1
			}
			if _, err := s.w.Write(p[:end+1]); err != nil {
				return n, err //nolint:wrapcheck // the caller's own stream
			}
		case end < 0:
			s.line = append(s.line, p...)
			if len(s.line) > stampLineMax {
				out := s.line
				s.line, s.through = nil, true
				if _, err := s.w.Write(out); err != nil {
					return n, err //nolint:wrapcheck // the caller's own stream
				}
			}
			return n, nil
		default:
			s.line = append(s.line, p[:end+1]...)
			if err := s.Flush(); err != nil {
				return n, err
			}
		}
		p = p[end+1:]
	}
	return n, nil
}

// Flush writes the line held back, stamped when it is a whole object: the end of the call's answer.
func (s *stamped) Flush() error {
	if len(s.line) == 0 {
		return nil
	}
	line := s.line
	s.line, s.last = nil, line
	_, err := s.w.Write(s.stamp(line))
	return err //nolint:wrapcheck // the caller's own stream
}

// good reports whether the answer so far ends with a whole object that says "ok": true.
func (s *stamped) good() bool {
	last := s.last
	if len(s.line) > 0 {
		last = s.line
	}
	var said struct {
		OK bool `json:"ok"`
	}
	return len(last) > 0 && json.Unmarshal(last, &said) == nil && said.OK
}

// stamp is line with the schema first, or line as it is when it is not one JSON object or already names a schema.
func (s *stamped) stamp(line []byte) []byte {
	body := bytes.TrimSuffix(line, []byte("\n"))
	if !json.Valid(body) || !bytes.HasPrefix(body, []byte("{")) || bytes.HasPrefix(body, []byte(`{"schema":`)) {
		return line
	}
	out := append([]byte{}, s.opening...)
	if rest := bytes.TrimLeft(body[1:], " \t\r"); !bytes.HasPrefix(rest, []byte("}")) {
		out = append(out, ',')
	}
	return append(append(out, body[1:]...), line[len(body):]...)
}
