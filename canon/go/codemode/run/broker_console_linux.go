//go:build linux

package run

import (
	"bytes"
	"context"
	"io"
	"os"
	"regexp"
	"strings"

	"golang.org/x/sys/unix"

	"frostline/codemode/runjson"
	"frostline/domain/logs"
	"frostline/domain/redact"
)

// consoleWindow is how much of the end of Metro's log one read looks at.
const consoleWindow = 256 << 10

var (
	// consoleLine is a line that Metro writes for a console call of the app: " LOG  text". Warnings and errors are in the device's own log.
	consoleLine = regexp.MustCompile(`^ ?(LOG|INFO|DEBUG|TRACE)  ?(.*)$`)
	metroLine   = regexp.MustCompile(`^ ?(?:LOG|INFO|DEBUG|TRACE|WARN|ERROR|GROUP)  `)
	goesOn      = regexp.MustCompile(`^(?:  |[}\])])`) // the rest of an object that was printed over several lines
	ansiCode    = regexp.MustCompile("\x1b\\[[0-9;]*[A-Za-z]")
)

// withConsole adds to a read of the script log what the app printed with console.log. The app of a React Native project tells Metro, not
// the device, so `lines` (warnings, errors, exceptions) was empty for it and the answer read as if the app printed nothing. It is a
// field of its own: a check that holds `lines` to be empty means errors.
func (b *Broker) withConsole(ctx context.Context, c *call, args, out map[string]any, tail int) {
	if b.scoped || b.opts.Console == nil || c != nil && c.cursor != "" || !runjson.Truthy(out["ok"]) {
		return
	}
	device := b.deviceOf(c)
	path := b.opts.Console(ctx, device)
	if path == "" {
		return
	}
	b.mu.Lock()
	from := b.consoleAt[device]
	b.mu.Unlock()
	if !runjson.Truthy(args["since_last"]) {
		from = 0
	}
	grep, _ := args["grep"].(string)
	rows, end, cut, err := readConsole(path, from, grep)
	if err != nil {
		return
	}
	b.mu.Lock()
	b.consoleAt[device] = end
	b.mu.Unlock()
	if len(rows) > tail {
		rows, cut = rows[len(rows)-tail:], true
	}
	room := runLogBytes - runjson.Size(out)
	first := len(rows)
	for first > 0 {
		if room -= runjson.Size(rows[first-1]) + 1; room < 0 {
			cut = true
			break
		}
		first--
	}
	out["console"], out["console_log"] = rows[first:], path
	if cut {
		out["truncated"] = true
	}
}

// readConsole reads the console lines of Metro's log from a place on (at most consoleWindow of its end), those that hold grep, and where
// the log ended. A log that is shorter than the place is a new one and is read from its start.
func readConsole(path string, from int64, grep string) (rows []any, end int64, cut bool, err error) {
	rows = []any{}
	file, err := os.OpenFile(path, os.O_RDONLY|unix.O_NOFOLLOW|unix.O_NONBLOCK, 0) //nolint:gosec // G304: the account's own session named it
	if err != nil {
		return nil, 0, false, err
	}
	defer func() { _ = file.Close() }()
	info, err := file.Stat()
	if err != nil {
		return nil, 0, false, err
	}
	if !info.Mode().IsRegular() {
		return nil, 0, false, os.ErrInvalid
	}
	size := info.Size()
	if from > size {
		from = 0
	}
	start := max(from, size-consoleWindow)
	data, err := io.ReadAll(io.NewSectionReader(file, start, size-start))
	if err != nil {
		return nil, 0, false, err
	}
	whole := bytes.LastIndexByte(data, '\n') + 1 // a line that is still being written is the next read's
	end = start + int64(whole)
	data = data[:whole]
	if start > from { // the window may start inside a line
		cut = true
		data = data[bytes.IndexByte(data, '\n')+1:]
	}
	wanted := logs.Filter(grep)
	lines := strings.Split(ansiCode.ReplaceAllString(string(redact.Scrub(data, nil, true)), ""), "\n")
	for i := 0; i < len(lines); i++ {
		found := consoleLine.FindStringSubmatch(strings.TrimRight(lines[i], "\r"))
		if found == nil {
			continue
		}
		text := found[2]
		for i+1 < len(lines) && goesOn.MatchString(lines[i+1]) && !metroLine.MatchString(lines[i+1]) {
			i++
			text += "\n" + strings.TrimRight(lines[i], "\r")
		}
		if grep == "" || wanted(text) {
			rows = append(rows, map[string]any{"level": strings.ToLower(found[1]), "message": clipRunes(text, 4096)})
		}
	}
	return rows, end, cut, nil
}
