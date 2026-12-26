// Package metrolog reads what an app from Metro prints: the lines that the packager's terminal writes for console calls and for errors, as
// Expo and React Native's own command line form them. An error that the app or its router catches never reaches the device's own log, so
// here alone it is told, with the file and the line that Metro found for it.
package metrolog

import (
	"bytes"
	"fmt"
	"io"
	"math"
	"os"
	"path"
	"regexp"
	"strings"

	"golang.org/x/sys/unix"

	"frostline/domain/logs"
	"frostline/domain/redact"
)

const (
	window     = 256 << 10 // how much of the end of a log one read looks at
	logMax     = 4096      // characters of a console line
	errorMax   = 600       // characters of an error's or a warning's message
	errorLines = 80        // lines that belong to one error: its message, the code beside it, its stack
	ownFrames  = 5         // the project's own frames that a row keeps
	codeMax    = 160
	headMax    = 64 << 10 // how much of the start of a log is looked at for the app's own first file
)

// Row is one console call or error as Metro wrote it. At, Code and Stack are the project's own: its file and line, that line's source, and
// its frames, the innermost first. They are there for errors and warnings whose stack Metro could read.
type Row struct {
	Level   string   `json:"level"`
	Message string   `json:"message"`
	At      string   `json:"at,omitempty"`
	Code    string   `json:"code,omitempty"`
	side    string   // the part of the project that wrote it when it is no app of a phone: "Web", "Android", "λ" for its server
	Stack   []string `json:"stack,omitempty"`

	thrown bool // an error, and not a text that console.error printed
}

// Error is the last error since the app was loaded, in short: one that was thrown, or an error object that the app printed. A text that
// console.error printed is none, for React and React Native print their warnings so ("Each child in a list should have a unique key").
type Error struct {
	Message string `json:"message"`
	At      string `json:"at,omitempty"`
	Code    string `json:"code,omitempty"`
}

// Console is one read of a log.
type Console struct {
	Last *Error // nil: no error since the app was loaded
	Rows []Row
	End  int64 // where the log ended
	Cut  bool  // more stands before what was read

	loaded int // the rows before the app's newest load
}

