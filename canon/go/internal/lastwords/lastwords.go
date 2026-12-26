// Package lastwords keeps what the account's core said when it ended with an error, in a file beside its store, for the command
// that finds the core gone. The words name the start they are of (systemd's invocation id), so that a reader never takes those of an
// earlier start for today's reason.
package lastwords

import (
	"encoding/json"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"time"
	"unicode"
)

// most is how much of the words is kept, in runes: they are printed on one line.
const most = 1200

// note is the file.
type note struct {
	Start string `json:"start"`
	Words string `json:"words"`
}

// path is the file in the core's own folder (0700, in no device's view), beside the store.
func path(state string) string { return filepath.Join(state, "control-socket", "core-ended.json") }

// Keep writes why as the last words of start, in place of those of an earlier one. The file is there whole or not at all. Without a
// start (a core that systemd did not start) or a state folder nothing is written.
func Keep(state, start string, why error) error {
	if state == "" || start == "" || why == nil {
		return nil
	}
	raw, err := json.Marshal(note{Start: start, Words: oneLine(why.Error())})
	if err != nil {
		return fmt.Errorf("last words: %w", err)
	}
	name := path(state)
	next, err := os.CreateTemp(filepath.Dir(name), "core-ended-*.tmp") // O_EXCL, 0600
	if err != nil {
		return fmt.Errorf("last words: %w", err)
	}
	_, err = next.Write(raw)
	if closeErr := next.Close(); err == nil {
		err = closeErr
	}
	if err == nil {
		err = os.Rename(next.Name(), name)
	}
	if err != nil {
		_ = os.Remove(next.Name())
		return fmt.Errorf("last words: %w", err)
	}
	return nil
}

// Leave is how a core ends with an error: it says why in its log, and keeps it as the last words of the start systemd made (its
// environment names the start and the state folder). The journal is not where a person who typed a command looks first.
func Leave(log io.Writer, why error) {
	_, _ = fmt.Fprintln(log, "frostline-core:", why)
	if err := Keep(os.Getenv("FROSTLINE_STATE"), os.Getenv("INVOCATION_ID"), why); err != nil {
		_, _ = fmt.Fprintln(log, "frostline-core:", err)
	}
}

// Of returns the last words of start, "" when the file holds none of it.
func Of(state, start string) string {
	if kept, _ := read(state); start != "" && kept.Start == start {
		return oneLine(kept.Words)
	}
	return ""
}

// Since returns the last words of a start that ended after since, "" when none did.
func Since(state string, since time.Time) string {
	if kept, at := read(state); at.After(since) {
		return oneLine(kept.Words)
	}
	return ""
}

// read is what the file holds and when it was written; nothing for whatever else lies there.
func read(state string) (kept note, at time.Time) {
	file, err := os.OpenFile(path(state), os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0) //nolint:gosec // the account's own state folder
	if err != nil {
		return note{}, time.Time{}
	}
	defer func() { _ = file.Close() }()
	info, err := file.Stat()
	if err != nil || !info.Mode().IsRegular() {
		return note{}, time.Time{}
	}
	raw, err := io.ReadAll(io.LimitReader(file, 16*most))
	if err != nil || json.Unmarshal(raw, &kept) != nil {
		return note{}, time.Time{}
	}
	return kept, info.ModTime()
}

// oneLine is words as a terminal may show them: joined errors are lines of their own, and nothing in them moves the cursor.
func oneLine(words string) string {
	words = strings.ReplaceAll(strings.TrimSpace(words), "\n", "; ")
	words = strings.Map(func(r rune) rune {
		if !unicode.IsPrint(r) {
			return ' '
		}
		return r
	}, words)
	if runes := []rune(words); len(runes) > most {
		words = string(runes[:most]) + " …"
	}
	return words
}
