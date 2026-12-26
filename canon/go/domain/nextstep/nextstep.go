// Package nextstep is the one form of a next step: a command that an answer tells its reader to run, other commands that are a way on too, and
// words for a person. A command is a list of words. Only this package writes it for a shell, and only this package puts the phone's name in it.
package nextstep

import (
	"fmt"
	"slices"
	"strings"
)

// Step is a next step. The zero Step is none. Its methods return a new Step, so a table can hold one and a caller can add to it.
type Step struct {
	hint     string
	commands [][]string // the first is the next step, the rest are the other ways on
}

// Said is a step as an answer carries it: next is one command that runs as it stands, or absent.
type Said struct {
	Next string   `json:"next,omitempty"`
	Hint string   `json:"hint,omitempty"`
	Or   []string `json:"or,omitempty"`
}

// Frostline is a call of Frostline: one argument for each word, without `frostline` itself. The phone is not among the words: the answer puts in
// the one its call named. A step about another phone names it here, as Frostline("--device", other, "status").
func Frostline(words ...string) Step { return Program("frostline", words...) }

// Program is a call of another program.
func Program(name string, words ...string) Step {
	return Step{commands: [][]string{append([]string{name}, words...)}}
}

// Help shows the options of a verb ("device pause" is one verb).
func Help(verb string) Step { return Frostline(append(strings.Fields(verb), "--help")...) }

// Words is a next step that no command does.
func Words(hint string) Step { return Step{hint: hint} }

// StartAgain is for what only a new start changes. It never names the command that ends the phone: no answer knows who started it, and somebody
// may be at work on it. how are the words after `start the app again` ("" for none).
func StartAgain(how string) Step {
	if how != "" {
		how = " " + how
	}
	return Frostline("status").Hint("only a new start changes this: take the device down if you started it, then start the app again" + how)
}

// Update is `frostline update`. It changes the machine for everybody on it, so its words always say who decides it. why comes before them ("" for
// none).
func Update(why string) Step {
	step := Frostline("update")
	if why != "" {
		step = step.Hint(why)
	}
	return step.Hint("a person decides this")
}

// Hint adds words for a person: what the command shows, or what to do after it. They hold no command, as nothing would put the phone in it.
func (s Step) Hint(words string) Step {
	if s.hint != "" {
		words = s.hint + "; " + words
	}
	s.hint = words
	return s
}

// Or adds other ways on, each a command of its own.
func (s Step) Or(others ...Step) Step {
	s.commands = slices.Clone(s.commands)
	for _, other := range others {
		s.commands = append(s.commands, other.commands...)
		if other.hint != "" {
			s = s.Hint(other.hint)
		}
	}
	return s
}

// IsZero says that there is no step.
func (s Step) IsZero() bool { return s.hint == "" && len(s.commands) == 0 }

// Said is the step in the answer to a call that named device ("" when it named none).
func (s Step) Said(device string) Said {
	said := Said{Hint: s.hint}
	for i, command := range s.commands {
		line := ShellWords(onPhone(command, device))
		if i == 0 {
			said.Next = line
		} else if line != said.Next && !slices.Contains(said.Or, line) {
			said.Or = append(said.Or, line)
		}
	}
	return said
}

// MarshalJSON refuses: a Step written as it is would have forgotten the phone. Said writes one.
func (s Step) MarshalJSON() ([]byte, error) {
	return nil, fmt.Errorf("the next step %q has no phone yet: Said writes it", s.Said("").Next)
}

// IsZero says that the answer names no way on.
func (s Said) IsZero() bool { return s.Next == "" && s.Hint == "" && len(s.Or) == 0 }

// Lines are the step in a terminal, each part on a line of its own.
func (s Said) Lines() []string {
	var lines []string
	if s.Next != "" {
		lines = append(lines, "  Next:  "+s.Next)
	}
	for _, other := range s.Or {
		lines = append(lines, "  Or:    "+other)
	}
	if s.Hint != "" {
		lines = append(lines, "  Hint:  "+s.Hint)
	}
	return lines
}
