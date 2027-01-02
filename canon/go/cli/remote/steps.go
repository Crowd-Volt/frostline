package remote

import (
	"bytes"
	"io"
	"slices"
	"sync"

	"frostline/domain/lazyre"
	"frostline/domain/nextstep"
)

// maxHeld is the most of one line that a StepWriter keeps back. A longer one goes out as it came: an answer with a picture in it, not a next step.
const maxHeld = 4 << 20

// StepWriter is a stream of a call that named its context, with that name in the commands of its answers. The answer may be the box's own, whose
// core knows no context, or one of this machine's verbs: a command that a person pastes must go where the call went. Everything else passes as it
// came and when it came; only the start of a line that may be an answer waits for the rest of it.
type StepWriter struct {
	w       io.Writer
	context string
	held    []byte
	mu      sync.Mutex
	past    bool // the rest of the line has nothing to look for
	raw     bool // the stream is no text (a picture on stdout): it goes out as it is
}

// NewStepWriter is w for the answers to a call by that context. EndSteps is for the end of the call.
func NewStepWriter(w io.Writer, context string) *StepWriter {
	return &StepWriter{w: w, context: context}
}

// colours are what a terminal's line may begin with.
var colours = lazyre.New(`\x1b\[[0-9;]*m`) //nolint:gochecknoglobals // compiled once

// lineWords begin a line that shows a step to a person.
var lineWords = [][]byte{[]byte("Next"), []byte("Or"), []byte("Command")} //nolint:gochecknoglobals // a fixed table

// Beneath is the stream itself, for a child process (selfcall.Stream): a frostline that this one starts knows its context.
func (s *StepWriter) Beneath() io.Writer { return s.w }

func (s *StepWriter) Write(p []byte) (int, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.raw || bytes.IndexByte(p, 0) >= 0 {
		s.raw = true
		if err := s.flush(); err != nil {
			return 0, err
		}
		return s.w.Write(p) //nolint:wrapcheck // the stream's own error
	}
	var out []byte
	for rest := p; len(rest) != 0; {
		end := bytes.IndexByte(rest, '\n') + 1
		part := rest
		if end > 0 {
			part = rest[:end]
		}
		rest = rest[len(part):]
		if s.past {
			out = append(out, part...)
			s.past = end == 0
			continue
		}
		s.held = append(s.held, part...)
		switch {
		case end > 0:
			out = append(out, s.named(s.held)...)
			s.held = s.held[:0]
		case !mayBeStep(s.held) || len(s.held) > maxHeld:
			out = append(out, s.held...)
			s.held, s.past = s.held[:0], true
		}
	}
	if len(out) != 0 {
		if _, err := s.w.Write(out); err != nil {
			return 0, err //nolint:wrapcheck // the stream's own error
		}
	}
	return len(p), nil
}

// Flush writes what waits for the end of its line.
func (s *StepWriter) Flush() error {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.flush()
}

// EndSteps flushes the streams that are StepWriters, at the end of a call. A caller that has gone reads nothing.
func EndSteps(streams ...io.Writer) {
	for _, w := range streams {
		if s, ok := w.(*StepWriter); ok {
			_ = s.Flush()
		}
	}
}

func (s *StepWriter) flush() error {
	if len(s.held) == 0 {
		return nil
	}
	out := s.held
	if !s.raw {
		out = s.named(out)
	}
	s.held = nil
	_, err := s.w.Write(out)
	return err //nolint:wrapcheck // the stream's own error
}

// mayBeStep says that a line which has begun like this can hold a step: an object, or a line that shows one to a person.
func mayBeStep(start []byte) bool {
	start = bytes.TrimLeft(colours.ReplaceAll(start, nil), " \t")
	if len(start) == 0 || start[0] == '{' || start[0] == '"' || start[0] == 0x1b {
		return true
	}
	return slices.ContainsFunc(lineWords, func(word []byte) bool { return bytes.HasPrefix(start, word) || bytes.HasPrefix(word, start) })
}

// named is a whole line with the context's name in its commands.
func (s *StepWriter) named(line []byte) []byte {
	if !bytes.Contains(line, []byte("frostline ")) {
		return line
	}
	return nextstep.InAnswer(line, func(command string) string { return nextstep.Through(command, s.context) })
}
