package nextstep

import (
	"path"
	"slices"
	"strconv"
	"strings"
	"unicode"
)

// Read gives the words of a command that ShellWords wrote. It is false for any other line: a sentence with a bracket or a semicolon, two commands,
// a quote that is never closed.
func Read(line string) (words []string, ok bool) {
	var word strings.Builder
	open := false // a word has begun
	for rest := line; rest != ""; {
		switch {
		case rest[0] == ' ':
			if open {
				words, open = append(words, word.String()), false
				word.Reset()
			}
			rest = rest[1:]
			continue
		case rest[0] == '\'' || rest[0] == '"':
			end := strings.IndexByte(rest[1:], rest[0])
			if end < 0 {
				return nil, false
			}
			word.WriteString(rest[1 : end+1])
			rest = rest[end+2:]
		case strings.HasPrefix(rest, "$'"):
			end := ansiEnd(rest[2:])
			if end < 0 {
				return nil, false
			}
			word.WriteString(ansiText(rest[2 : end+2]))
			rest = rest[end+3:]
		default:
			word.WriteByte(rest[0])
			rest = rest[1:]
		}
		open = true
	}
	if open {
		words = append(words, word.String())
	}
	if len(words) == 0 || ShellWords(words) != line {
		return nil, false
	}
	return words, true
}

// ansiEnd is where the text of a $'...' word ends, -1 where it does not.
func ansiEnd(s string) int {
	for i := 0; i < len(s); i++ {
		switch s[i] {
		case '\\':
			i++
		case '\'':
			return i
		}
	}
	return -1
}

// ansiText reads the escapes that ansiWord writes.
func ansiText(s string) string {
	var out strings.Builder
	for i := 0; i < len(s); i++ {
		if s[i] != '\\' || i+1 == len(s) {
			out.WriteByte(s[i])
			continue
		}
		i++
		switch s[i] {
		case 'n':
			out.WriteByte('\n')
		case 't':
			out.WriteByte('\t')
		default:
			if i+3 <= len(s) {
				if b, err := strconv.ParseUint(s[i:i+3], 8, 8); err == nil {
					out.WriteByte(byte(b))
					i += 2
				}
			}
		}
	}
	return out.String()
}

// Renamed is the same command with another text for from in its words. A path is put into the words, never into the written line: there it would
// stand in quotes made for the other one, or in none. A line that is no command has its text replaced as it is.
func Renamed(line, from, to string) string {
	words, ok := Read(line)
	if !ok {
		return strings.ReplaceAll(line, from, to)
	}
	for i := range words {
		words[i] = strings.ReplaceAll(words[i], from, to)
	}
	return ShellWords(words)
}

// programs are what our steps call. A line that begins with another word is words for a person.
var programs = []string{"frostline", "flb", "sudo", "chmod", "ssh", "ls", "ps", "df", "journalctl", "systemctl", "npm", "npx", "yarn", "pnpm", "bun", "bunx"} //nolint:gochecknoglobals // a fixed table

// IsCommand says that a text which no Step of this process wrote can be one command that runs: a shell reads it as the words of one call, of a
// program that our steps name. The parser is not asked, and no verb's words end with a comma where a label does not stand.
func IsCommand(line string) bool {
	words, ok := Read(line)
	if !ok || !slices.Contains(programs, path.Base(words[0])) {
		return false
	}
	verb, _ := verbOf(words[1:])
	label := len(verb) != 0 && slices.Contains([]string{"tap", "wait", "expect", "type", "long-press"}, verb[0])
	return label || !slices.ContainsFunc(words, func(word string) bool { return strings.HasSuffix(word, ",") || word == "..." })
}

// Checked is a step that another hand wrote as text, with nothing but commands where commands stand: what is none goes to the words for a person,
// and so does the remark of `COMMAND   (words)`, the form of a line that has both.
func (s Said) Checked() Said {
	checked := Said{}
	hints := []string{s.Hint}
	for _, line := range append([]string{s.Next}, s.Or...) {
		command, remark, _ := strings.Cut(line, "   (")
		if !IsCommand(command) {
			hints = append(hints, line)
			continue
		}
		hints = append(hints, strings.TrimSuffix(remark, ")"))
		if checked.Next == "" {
			checked.Next = command
		} else {
			checked.Or = append(checked.Or, command)
		}
	}
	checked.Hint = strings.Join(slices.DeleteFunc(hints, func(hint string) bool { return hint == "" }), "; ")
	return checked
}

// Step is a step that another hand wrote as text (another process, an older record), as a Step again. What is no command is words for a person.
func (s Said) Step() Step {
	checked := s.Checked()
	step := Words(checked.Hint)
	for _, line := range append([]string{checked.Next}, checked.Or...) {
		if words, ok := Read(line); ok {
			step.commands = append(step.commands, words)
		}
	}
	return step
}

// On is a written step for the phone of the call that it answers. A command that names a phone, and one about none, stay as they are.
func (s Said) On(device string) Said {
	s.Next = On(s.Next, device)
	s.Or = slices.Clone(s.Or)
	for i := range s.Or {
		s.Or[i] = On(s.Or[i], device)
	}
	return s
}

// On is one written command for the phone of a call.
func On(line, device string) string {
	words, ok := Read(line)
	if !ok {
		return line
	}
	return ShellWords(onPhone(words, device))
}

// aboutHere are the commands about this machine's own logins, and the one that takes no context.
var aboutHere = []string{"context", "connect", "login", "view"} //nolint:gochecknoglobals // a fixed table

// Through is the step in the answer to a call that went to a box by the context of that name ("" when the call named none). Without the name a
// command would go to the context that is current, or to this machine, where a phone of the same name may be somebody else's.
func (s Said) Through(context string) Said {
	s.Next = Through(s.Next, context)
	s.Or = slices.Clone(s.Or)
	for i := range s.Or {
		s.Or[i] = Through(s.Or[i], context)
	}
	return s
}

// Through puts the context behind `frostline` in one written command that names none. A call of another program stays as it is.
func Through(line, context string) string {
	rest, ours := strings.CutPrefix(line, "frostline ")
	if context == "" || !ours || strings.ContainsFunc(context, unicode.IsControl) {
		return line
	}
	words, ok := Read(rest)
	if !ok || !IsCommand(line) {
		return line
	}
	verb, _ := verbOf(words)
	if len(verb) != 0 && slices.Contains(aboutHere, verb[0]) || slices.Contains(words[:len(words)-len(verb)], "--context") {
		return line
	}
	return "frostline --context " + ShellQuote(context) + " " + rest
}
