package codemode

import (
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"syscall"
	"unicode"
	"unicode/utf8"

	"frostline/domain/nextstep"
)

const maxCheckPathBytes = 1024

// checkPath is execute's file argument as decoded: a path when it is a string.
type checkPath = any

type fileField struct {
	value any
	key   string
}

// FileFailure is a check file that cannot be sent: a typed failure with the fix (frostline_run.AgentFileError).
func FileFailure(kind, message string, step nextstep.Step, fields ...fileField) *Record {
	record := NewObject()
	record.SetBool("ok", false)
	record.SetString("error", kind)
	record.SetString("message", message)
	for _, f := range fields {
		switch typed := f.value.(type) {
		case string:
			record.SetString(f.key, typed)
		case int:
			record.SetInt(f.key, int64(typed))
		case []string:
			record.SetRecord(f.key, StringList(typed))
		}
	}
	SetStep(record, step)
	return record
}

// SetStep puts a next step into a record. The steps of an agent's own files and sessions are about no phone.
func SetStep(record *Record, step nextstep.Step) {
	said := step.Said("")
	if said.Next != "" {
		record.SetString("next", said.Next)
	}
	if said.Hint != "" {
		record.SetString("hint", said.Hint)
	}
	if len(said.Or) != 0 {
		record.SetRecord("or", StringList(said.Or))
	}
}

// ReadCheckFile reads a check file where the agent is (frostline_mcp.agent_file): the script, its language and its file name,
// or a typed failure. folders are the MCP session's: a path outside them is refused, and nil folders open none.
func ReadCheckFile(surface *Surface, folders *Folders, raw checkPath) (string, string, string, *Record) {
	return readCheckFile(surface, raw, func(path string, limit int) ([]byte, *FolderRefusal, error) {
		return readCheck(folders, path, limit)
	})
}

// ReadOwnCheckFile is `frostline run FILE` at the person's own shell: any path it names, read the same way (a symlink as the
// last part, a FIFO or a hard-linked file refused).
func ReadOwnCheckFile(surface *Surface, path string) (string, string, string, *Record) {
	return readCheckFile(surface, path, readOwn)
}

func readCheckFile(surface *Surface, raw any, read func(string, int) ([]byte, *FolderRefusal, error)) (string, string, string, *Record) {
	path, ok := raw.(string)
	if !ok || PythonStrip(path) == "" || utf8.RuneCountInString(path) > maxCheckPathBytes || strings.Contains(path, "\x00") {
		return "", "", "", FileFailure("usage", "file must be a path on your machine, up to 1024 characters", nextstep.Step{})
	}
	shown := clipRunes(path, 200)
	kinds, limit := surface.CheckFiles()
	suffix := strings.ToLower(pythonExt(path))
	lang, known := kinds[suffix]
	if !known {
		names := make([]string, 0, len(kinds))
		for name := range kinds {
			names = append(names, name)
		}
		sort.Strings(names)
		return "", "", "", FileFailure("file-kind", shown+" is not a check file: name it .ts or .js (a script) or .yaml (a Maestro flow)",
			nextstep.Words("save the check as checks/NAME.ts, then call execute({file: ...}) again"), fileField{shown, "path"}, fileField{names, "kinds"})
	}
	data, refusal, err := read(expandUser(path), limit)
	var notRegular *notRegularError
	switch {
	case refusal != nil && !refusal.Missing:
		return "", "", "", FileFailure("file-outside", "execute refused: "+refusal.Message, checkNext(refusal), fileField{"agent", "where"})
	case refusal != nil || errors.Is(err, os.ErrNotExist):
		inner := Quote(shown, true)
		return "", "", "", FileFailure("file-not-found", "no file "+shown+" on the agent's machine (where you call execute from)",
			nextstep.Words("save the check at "+shown+" first (your Write tool), then call execute({file: "+inner+"}) again"),
			fileField{shown, "path"}, fileField{"agent", "where"})
	case errors.As(err, &notRegular):
		return "", "", "", FileFailure("file-not-text", shown+" is not a regular file", nextstep.Step{}, fileField{shown, "path"}, fileField{"agent", "where"})
	case errors.Is(err, ErrHardLinked):
		return "", "", "", FileFailure("file-not-text", shown+" has other hard links, so it may be another of your files under a second name",
			nextstep.Words("save the check as a file of its own, then call again"), fileField{shown, "path"}, fileField{"agent", "where"})
	case err != nil:
		return "", "", "", FileFailure("file-not-text", "cannot read "+shown+" on the agent's machine: "+strerror(err), nextstep.Step{},
			fileField{shown, "path"}, fileField{"agent", "where"})
	case len(data) > limit:
		return "", "", "", FileFailure("file-too-large", fmt.Sprintf("%s is larger than %d KiB", shown, limit>>10),
			nextstep.Words("split the check into smaller files"), fileField{shown, "path"}, fileField{limit, "limit"})
	case !utf8.Valid(data):
		return "", "", "", FileFailure("file-not-text", shown+" is not UTF-8 text", nextstep.Step{}, fileField{shown, "path"}, fileField{"agent", "where"})
	case PythonStrip(string(data)) == "":
		return "", "", "", FileFailure("file-not-text", shown+" is empty", nextstep.Words("write the check into it, then call again"), fileField{shown, "path"})
	}
	return string(data), lang, clipRunes(filepath.Base(path), 120), nil
}

