// Package artifacts is the bounded store of a caller's Code Mode artifacts (frostline_artifacts.py): a published output's payload
// (a file, or a folder as a tar archive) beside its handle, in the caller's out/.artifacts. It writes the store exactly as the
// Python module does, which keeps reading and writing the same store (the `frostline artifacts` CLI): ROOT/out/.artifacts/ID/data
// and ROOT/out/.artifacts/ID/handle.json, staged in a private .publish-* folder and renamed into place under .lock.
package artifacts

import (
	"bytes"
	"crypto/rand"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"math"
	"os"
	"path/filepath"
	"slices"
	"sort"
	"strconv"
	"strings"
	"time"

	"golang.org/x/sys/unix"

	"frostline/codemode/runjson"
)

const (
	// Directory is the catalog's folder in the caller's out/.
	Directory = ".artifacts"
	// Workspace is the folder of the caller's out/ a run's outputs are published from.
	Workspace = ".code"
	// MaxRange is the most one read returns.
	MaxRange = 64 << 10
	// MaxArtifact is the largest artifact.
	MaxArtifact = 544 << 20
	// MaxPerCaller bounds every artifact of a caller together.
	MaxPerCaller = 2 << 30
	// MaxCount is the most artifacts a caller keeps.
	MaxCount = 2048
	// MaxPage is the most one list returns.
	MaxPage = 50
	// MaxFiles is the most entries a published folder holds.
	MaxFiles = 40000
	// maxDepth is how deep a published folder may nest; handleBytes the most of handle.json that is read.
	maxDepth    = 24
	handleBytes = 2049
	chunk       = 256 << 10
)

// Kinds are the kinds an artifact may be.
func Kinds() []string {
	return []string{"screenshot", "recording", "take", "snapshot", "report", "output"}
}

// Error is a refused artifact call (frostline_artifacts.ArtifactError): Code is the reply's error, Message its text.
type Error struct {
	Code    string
	Message string
}

func (e *Error) Error() string { return e.Message }

func refuse(code, message string) *Error { return &Error{Code: code, Message: message} }

// errUnsafe is a path component that could leave the folder it is opened in (frostline_artifacts.open_path's ValueError).
var errUnsafe = errors.New("unsafe artifact component")

func notFound() *Error { return refuse("not-found", "no artifact with this ID in your output area") }

// isID is whether name is an artifact ID: 32 lowercase hex digits.
func isID(name string) bool {
	if len(name) != 32 {
		return false
	}
	for _, c := range name {
		if (c < '0' || c > '9') && (c < 'a' || c > 'f') {
			return false
		}
	}
	return true
}

// Catalog is the caller's catalog folder ROOT/out/.artifacts, refused when a link on its path makes it another folder; with
// create it is made (0700, its missing parents as the umask allows).
func Catalog(root string, create bool) (string, error) {
	directory := pathlibString(append(parts(root), "out", Directory))
	if !filepath.IsAbs(directory) || realpath(directory) != directory {
		return "", refuse("path", "artifact output area cannot be a link")
	}
	if create {
		if err := mkdirExistOK(directory); err != nil {
			return "", err
		}
	}
	return directory, nil
}

// mkdirExistOK is pathlib's mkdir(mode=0o700, parents=True, exist_ok=True): the parents are made 0777 under the umask.
func mkdirExistOK(directory string) error {
	err := os.Mkdir(directory, 0o700)
	if parent := filepath.Dir(directory); errors.Is(err, os.ErrNotExist) && parent != directory {
		if parentErr := os.MkdirAll(parent, 0o777); parentErr != nil { //nolint:gosec // G301: pathlib's parents, as the umask allows
			return parentErr //nolint:wrapcheck // the OS's own error, as Python raises it
		}
		err = os.Mkdir(directory, 0o700)
	}
	if err != nil {
		if info, statErr := os.Stat(directory); statErr == nil && info.IsDir() {
			return nil
		}
	}
	return err //nolint:wrapcheck // the OS's own error, as Python raises it
}

// handle reads and checks one catalog entry's handle.json (frostline_artifacts._handle).
func handle(directory string, id any) (runjson.Object, error) {
	name, isText := id.(string)
	if !isText || !isID(name) {
		return nil, refuse("usage", "expected an artifact ID")
	}
	item, err := readHandle(directory, name)
	if err != nil {
		return nil, notFound()
	}
	return item, nil
}

