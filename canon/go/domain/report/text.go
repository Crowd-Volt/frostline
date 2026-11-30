package report

import (
	"strconv"
	"strings"
	"unicode/utf8"

	"frostline/domain/redact"
)

// Tail is _read_limited: the last lines complete lines of text read from the last maxBytes of a file, joined by "\n" (the file's
// trailing newline is gone, as Python's splitlines and join leave it). size is the file's size; data is its last bytes, as many as
// were read.
func Tail(data []byte, lines, maxBytes int) string {
	if len(data) == 0 {
		return ""
	}
	cut := len(data) > maxBytes
	if cut {
		data = data[len(data)-maxBytes:]
	}
	all := splitLines(redact.DecodeReplace(data))
	if cut && len(all) > 1 {
		all = all[1:] // the first line starts mid-line: the back half of a token no longer looks like one
	}
	if len(all) > lines {
		all = all[len(all)-lines:]
	}
	return strings.Join(all, "\n")
}

// splitLines is Python's str.splitlines: it breaks at \n, \r\n, \r, \v, \f, the separators 0x1c to 0x1e, 0x85, U+2028 and U+2029,
// and gives no empty last line after a closing break.
func splitLines(text string) []string {
	var out []string
	start := 0
	for i := 0; i < len(text); {
		r, n := utf8.DecodeRuneInString(text[i:])
		switch r {
		case '\n', '\v', '\f', 0x1c, 0x1d, 0x1e, 0x85, 0x2028, 0x2029:
			out = append(out, text[start:i])
			i += n
			start = i
		case '\r':
			out = append(out, text[start:i])
			i += n
			if i < len(text) && text[i] == '\n' {
				i++
			}
			start = i
		default:
			i += n
		}
	}
	if start < len(text) {
		out = append(out, text[start:])
	}
	return out
}

// Lines is splitLines for callers outside the package.
func Lines(text string) []string { return splitLines(text) }

// hidden is what a run's record shows for the value of an --app-arg.
const hidden = "<hidden>"

// CallsForReport is calls_for_report: the call record as a bundle carries it. Each row's command line has the value of every
// --app-arg hidden, and `type TEXT` keeps only the length of TEXT; a row that is no JSON object stays as it was.
func CallsForReport(text string) string {
	var out []string
	for _, line := range splitLines(text) {
		row, ok := parseObject([]byte(line))
		if !ok {
			out = append(out, line)
			continue
		}
		if raw, has := row.get("argv"); has {
			if argv, isList := stringList(raw); isList {
				row.set("argv", marshalStrings(callArgv(argv)))
			}
		}
		if raw, has := row.get("result"); has {
			row.set("result", RedactSecureTree(raw)) // a tree a call answered keeps no secure field's text either
		}
		out = append(out, string(row.marshal()))
	}
	if len(out) == 0 {
		return ""
	}
	return strings.Join(out, "\n") + "\n"
}

func callArgv(argv []string) []string {
	out := make([]string, 0, len(argv))
	hide := false
	for _, word := range argv {
		if hide {
			out = append(out, hidden)
			hide = false
			continue
		}
		opt, _, joined := strings.Cut(word, "=")
		if opt == "--app-arg" {
			if joined {
				out = append(out, opt+"="+hidden)
			} else {
				hide = true
				out = append(out, opt)
			}
			continue
		}
		out = append(out, word)
	}
	if len(out) > 0 && out[0] == "type" {
		for i := 1; i < len(out); i++ {
			if !strings.HasPrefix(out[i], "-") && out[i-1] != "--via" {
				out[i] = "<" + strconv.Itoa(utf8.RuneCountInString(out[i])) + " chars>"
				break
			}
		}
	}
	return out
}