var (
	// rowRx is the start of a row: " LOG  text", with the platform before it in newer Expo ("iOS  LOG  text") and the kind of bridge in
	// React Native 0.74 to 0.76 (" (NOBRIDGE) LOG  text"). "DOM" is a page inside of the app (Expo's DOM components).
	rowRx = regexp.MustCompile(`^ ?(?:(iOS|Android|Web|DOM|λ) {1,2})?(?:\((?:NO)?BRIDGE\) {1,2})?(LOG|INFO|DEBUG|TRACE|GROUP|WARN|ERROR)(?: {1,2}(.*))?$`)
	// statusRx is a line that the packager writes for itself.
	statusRx = regexp.MustCompile(`^ ?(?:(?:iOS|Android|Web|DOM|λ) .*\bBundl(?:ed|ing)\b|› |Logs for your project|Starting |Waiting on |Reloading apps|BUNDLE )`)
	// loadedRx is the packager's word that it sent a file with all that the file needs: the app's first one at each start and reload
	// (index.ts, node_modules/expo-router/entry.js, node_modules/expo/AppEntry.js, any name in package.json), and a page or a package that
	// the app loads later, which may be called index too.
	loadedRx = regexp.MustCompile(`^ ?iOS Bundled [0-9.]+m?s (.+) \([0-9]+ modules?\)$`)
	goesOn   = regexp.MustCompile(`^(?:  |[}\])])`) // the rest of an object that was printed over several lines
	ansiCode = regexp.MustCompile("\x1b\\[[0-9;]*[A-Za-z]")

	frameRx  = regexp.MustCompile(`^\s+(?:at )?(\S.*?) \((.+):([0-9]{1,9}):([0-9]{1,9})\)$`)
	placeRx  = regexp.MustCompile(`^\s+at (\S+):([0-9]{1,9}):([0-9]{1,9})$`)
	markedRx = regexp.MustCompile(`^\s*>\s*([0-9]+) \| ?(.*)$`)
	titleRx  = regexp.MustCompile(`^Code: (\S.*)$`)
	// restRx is where the message of an error ends and what stands under it begins.
	restRx = regexp.MustCompile(`^(?:Code: |Call Stack$|Component Stack|This error is located at|\s*>?\s*[0-9]+ \| )`)
	// brokenRx is a file that Metro could not read: "SyntaxError in app/sent.tsx: /work/fern/app/sent.tsx: Unexpected token (5:10)".
	brokenRx = regexp.MustCompile(`^\w*Error in (\S+): .*\(([0-9]{1,9}):[0-9]{1,9}\)$`)
	engineRx = regexp.MustCompile(`, js engine: \w+$`)
	saidRx   = regexp.MustCompile(`^(?:The above error occurred in |React will try to recreate )`) // React's words about an error that it told before
	wrapRx   = regexp.MustCompile(`^(?:Unhandled JS Exception: |Uncaught |\[runtime not ready\]: )+`)
	// thrownRx is how an error is written: "[TypeError: no name]" by Expo, "TypeError: no name" by Metro, "Could not load [Error: no]"
	// for an error that console.error printed behind words. A list is no error ("[1, 2]", "[\"a\"]"), nor is a text behind the name of
	// what wrote it ("[auth] going on without a login"), nor one that says of what it is an error ("Login Error: wrong password").
	thrownRx = regexp.MustCompile(`^(?:Unhandled JS Exception: |Uncaught |\[runtime not ready\]: |(?:Invariant )?\w*(?:Error|Exception|Violation)(?:: | in \S+: )|\[[^\]\s"'{\[0-9][^\]]*(?:: |\]?\s*$))` +
		`|\[(?:\w+ )?\w*(?:Error|Exception|Violation): `)
	namedRx = regexp.MustCompile(`^\[[^\]:]*\][:\s]\s*\S`) // a text behind the name of what wrote it
	// promiseRx is an error of a promise that nothing waited for: an error since React Native 0.81, a warning over two lines before it.
	promiseRx = regexp.MustCompile(`(?i)^(?:Error: )?(?:Uncaught|Possible unhandled promise rejection) \((?:in promise, )?id: [0-9]+\):\s*"?(.*?)"?$`)
)

// Read reads the rows of the log at name from a place on (at most the last 256 KiB), those whose message holds grep. A log that is shorter
// than the place is a new one and is read from its start.
func Read(name string, from int64, grep string) (*Console, error) {
	return readTo(name, from, math.MaxInt64, grep)
}

// readTo is Read of the log as it was when it ended at a place.
func readTo(name string, from, end int64, grep string) (*Console, error) {
	file, err := os.OpenFile(name, os.O_RDONLY|unix.O_NOFOLLOW|unix.O_NONBLOCK, 0) //nolint:gosec // G304: the account's own session named it
	if err != nil {
		return nil, fmt.Errorf("the packager's log: %w", err)
	}
	defer func() { _ = file.Close() }()
	info, err := file.Stat()
	if err != nil {
		return nil, fmt.Errorf("the packager's log: %w", err)
	}
	if !info.Mode().IsRegular() {
		return nil, os.ErrInvalid
	}
	size := min(info.Size(), end)
	if from > size {
		from = 0
	}
	start := max(from, size-window)
	data, err := io.ReadAll(io.NewSectionReader(file, start, size-start))
	if err != nil {
		return nil, fmt.Errorf("the packager's log: %w", err)
	}
	whole := bytes.LastIndexByte(data, '\n') + 1 // a line that is still being written is the next read's
	out := &Console{End: start + int64(whole), Cut: start > from}
	data = data[:whole]
	if out.Cut { // the window may start inside a line
		data = data[bytes.IndexByte(data, '\n')+1:]
	}
	first := ""
	if start > 0 {
		head, _ := io.ReadAll(io.NewSectionReader(file, 0, min(start, headMax)))
		first = firstFile(string(redact.Scrub(head, nil, true)))
	}
	rows, loaded := split(string(redact.Scrub(data, nil, true)), first)
	out.Last, out.loaded = newest(rows[loaded:], nil), loaded
	wanted := logs.Filter(grep)
	for i := range rows {
		if grep == "" || wanted(rows[i].Message) {
			out.Rows = append(out.Rows, rows[i])
		}
	}
	return out, nil
}