func readHandle(directory, name string) (runjson.Object, error) {
	fd, err := openPath(directory, []string{name, "handle.json"}, openFile)
	if err != nil {
		return nil, err
	}
	defer closeFD(fd)
	if !isRegular(fd) {
		return nil, errors.New("invalid catalog entry")
	}
	buf := make([]byte, handleBytes)
	n, err := unix.Read(fd, buf)
	if err != nil {
		return nil, err //nolint:wrapcheck // turned into not-found by the caller
	}
	item, err := strictObject(buf[:n])
	if err != nil {
		return nil, err
	}
	keys := []string{}
	for key := range item {
		if key != "session" {
			keys = append(keys, key)
		}
	}
	sort.Strings(keys)
	size, sized := runjson.Int(item["bytes"])
	_, created := item["created"].(string)
	_, run := item["run"].(string)
	kind, kinded := item["kind"].(string)
	if !slices.Equal(keys, []string{"bytes", "created", "id", "kind", "run"}) || item["id"] != name || !kinded ||
		!slices.Contains(Kinds(), kind) || !sized || size < 0 || size > MaxArtifact || !created || !run {
		return nil, errors.New("invalid catalog entry")
	}
	return item, nil
}

// entries are every handle of the catalog (frostline_artifacts._entries): one entry that cannot be read is not-found for all.
func entries(directory string) ([]runjson.Object, error) {
	if info, err := os.Stat(directory); err != nil || !info.IsDir() {
		return nil, nil //nolint:nilerr // Path.is_dir(): no catalog folder is an empty catalog
	}
	ids, err := catalogIDs(directory)
	if err != nil {
		return nil, err
	}
	out := make([]runjson.Object, 0, len(ids))
	for _, id := range ids {
		item, err := handle(directory, id)
		if _, there := os.Lstat(filepath.Join(directory, id)); err != nil && errors.Is(there, os.ErrNotExist) {
			continue // Take took it out since it was listed
		}
		if err != nil {
			return nil, err
		}
		out = append(out, item)
	}
	return out, nil
}

func catalogIDs(directory string) ([]string, error) {
	names, err := os.ReadDir(directory)
	if err != nil {
		return nil, err //nolint:wrapcheck // the OS's own error, as Python raises it
	}
	var ids []string
	for _, entry := range names {
		if isID(entry.Name()) {
			ids = append(ids, entry.Name())
			if len(ids) > MaxCount {
				return nil, refuse("budget", "artifact catalog is full")
			}
		}
	}
	return ids, nil
}

// readable is whether a run of session reads item: its own session's, and those no session made.
func readable(item runjson.Object, session string) bool {
	owner, has := item["session"]
	return !has || owner == "" || owner == session
}

// public is the handle a caller sees: without its session.
func public(item runjson.Object) runjson.Object {
	out := make(runjson.Object, len(item))
	for k, v := range item {
		if k != "session" {
			out[k] = v
		}
	}
	return out
}