// checkNext is the way on after a check that is outside the folders: its text needs no file, unless its name says that it is none to read.
func checkNext(refusal *FolderRefusal) nextstep.Step {
	if refusal.Denied {
		return refusal.Step
	}
	return nextstep.Words("send the check's text as `script`, without `file`, or " + refusal.Step.Said("").Hint)
}

type notRegularError struct{}

func (*notRegularError) Error() string { return "not a regular file" }

// readCheck reads at most limit+1 bytes of a check file the folders allow (Folders, the rule the app tool reads builds by).
// A symlink in the path that leads out of the folders is refused.
func readCheck(folders *Folders, path string, limit int) ([]byte, *FolderRefusal, error) {
	resolved, root, refusal := folders.Resolve(path)
	if refusal != nil {
		return nil, refusal, nil
	}
	data, err := readBelow(root, resolved, folders.Join(path), limit)
	return data, nil, err
}

// readOwn reads a check file the person named at their own shell, below its own parent folder.
func readOwn(path string, limit int) ([]byte, *FolderRefusal, error) {
	abs, err := filepath.Abs(path)
	if err != nil {
		return nil, nil, err //nolint:wrapcheck // shown as strerror
	}
	data, err := readBelow(filepath.Dir(abs), abs, abs, limit)
	return data, nil, err
}

// readBelow opens resolved below root without blocking on a FIFO, a regular file with one link, and reads at most limit+1
// bytes. A symlink as the last path part (named) is refused.
func readBelow(root, resolved, named string, limit int) ([]byte, error) {
	if info, err := os.Lstat(named); err == nil && info.Mode()&fs.ModeSymlink != 0 {
		return nil, &notRegularError{}
	}
	file, err := OpenFile(root, resolved, syscall.O_NONBLOCK|syscall.O_CLOEXEC)
	if errors.Is(err, ErrNotRegular) {
		return nil, &notRegularError{}
	}
	if err != nil {
		return nil, err //nolint:wrapcheck // matched with errors.Is and shown as strerror
	}
	defer func() { _ = file.Close() }()
	return io.ReadAll(io.LimitReader(file, int64(limit)+1)) //nolint:wrapcheck // shown as strerror
}

// strerror is Python's OSError.strerror: the C library message, capitalized.
func strerror(err error) string {
	var errno syscall.Errno
	text := err.Error()
	if errors.As(err, &errno) {
		text = errno.Error()
	}
	first, width := utf8.DecodeRuneInString(text)
	return string(unicode.ToUpper(first)) + text[width:]
}

// pythonExt is os.path.splitext's suffix: leading dots of the name are not a separator.
func pythonExt(path string) string {
	name := filepath.Base(path)
	if strings.HasSuffix(path, "/") {
		return ""
	}
	trimmed := strings.TrimLeft(name, ".")
	dot := strings.LastIndexByte(trimmed, '.')
	if dot < 0 {
		return ""
	}
	return trimmed[dot:]
}

func expandUser(path string) string {
	if path != "~" && !strings.HasPrefix(path, "~/") {
		return path
	}
	home, err := os.UserHomeDir()
	if err != nil {
		return path
	}
	return home + path[1:]
}

func clipRunes(text string, limit int) string {
	runes := []rune(text)
	if len(runes) > limit {
		return string(runes[:limit])
	}
	return text
}

// PythonStrip is str.strip(): Go's whitespace plus the information separators U+001C to U+001F.
func PythonStrip(text string) string {
	return strings.TrimFunc(text, func(r rune) bool { return unicode.IsSpace(r) || (r >= 0x1c && r <= 0x1f) })
}