// firstFile is the file of the first load that a log's text tells of: the app's own.
func firstFile(text string) string {
	for line := range strings.SplitSeq(ansiCode.ReplaceAllString(text, ""), "\n") {
		if m := loadedRx.FindStringSubmatch(strings.TrimRight(line, " \r")); len(m) > 0 {
			return m[1]
		}
	}
	return ""
}

// split finds the rows of a log's text, and how many of them stand before the app's newest load. first is the app's own first file, "" when
// the text is the log from its start.
func split(text, first string) (rows []Row, loaded int) {
	if first == "" {
		first = firstFile(text)
	}
	rows = []Row{}
	lines := strings.Split(ansiCode.ReplaceAllString(text, ""), "\n")
	for i := range lines {
		lines[i] = strings.TrimRight(lines[i], "\r")
	}
	for i := 0; i < len(lines); i++ {
		found := rowRx.FindStringSubmatch(lines[i])
		if found == nil {
			if m := loadedRx.FindStringSubmatch(strings.TrimRight(lines[i], " ")); len(m) > 0 && m[1] == first {
				loaded = len(rows)
			}
			continue
		}
		level, said, side := strings.ToLower(found[2]), found[3], found[1]
		if side == "iOS" || side == "DOM" {
			side = ""
		}
		if level == "group" {
			continue
		}
		if level == "warn" || level == "error" {
			end := i + 1
			for end < len(lines) && end-i <= errorLines && !rowRx.MatchString(lines[end]) && !statusRx.MatchString(lines[end]) {
				end++
			}
			row := trouble(level, said, lines[i+1:end])
			row.side = side
			rows = append(rows, row)
			i = end - 1
			continue
		}
		for i+1 < len(lines) && goesOn.MatchString(lines[i+1]) && !rowRx.MatchString(lines[i+1]) {
			i++
			said += "\n" + lines[i]
		}
		rows = append(rows, Row{Level: level, Message: clip(said, logMax), side: side})
	}
	return rows, loaded
}

// trouble is the row of an error or a warning: said is what stands behind its level, under it are the lines below.
func trouble(level, said string, under []string) Row {
	row := Row{Level: level}
	message := []string{said}
	for len(under) > 0 && strings.TrimSpace(under[0]) != "" && !restRx.MatchString(under[0]) && !frameRx.MatchString(under[0]) && !placeRx.MatchString(under[0]) {
		message, under = append(message, strings.TrimSpace(under[0])), under[1:]
	}
	row.Message = clip(plain(strings.Join(message, "\n")), errorMax)
	row.thrown = level == "error" && thrownRx.MatchString(message[0]) || promiseRx.MatchString(firstLine(row.Message))
	title, marked, code := "", "", ""
	theirs := false // the code beside the error is of a package
	for _, line := range under {
		line = strings.TrimRight(line, " \t")
		if m := titleRx.FindStringSubmatch(line); m != nil {
			if row.At != "" || marked != "" && !theirs { // the components around it, told under an error that has its place already
				break
			}
			title, marked, code, theirs = m[1], "", "", false
		} else if m = markedRx.FindStringSubmatch(line); m != nil && marked == "" {
			marked, code = m[1], clip(strings.TrimSpace(m[2]), codeMax)
		} else if m = frameRx.FindStringSubmatch(line); len(m) > 0 && !own(m[2]) {
			theirs = theirs || row.At == "" && path.Base(m[2]) == title
		} else if len(m) > 0 && len(row.Stack) < ownFrames {
			row.Stack = append(row.Stack, fmt.Sprintf("%s (%s:%s:%s)", m[1], m[2], m[3], m[4]))
			if row.At == "" {
				row.At = m[2] + ":" + m[3]
			}
		} else if m = placeRx.FindStringSubmatch(line); len(m) > 0 && own(m[1]) && len(row.Stack) < ownFrames {
			row.Stack = append(row.Stack, fmt.Sprintf("%s:%s:%s", m[1], m[2], m[3]))
			if row.At == "" {
				row.At = m[1] + ":" + m[2]
			}
		}
	}
	if m := brokenRx.FindStringSubmatch(message[0]); m != nil && row.At == "" {
		row.At = m[1] + ":" + m[2]
	}
	if row.At == "" && title != "" && marked != "" && !theirs {
		row.At = title + ":" + marked
	}
	file, _, _ := strings.Cut(row.At, ":")
	if row.At != "" && strings.HasSuffix(row.At, ":"+marked) && (title == "" || path.Base(file) == title) { // the code beside it is that line's
		row.Code = code
	}
	return row
}