// Publish is frostline_artifacts.publish: SOURCE (a file or folder in ROOT/out/.code) copied whole into the catalog as an
// artifact of kind, made by run for session, at most limit bytes (and the caller's headroom); the handle is committed only after
// its payload is complete. It answers the public handle: id, kind, bytes, created and run.
func Publish(root, source, kind, run, session string, limit int64) (runjson.Object, error) {
	rootParts, sourceParts := parts(root), parts(source)
	work := append(slices.Clone(rootParts), "out", Workspace)
	if !slices.Contains(Kinds(), kind) || len(sourceParts) <= len(work) || !slices.Equal(sourceParts[:len(work)], work) {
		return nil, refuse("path", "artifact must be in the caller output area")
	}
	directory, err := Catalog(root, true)
	if err != nil {
		return nil, err
	}
	lock, err := unix.Open(filepath.Join(directory, ".lock"), unix.O_CREAT|unix.O_RDWR|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0o600)
	if err != nil {
		return nil, &os.PathError{Op: "open", Path: filepath.Join(directory, ".lock"), Err: err}
	}
	defer closeFD(lock)
	if lockErr := unix.Flock(lock, unix.LOCK_EX); lockErr != nil {
		return nil, &os.PathError{Op: "flock", Path: filepath.Join(directory, ".lock"), Err: lockErr}
	}
	all, err := entries(directory)
	if err != nil {
		return nil, err
	}
	headroom := int64(MaxPerCaller)
	for _, item := range all {
		size, _ := runjson.Int(item["bytes"])
		headroom -= size
	}
	if len(all) >= MaxCount || headroom <= 0 {
		return nil, refuse("budget", "artifact catalog is full")
	}
	limit = min(limit, MaxArtifact, headroom)
	id, err := newID()
	if err != nil {
		return nil, err
	}
	scratch, err := os.MkdirTemp(directory, ".publish-")
	if err != nil {
		return nil, err //nolint:wrapcheck // the OS's own error, as Python raises it
	}
	defer func() { _ = os.RemoveAll(scratch) }()
	stage := filepath.Join(scratch, id)
	if mkErr := os.Mkdir(stage, 0o700); mkErr != nil {
		return nil, mkErr //nolint:wrapcheck // the OS's own error, as Python raises it
	}
	size, err := writeData(root, sourceParts[len(rootParts):], filepath.Join(stage, "data"), limit)
	if err != nil {
		return nil, err
	}
	created := isoNow()
	item := runjson.Object{"id": id, "kind": kind, "bytes": json.Number(strconv.FormatInt(size, 10)), "created": created, "run": run,
		"session": session}
	text := `{"id": ` + pyString(id) + `, "kind": ` + pyString(kind) + `, "bytes": ` + strconv.FormatInt(size, 10) +
		`, "created": ` + pyString(created) + `, "run": ` + pyString(run) + `, "session": ` + pyString(session) + `}`
	if err := writeNew(filepath.Join(stage, "handle.json"), []byte(text)); err != nil {
		return nil, err
	}
	if err := os.Rename(stage, filepath.Join(directory, id)); err != nil {
		return nil, err //nolint:wrapcheck // the OS's own error, as Python raises it
	}
	return public(item), nil
}

// writeData creates data (O_EXCL, never a link) and copies the source into it: a folder as a tar archive, a regular file as it
// is, at most limit bytes and exactly the size it had when it was opened.
func writeData(root string, rel []string, data string, limit int64) (int64, error) {
	dest, err := os.OpenFile(data, os.O_WRONLY|os.O_CREATE|os.O_EXCL|unix.O_NOFOLLOW, 0o666) //nolint:gosec // G302,G304: a new file of the private stage, under the umask as Python makes it
	if err != nil {
		return 0, err //nolint:wrapcheck // the OS's own error, as Python raises it
	}
	defer func() { _ = dest.Close() }()
	fd, err := openPath(root, rel, openFile)
	if err != nil {
		return 0, err
	}
	defer closeFD(fd)
	var st unix.Stat_t
	if err := unix.Fstat(fd, &st); err != nil {
		return 0, &os.PathError{Op: "fstat", Path: data, Err: err}
	}
	switch st.Mode & unix.S_IFMT {
	case unix.S_IFDIR:
		size, err := writeArchive(fd, dest, limit)
		if err != nil {
			return 0, err
		}
		return size, dest.Close() //nolint:wrapcheck // the OS's own error, as Python raises it
	case unix.S_IFREG:
		if st.Size > limit {
			return 0, refuse("budget", "artifact exceeds the caller byte limit")
		}
		w := &bounded{dest: dest, limit: limit}
		buf := make([]byte, chunk)
		for {
			n, err := unix.Read(fd, buf)
			if errors.Is(err, unix.EINTR) {
				continue
			}
			if err != nil {
				return 0, &os.PathError{Op: "read", Path: filepath.Join(rel...), Err: err}
			}
			if n == 0 {
				break
			}
			if err := w.write(buf[:n]); err != nil {
				return 0, err
			}
		}
		if w.bytes != st.Size {
			return 0, refuse("changed", "output changed during publication")
		}
		return w.bytes, dest.Close() //nolint:wrapcheck // the OS's own error, as Python raises it
	}
	return 0, refuse("path", "artifact must be a regular file or directory")
}

