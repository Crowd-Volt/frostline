package mcp

import (
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"time"

	"golang.org/x/sys/unix"

	"frostline/codemode"
)

// Journal appends one line per tool call to the caller's journal (frostline_errors.journal_entry), when
// FROSTLINE_JOURNAL names an absolute path and the call is not itself an MCP child.
type Journal struct {
	Path string
	Run  string
}

// NewJournal reads the journal settings from the environment; nil when no journal is kept.
func NewJournal(getenv func(string) string) *Journal {
	path := getenv("FROSTLINE_JOURNAL")
	if path == "" || !filepath.IsAbs(path) || getenv("FROSTLINE_JOURNAL_VIA") != "" {
		return nil
	}
	return &Journal{Path: path, Run: getenv("FROSTLINE_EVAL_RUN")}
}

// errorClasses is frostline_errors.ERROR_CLASSES.
//
//nolint:gochecknoglobals // a constant list
var errorClasses = strings.Fields(`forward-start removed type stale-ref rows-unavailable capture capture-start no-frames clock
tracking action-failed apparmor call-limit disabled missing protocol-error run-stopped sandbox-unavailable source
source-limit untrusted-source artifact changed usage timeout permission scope busy full not-found unsupported
no-first-frame no-session verify gone stage publication expectation occluded launch-failed ownership no-effect
invalid-result filtered test-failed cleanup no-json cleanup-failed mismatch not-navigated not-running member-cli stopped
budget disk ambiguous selection-changed not-drawn metal-mismatch app-differs session flow-failed missed-frames cancelled
recording-not-ready not-in-kit update-refused internal audit still not-ready skipped step-failed unknown-tool app-exited
covered not-hittable device-failed evidence-unavailable tool-failed script-error cpu-limit image-budget scheme-not-registered session-ended
recorder-gone uncertain-start no-project dev-partial native-rebuild-needed file-not-found file-too-large file-not-text
file-kind file-not-resolved file-outside flow-header-missing flow-invalid use-execute-file relaunch-abandoned outcome-unknown stale-session person-driving`)

func setErrorClass(entry, record *codemode.Record) {
	if !record.IsObject() || record.Get("ok").JSON(codemode.JSONStyle{}) != "false" {
		entry.SetNull("error_class")
		return
	}
	entry.SetString("error_class", errorClass(record))
}

// errorClass names a failed result by a known class, so no text of its own is logged.
func errorClass(record *codemode.Record) string {
	if !record.IsObject() {
		return "other"
	}
	kind := record.Text("error")
	switch {
	case strings.HasPrefix(kind, "unknown tool"):
		return "unknown-tool"
	case slices.Contains(errorClasses, kind):
		return kind
	default:
		return "other"
	}
}

// setField is _field: a string clipped to 64 characters, or null for anything else (absent included).
func setField(entry *codemode.Record, key string, value *string) {
	if value == nil {
		entry.SetNull(key)
		return
	}
	entry.SetString(key, clip(*value, 64))
}

func (j *Journal) monotonic() float64 {
	if j == nil {
		return 0
	}
	var ts unix.Timespec
	if unix.ClockGettime(unix.CLOCK_MONOTONIC, &ts) != nil {
		return 0
	}
	return float64(ts.Sec) + float64(ts.Nsec)/1e9
}

// round is Python's round(x, n): correctly rounded from the exact binary value, as strconv formats it.
func round(value float64, places int) float64 {
	rounded, err := strconv.ParseFloat(strconv.FormatFloat(value, 'f', places, 64), 64)
	if err != nil {
		return value
	}
	return rounded
}

// line is frostline_errors.journal_entry(verb, "mcp", ...) rendered as json_dumps renders it.
func (j *Journal) line(tool any, monotonic float64, started time.Time, wallMS float64, result toolResult, device *string) string {
	verb := "unknown"
	if name, ok := tool.(string); ok && (name == codemode.ToolExecute || name == codemode.ToolSearch) {
		verb = name
	}
	record := result.record
	entry := codemode.NewObject()
	entry.SetString("verb", verb)
	entry.SetFloat("start_mono", round(monotonic, 3))
	entry.SetString("start_utc", started.UTC().Format("2006-01-02T15:04:05.000Z"))
	entry.SetFloat("end_mono", round(monotonic+wallMS/1000, 3))
	entry.SetFloat("wall_ms", round(wallMS, 1))
	if record.Has("app_ms") {
		entry.SetRecord("device_ms", record.Get("app_ms"))
	} else {
		entry.SetRecord("device_ms", record.Get("ms"))
	}
	// result_bytes is what the model is shown: the record's text (its schema key included) and the images; a structuredContent copy
	// of the same record is not counted again.
	resultBytes := len(result.text)
	for _, image := range result.images {
		if image.Has("text") {
			resultBytes += len(image.Text("text"))
		} else {
			resultBytes += len(image.Text("data"))
		}
	}
	entry.SetInt("result_bytes", int64(resultBytes))
	entry.SetInt("images", int64(len(result.images)))
	setErrorClass(entry, record)
	next := record.Get("next").JSON(codemode.JSONStyle{}) // whether the answer names a way on: a command, or words for a person
	entry.SetBool("next", record.Truthy("next") && (strings.HasPrefix(next, `"`) || strings.HasPrefix(next, "{")) || record.Truthy("hint"))
	entry.SetString("caller", "mcp")
	var session *string
	if record.Get("session").JSON(codemode.JSONStyle{}) != "null" && strings.HasPrefix(record.Get("session").JSON(codemode.JSONStyle{}), `"`) {
		text := record.Text("session")
		session = &text
	}
	setField(entry, "session", session)
	setField(entry, "device", device)
	if run := clip(j.Run, 64); run != "" {
		entry.SetString("run", run)
	} else {
		entry.SetNull("run")
	}
	return entry.JSON(codemode.JSONStyle{Compact: true})
}

func (j *Journal) toolCall(tool any, monotonic float64, started time.Time, wall time.Duration, result toolResult, device *string) {
	if j == nil {
		return
	}
	line := j.line(tool, monotonic, started, float64(wall.Microseconds())/1000, result, device)
	file, err := os.OpenFile(j.Path, os.O_WRONLY|os.O_APPEND|os.O_CREATE|syscall.O_NOFOLLOW, 0o600)
	if err != nil {
		return
	}
	_, _ = file.WriteString(line + "\n")
	_ = file.Close()
}