// own says whether a frame's file is the project's: named by Metro, and not of a package or of the engine.
func own(file string) bool {
	return !strings.Contains(file, "node_modules/") && !strings.Contains(file, "://") && !strings.Contains(file, ".bundle") && !strings.HasPrefix(file, "<") &&
		!strings.HasPrefix(file, "address at ") && file != "native" && !strings.HasSuffix(file, "InternalBytecode.js")
}

// plain is an error's message without the brackets of an error object and the engine's name.
func plain(message string) string {
	message = engineRx.ReplaceAllString(strings.TrimSpace(message), "")
	if inner, open := strings.CutPrefix(message, "["); open && !namedRx.MatchString(message) {
		if whole, closed := strings.CutSuffix(inner, "]"); closed {
			return whole
		}
	}
	return message
}

// newest is the last error of rows in short, of those that an app of a phone wrote and whose message mine takes (nil: all). The packager may
// tell one error twice, once with its place and once without; and an app that dies at its start goes on to errors inside of React, which only
// follow. So of errors that stand directly one after another, the last one with a place in the project is it. An error of a promise that
// nothing waited for follows from none of them.
func newest(rows []Row, mine func(message string) bool) *Error {
	var last *Error
	together := true // nothing but errors stands between this row and the last error
	for i := len(rows) - 1; i >= 0 && (last == nil || last.At == ""); i-- {
		row := &rows[i]
		if row.side != "" {
			continue
		}
		if row.Level != "error" && !row.thrown {
			together = together && last == nil
			continue
		}
		if saidRx.MatchString(row.Message) || !row.thrown {
			continue
		}
		message := inShort(row.Message)
		if mine != nil && !mine(message) {
			continue
		}
		if last == nil || row.At != "" && (together || message == last.Message) {
			together = together && !promiseRx.MatchString(firstLine(row.Message))
			last = &Error{Message: message, At: row.At, Code: row.Code}
		}
	}
	return last
}

// Told is Short of an error that the app itself tells: what the log's reader hides of a message and cuts off is hidden and cut off here too, or
// the two would not be the same.
func Told(message string) string {
	return inShort(clip(plain(string(redact.Scrub([]byte(message), nil, true))), errorMax))
}

// Short is the message of an error as Error has it, from any of the forms in which Metro, the device's own log and the error's page write it.
func Short(message string) string { return inShort(plain(message)) }

// Rejection says whether an error's text is that of a promise that nothing waited for: it tells of another error.
func Rejection(text string) bool { return promiseRx.MatchString(firstLine(text)) }

// inShort is the first line of an error's message, without the words that React Native puts before it.
func inShort(message string) string {
	if !promiseRx.MatchString(firstLine(message)) {
		message = wrapRx.ReplaceAllString(message, "")
	}
	if found := promiseRx.FindStringSubmatch(firstLine(message)); found != nil {
		if found[1] != "" {
			return found[1]
		}
		if _, below, more := strings.Cut(message, "\n"); more {
			message = below
		}
	}
	return firstLine(message)
}

func firstLine(text string) string {
	line, _, _ := strings.Cut(text, "\n")
	return line
}

func clip(text string, most int) string {
	if runes := []rune(text); len(runes) > most {
		return string(runes[:most])
	}
	return text
}