// writeNew writes a new file of the private stage (O_EXCL, never a link) under the umask.
func writeNew(path string, data []byte) error {
	f, err := os.OpenFile(path, os.O_WRONLY|os.O_CREATE|os.O_EXCL|unix.O_NOFOLLOW, 0o666) //nolint:gosec // G302,G304: a new file of the private stage
	if err != nil {
		return err //nolint:wrapcheck // the OS's own error, as Python raises it
	}
	if _, err := f.Write(data); err != nil {
		_ = f.Close()
		return err //nolint:wrapcheck // the OS's own error, as Python raises it
	}
	return f.Close() //nolint:wrapcheck // the OS's own error, as Python raises it
}

// bounded counts what is written and refuses the write that takes it past limit (frostline_artifacts.BoundedWriter).
type bounded struct {
	dest  *os.File
	limit int64
	bytes int64
}

func (b *bounded) write(data []byte) error {
	b.bytes += int64(len(data))
	if b.bytes > b.limit {
		return refuse("budget", "artifact exceeds the caller byte limit")
	}
	_, err := b.dest.Write(data)
	return err //nolint:wrapcheck // the OS's own error, as Python raises it
}

// List is frostline_artifacts.list_artifacts for a run of session: its own session's artifacts and those no session made, newest
// first. page holds the call's options as given: "limit" (1 to 50; 25 when absent) and "cursor" (an artifact ID; the first page
// when absent or null).
func List(root string, page runjson.Object, session string) (runjson.Object, error) {
	limit, given := page["limit"]
	if !given {
		limit = json.Number("25")
	}
	cursor := page["cursor"]
	n, isInt := runjson.Int(limit)
	text, isText := cursor.(string)
	if !isInt || n < 1 || n > MaxPage || (cursor != nil && (!isText || !isID(text))) {
		return nil, refuse("usage", "list needs a valid cursor and limit from 1 to 50")
	}
	directory, err := Catalog(root, false)
	if err != nil {
		return nil, err
	}
	all, err := entries(directory)
	if err != nil {
		return nil, err
	}
	items := make([]runjson.Object, 0, len(all))
	for _, item := range all {
		if readable(item, session) {
			items = append(items, item)
		}
	}
	sort.SliceStable(items, func(i, j int) bool {
		a, b := items[i]["created"].(string), items[j]["created"].(string) //nolint:forcetypeassert // checked by readHandle
		if a != b {
			return a > b
		}
		return items[i]["id"].(string) > items[j]["id"].(string) //nolint:forcetypeassert // checked by readHandle
	})
	if cursor != nil {
		at := slices.IndexFunc(items, func(item runjson.Object) bool { return item["id"] == text })
		if at < 0 {
			return nil, notFound()
		}
		items = items[at+1:]
	}
	listed := []any{}
	for _, item := range items[:min(len(items), int(n))] {
		listed = append(listed, public(item))
	}
	var next any
	if len(items) > int(n) {
		next = items[n-1]["id"]
	}
	return runjson.Object{"ok": true, "artifacts": listed, "next": next}, nil
}

// Read is frostline_artifacts.read_artifact for a run of session: one byte range of an artifact, base64, with the offset the next
// range starts at (nil at the end). request holds the call's values as given: "id", "offset" (0 when absent) and "length" (1 to
// MaxRange; MaxRange when absent).
func Read(root string, request runjson.Object, session string) (runjson.Object, error) {
	id := request["id"]
	offset, given := request["offset"]
	if !given {
		offset = json.Number("0")
	}
	length, given := request["length"]
	if !given {
		length = json.Number(strconv.Itoa(MaxRange))
	}
	from, fromOK := bigInt(offset)
	size, sizeOK := bigInt(length)
	if !fromOK || from < 0 || !sizeOK || size < 1 || size > MaxRange {
		return nil, refuse("usage", "range needs a nonnegative offset and length from 1 to 65536")
	}
	directory, err := Catalog(root, false)
	if err != nil {
		return nil, err
	}
	item, err := handle(directory, id)
	if err != nil {
		return nil, err
	}
	name := item["id"].(string) //nolint:forcetypeassert // checked by readHandle
	if !readable(item, session) {
		return nil, refuse("permission", "artifact "+name+" is another agent session's: an agent reads only its own session's")
	}
	total, _ := runjson.Int(item["bytes"])
	if from > total {
		return nil, refuse("usage", "offset is past the end of this artifact")
	}
	data, err := readRange(directory, name, total, from, size)
	if err != nil {
		return nil, notFound()
	}
	end := from + int64(len(data))
	var next any
	if end < total {
		next = json.Number(strconv.FormatInt(end, 10))
	}
	return runjson.Object{"ok": true, "artifact": public(item), "offset": json.Number(strconv.FormatInt(from, 10)),
		"bytes": json.Number(strconv.Itoa(len(data))), "next": next, "data_b64": base64.StdEncoding.EncodeToString(data)}, nil
}

func readRange(directory, name string, total, from, size int64) ([]byte, error) {
	fd, err := openPath(directory, []string{name, "data"}, openFile)
	if err != nil {
		return nil, err
	}
	defer closeFD(fd)
	var st unix.Stat_t
	if statErr := unix.Fstat(fd, &st); statErr != nil || st.Mode&unix.S_IFMT != unix.S_IFREG || st.Size != total {
		return nil, errors.New("invalid artifact data")
	}
	buf := make([]byte, min(size, st.Size-from))
	n, err := unix.Pread(fd, buf, from)
	if err != nil {
		return nil, err //nolint:wrapcheck // turned into not-found by the caller
	}
	return buf[:n], nil
}

// bigInt is a JSON integer as Python reads it (`type(v) is int`), one past int64 kept at its sign's end of the range.
func bigInt(v any) (int64, bool) {
	if n, ok := runjson.Int(v); ok {
		return n, true
	}
	text, isNumber := v.(json.Number)
	if !isNumber || strings.ContainsAny(string(text), ".eE") {
		return 0, false
	}
	if strings.HasPrefix(string(text), "-") {
		return math.MinInt64, true
	}
	return math.MaxInt64, true
}

// newID is uuid.uuid4().hex.
func newID() (string, error) {
	var b [16]byte
	if _, err := rand.Read(b[:]); err != nil {
		return "", err //nolint:wrapcheck // the system's random source
	}
	b[6] = b[6]&0x0f | 0x40
	b[8] = b[8]&0x3f | 0x80
	return hex.EncodeToString(b[:]), nil
}

// isoNow is datetime.now(timezone.utc).isoformat(): microseconds, left out when they are zero.
func isoNow() string {
	now := time.Now().UTC().Truncate(time.Microsecond)
	text := now.Format("2006-01-02T15:04:05")
	if us := now.Nanosecond() / 1000; us != 0 {
		text += "." + strconv.Itoa(1_000_000 + us)[1:]
	}
	return text + "+00:00"
}

// pyString is a string as Python's json.dumps writes it (ensure_ascii): every character past '~' as \uXXXX.
func pyString(s string) string {
	var b strings.Builder
	b.WriteByte('"')
	for _, r := range s {
		switch {
		case r == '"':
			b.WriteString(`\"`)
		case r == '\\':
			b.WriteString(`\\`)
		case r == '\n':
			b.WriteString(`\n`)
		case r == '\r':
			b.WriteString(`\r`)
		case r == '\t':
			b.WriteString(`\t`)
		case r == '\b':
			b.WriteString(`\b`)
		case r == '\f':
			b.WriteString(`\f`)
		case r >= ' ' && r <= '~':
			b.WriteRune(r)
		case r < 0x10000:
			b.WriteString(`\u` + hex4(int(r)))
		default:
			r -= 0x10000
			b.WriteString(`\u` + hex4(0xd800|int(r>>10)) + `\u` + hex4(0xdc00|int(r&0x3ff)))
		}
	}
	b.WriteByte('"')
	return b.String()
}

func hex4(n int) string {
	text := strconv.FormatInt(int64(n), 16)
	return strings.Repeat("0", 4-len(text)) + text
}

// strictObject decodes one JSON object and nothing after it (json.loads), its numbers kept as json.Number.
func strictObject(data []byte) (runjson.Object, error) {
	decoder := json.NewDecoder(bytes.NewReader(data))
	decoder.UseNumber()
	var v any
	if err := decoder.Decode(&v); err != nil {
		return nil, err //nolint:wrapcheck // turned into not-found by the caller
	}
	if _, err := decoder.Token(); !errors.Is(err, io.EOF) {
		return nil, errors.New("extra data")
	}
	o, ok := v.(runjson.Object)
	if !ok {
		return nil, errors.New("not an object")
	}
	return o, nil
}
