package runpolicy

import (
	"bytes"
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"sync"
	"unicode/utf8"

	"golang.org/x/sys/unix"

	"frostline/codemode/runjson"
)

// Token areas, quota, app counts: moved from the Python serve. The places and limits are read from the environment each call
// (Python reads them once, at import).

const (
	minFree   = 10 << 30 // never fill the box's disk below this
	inodeCost = 4096     // review 3 L2: an empty file or folder costs this much of the quota
	ledgerMax = 1 << 20
)

// conf is CONF: serve's own configuration folder (FROSTLINE_SERVE_HOME).
func conf() string {
	if v := os.Getenv("FROSTLINE_SERVE_HOME"); v != "" {
		return v
	}
	return filepath.Join(home(), ".config", "frostline-serve")
}

// spool is SPOOL: the folder of the tokens' areas (FROSTLINE_SERVE_SPOOL).
func spool() string {
	if v := os.Getenv("FROSTLINE_SERVE_SPOOL"); v != "" {
		return v
	}
	return filepath.Join(home(), ".local", "share", "frostline-serve", "spool")
}

func home() string {
	if v := os.Getenv("HOME"); v != "" {
		return v
	}
	dir, _ := os.UserHomeDir()
	return dir
}

// envInt is int(os.environ.get(name, fallback)).
func envInt(name string, fallback int64) (int64, error) {
	raw, set := os.LookupEnv(name)
	if !set {
		return fallback, nil
	}
	n, err := strconv.ParseInt(strings.ReplaceAll(strings.TrimSpace(raw), "_", ""), 10, 64)
	if err != nil {
		return 0, fmt.Errorf("invalid literal for int() with base 10: %s", pyRepr(raw))
	}
	return n, nil
}

// areaQuota is AREA_QUOTA: per token, uploads, trees and outputs together (FROSTLINE_SERVE_SPOOL_GB, 20).
func areaQuota() (int64, error) {
	gb, err := envInt("FROSTLINE_SERVE_SPOOL_GB", 20)
	return gb << 30, err
}

// addMax is ADD_MAX: the app-store copies a token may make (review 3 T2; FROSTLINE_SERVE_ADD_MAX, 20).
func addMax() (int64, error) { return envInt("FROSTLINE_SERVE_ADD_MAX", 20) }

// areaName is the folder of a token's own area: its name and the first 12 hex digits of its credential id, as the broker's own
// token state is named. A token revoked and made again under the same name has another id, so it starts empty (REVIEW-goru-jail 1).
func areaName(rec runjson.Object) (string, error) {
	if !hasIdentity(rec) {
		return "", refused(403, "permission", "a token area needs the token's name and id")
	}
	return rec["name"].(string) + "-" + rec["hash"].(string)[:12], nil //nolint:forcetypeassert // hasIdentity checked both
}

// Area is the token's own spool area (700), made when it is missing.
func Area(rec runjson.Object) (string, error) {
	name, err := areaName(rec)
	if err != nil {
		return "", err
	}
	root := spool()
	d := filepath.Join(root, name)
	if err := mkdirAll(root, 0o700); err != nil {
		return "", err
	}
	if err := os.Mkdir(d, 0o700); err != nil && !isDir(d) {
		return "", err
	}
	for _, p := range []string{root, d} {
		err := os.Chmod(p, 0o700) // #nosec G302 -- a folder: 0700 is its owner's alone
		if err != nil {
			return "", err
		}
	}
	return d, nil
}

// mkdirAll is Path.mkdir(parents=True, mode=mode, exist_ok=True): the folder itself is made with mode, its missing parents with
// 0777 (less the umask).
func mkdirAll(path string, mode fs.FileMode) error {
	err := os.Mkdir(path, mode)
	if errors.Is(err, fs.ErrNotExist) {
		if parentErr := mkdirAll(filepath.Dir(path), 0o777); parentErr != nil {
			return parentErr
		}
		err = os.Mkdir(path, mode)
	}
	if err != nil && !isDir(path) {
		return err
	}
	return nil
}

func isDir(path string) bool {
	st, err := os.Stat(path)
	if err != nil {
		return false
	}
	return st.IsDir()
}

// areaBytes is what a folder costs of the quota: every file's size and inodeCost for each file and folder, links not followed
// (os.walk: a link to a folder costs a folder, a link to anything else its own size). An unreadable folder costs nothing more.
func areaBytes(d string) int64 {
	entries, err := os.ReadDir(d)
	if err != nil {
		return 0
	}
	var n int64
	for _, entry := range entries {
		path := filepath.Join(d, entry.Name())
		dir := entry.IsDir()
		if entry.Type()&fs.ModeSymlink != 0 {
			dir = isDir(path)
		}
		switch {
		case dir:
			n += inodeCost
			if entry.Type()&fs.ModeSymlink == 0 {
				n += areaBytes(path)
			}
		default:
			if st, err := os.Lstat(path); err == nil {
				n += st.Size() + inodeCost
			}
		}
	}
	return n
}

// roomLock serializes this process's reservation changes; the ledger's flock serializes them across processes.
var roomLock sync.Mutex //nolint:gochecknoglobals // the process's one reservation lock (Python's _ROOM_LOCK)

// ledgerRow is one held reservation: the process that holds it (and its start time, so a reused pid is not it), its size,
// the token and whether it counts against the disk floor for every token.
type ledgerRow = runjson.Object

// withLedger runs change on the shared reservation ledger under its lock, then writes it back (room_ledger): the HTTP daemon
// and its MCP children share it. Rows of processes that are gone are dropped. Nothing is written when change fails.
func withLedger(change func(ledger map[string]ledgerRow) error) error {
	dir := conf()
	if err := mkdirAll(dir, 0o700); err != nil {
		return err
	}
	path := filepath.Join(dir, "space-reservations.json")
	lock, err := os.OpenFile(filepath.Join(dir, ".space-reservations.lock"), os.O_CREATE|os.O_RDWR|unix.O_NOFOLLOW, 0o600) // #nosec G304 -- serve's own lock in its configuration folder
	if err != nil {
		return err
	}
	defer lock.Close() //nolint:errcheck // the lock's descriptor; closing it releases the flock
	if flockErr := unix.Flock(int(lock.Fd()), unix.LOCK_EX); flockErr != nil {
		return flockErr
	}
	ledger, err := readLedger(path)
	if err != nil {
		return err
	}
	if err := change(ledger); err != nil {
		return err
	}
	return writeLedger(dir, path, ledger)
}

// readLedger reads the ledger's live rows: none when there is no file, a 507 refusal when it cannot be read.
func readLedger(path string) (map[string]ledgerRow, error) {
	unavailable := refused(507, "space", "the shared disk reservation ledger is unavailable")
	source, err := os.OpenFile(path, os.O_RDONLY|unix.O_NOFOLLOW|unix.O_NONBLOCK, 0) // #nosec G304 -- serve's own ledger
	if errors.Is(err, fs.ErrNotExist) {
		return map[string]ledgerRow{}, nil
	}
	if err != nil {
		return nil, unavailable
	}
	defer source.Close() //nolint:errcheck // read only
	st, err := source.Stat()
	if err != nil || !st.Mode().IsRegular() {
		return nil, unavailable
	}
	data, err := io.ReadAll(io.LimitReader(source, ledgerMax+1))
	if err != nil || len(data) > ledgerMax {
		return nil, unavailable
	}
	v, err := runjson.Decode(data)
	entries, ok := v.(runjson.Object)
	if err != nil || !ok {
		return nil, unavailable
	}
	live := map[string]ledgerRow{}
	for key, item := range entries {
		row, isRow := item.(runjson.Object)
		if !isRow {
			return nil, unavailable
		}
		birth := row["birth"]
		if !runjson.Truthy(birth) {
			continue
		}
		pid, present := row["pid"]
		if !present {
			return nil, unavailable
		}
		if now, alive := processBirth(pid); alive && birth == now {
			live[key] = row
		}
	}
	return live, nil
}

// writeLedger writes the ledger whole to a new private file and renames it into place.
func writeLedger(dir, path string, ledger map[string]ledgerRow) error {
	tmp := filepath.Join(dir, ".space-"+tokenHex(8))
	defer os.Remove(tmp) //nolint:errcheck // gone after the rename; left only by a failure

	out, err := os.OpenFile(tmp, os.O_CREATE|os.O_EXCL|os.O_WRONLY|unix.O_NOFOLLOW, 0o600) // #nosec G304 -- a new file beside serve's own ledger
	if err != nil {
		return err
	}
	if _, err := out.Write(runjson.Encode(ledger)); err != nil {
		_ = out.Close()
		return err
	}
	if err := out.Close(); err != nil {
		return err
	}
	return os.Rename(tmp, path)
}

// processBirth is the start time of process pid (field 22 of /proc/PID/stat), false when pid is not a positive integer or the
// process is gone.
func processBirth(pid any) (string, bool) {
	n, ok := runjson.Int(pid)
	if !ok || n <= 0 {
		return "", false
	}
	data, err := os.ReadFile("/proc/" + strconv.FormatInt(n, 10) + "/stat")
	if err != nil {
		return "", false
	}
	text := string(data)
	at := strings.LastIndex(text, ")")
	if at < 0 {
		return "", false
	}
	fields := strings.Fields(text[at+1:])
	if len(fields) <= 19 {
		return "", false
	}
	return fields[19], true
}

func tokenHex(n int) string {
	b := make([]byte, n)
	_, _ = rand.Read(b) // crypto/rand never fails on Linux
	return hex.EncodeToString(b)
}

// reservation is one request's hold on the token's quota and on the disk above its floor (Python's room).
type reservation struct {
	name, area, key string
	base, n         int64
	floor, upfront  bool
}

// Room reserves n bytes of the token's own quota (and of the disk above its free-space floor) for one request; a 507 refusal
// when they are not there. The reservation ends when release is called (what was written then counts in the area's size).
//   - floor=false only for verbs that write nothing: cleanup works on a full disk, writers do not (review 4 F1).
//   - The area is walked once, when the request starts, outside any lock (review 4 F3).
//   - The reservation also counts against the disk floor for every token while it is held (review 4 F4).
func Room(rec runjson.Object, n int64, floor bool) (release func() error, err error) {
	name, err := TokenID(rec)
	if err != nil {
		return nil, err
	}
	a, err := Area(rec)
	if err != nil {
		return nil, err
	}
	r := &reservation{name: name, area: a, floor: floor, upfront: true, base: areaBytes(a), key: tokenHex(16)}
	if err := r.more(n, true); err != nil {
		return nil, err
	}
	return r.release, nil
}

// more grows the reservation by n bytes.
func (r *reservation) more(n int64, initial bool) error {
	if n <= 0 && (!initial || !r.floor) {
		return nil
	}
	quota, err := areaQuota()
	if err != nil {
		return err
	}
	roomLock.Lock()
	defer roomLock.Unlock()
	err = withLedger(func(ledger map[string]ledgerRow) error {
		var st unix.Statfs_t
		if statErr := unix.Statfs(r.area, &st); statErr != nil {
			return statErr
		}
		var held, reserved int64
		for _, row := range ledger {
			size, sizeErr := rowSize(row)
			if sizeErr != nil {
				return sizeErr
			}
			if r.upfront && runjson.Truthy(row["upfront"]) {
				held += size
			}
			if owner, _ := row["name"].(string); owner == r.name {
				reserved += size
			}
		}
		if r.floor && int64(st.Bavail)*st.Frsize-held-n < minFree { //nolint:gosec // block counts of a real disk fit an int64
			return refused(507, "space", "the box disk is full (below its free-space floor)")
		}
		if r.base+reserved+n > quota {
			return refused(507, "space", "your area quota is full")
		}
		if n != 0 {
			pid := os.Getpid()
			birth, alive := processBirth(pid)
			if !alive {
				return refused(507, "space", "the reservation owner could not be verified")
			}
			ledger[r.key] = ledgerRow{"pid": pid, "birth": birth, "n": r.n + n, "name": r.name, "upfront": r.upfront}
		}
		return nil
	})
	if err != nil {
		return err
	}
	r.n += n
	return nil
}

// rowSize is a ledger row's reserved bytes.
func rowSize(row ledgerRow) (int64, error) {
	if n, ok := runjson.Int(row["n"]); ok {
		return n, nil
	}
	return 0, errors.New("the shared disk reservation ledger holds a row with no size")
}

// release ends the reservation.
func (r *reservation) release() error {
	if r.n == 0 {
		return nil
	}
	roomLock.Lock()
	defer roomLock.Unlock()
	return withLedger(func(ledger map[string]ledgerRow) error {
		delete(ledger, r.key)
		return nil
	})
}

// SourceBytes is what app add and state push copy out of the area (app store, app container): the size of their source, which
// the call reserves (review 4 F1). 0 for any other call, or a source that cannot be read.
func SourceBytes(argv []string) int64 {
	if verb := VerbOf(argv); verb != "app add" && verb != "state push" {
		return 0
	}
	at := slices.IndexFunc(argv[1:], func(x string) bool { return strings.HasPrefix(x, "/") })
	if at < 0 {
		return 0
	}
	src := argv[1+at]
	st, err := os.Stat(src)
	switch {
	case err != nil:
		return 0
	case st.IsDir():
		return areaBytes(src)
	}
	return st.Size()
}

// TokenID is a fixed-length id for a token's names in shared folders (16 hex digits: no name can be a prefix of another's). It
// covers the credential id too: a token made again under the same name does not inherit the old one's app list.
func TokenID(rec runjson.Object) (string, error) {
	if !hasIdentity(rec) {
		return "", refused(403, "permission", "a token needs its name and id")
	}
	sum := sha256.Sum256([]byte(rec["name"].(string) + "\x00" + rec["hash"].(string))) //nolint:forcetypeassert // hasIdentity checked both
	return "t" + hex.EncodeToString(sum[:])[:16], nil
}

// appsLock serializes this process's changes of the tokens' app lists.
var appsLock sync.Mutex //nolint:gochecknoglobals // the process's one app-list lock (Python's _APPS_LOCK)

// appsFile is where the token's live apps are kept: under CONF (the token cannot write there), not in its area (review 4 F2).
func appsFile(rec runjson.Object) (string, error) {
	id, err := TokenID(rec)
	if err != nil {
		return "", err
	}
	d := filepath.Join(conf(), "apps")
	if err := mkdirAll(d, 0o700); err != nil {
		return "", err
	}
	return filepath.Join(d, id+".json"), nil
}

// readApps is the token's live app names; false when the list cannot be read (then the token counts as full).
func readApps(path string) ([]string, bool) {
	data, err := os.ReadFile(path) // #nosec G304 -- the token's app list under serve's own configuration folder
	if errors.Is(err, fs.ErrNotExist) {
		if _, statErr := os.Stat(path); errors.Is(statErr, fs.ErrNotExist) {
			return []string{}, true
		}
	}
	if err != nil || !utf8.Valid(data) {
		return nil, false
	}
	v, err := runjson.Decode(data)
	list, ok := v.([]any)
	if err != nil || !ok {
		return nil, false
	}
	names := make([]string, 0, len(list))
	for _, item := range list {
		s, isText := item.(string)
		if !isText {
			return nil, false
		}
		names = append(names, s)
	}
	return names, true
}

// saveApps writes the token's app list whole and renames it into place, as json.dump writes it.
func saveApps(path string, names []string) error {
	tmp := filepath.Join(filepath.Dir(path), "."+filepath.Base(path)+"."+tokenHex(4))
	out, err := os.OpenFile(tmp, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0o600) // #nosec G304 -- a new file under serve's own folder
	if err != nil {
		return err
	}
	var text bytes.Buffer
	text.WriteByte('[')
	for i, name := range names {
		if i > 0 {
			text.WriteString(", ")
		}
		text.WriteString(asciiJSONString(name))
	}
	text.WriteByte(']')
	if _, err := out.Write(text.Bytes()); err != nil {
		_ = out.Close()
		return err
	}
	if err := out.Close(); err != nil {
		return err
	}
	return os.Rename(tmp, path)
}

// appName is the name an app add / app remove acts on (scoped add needs --name: review 4 F2), without an owner/ prefix; ""
// when there is none.
func appName(argv []string) string {
	n := ""
	if VerbOf(argv) == "app add" {
		for _, x := range argv {
			if value, ok := strings.CutPrefix(x, "--name="); ok {
				n = value
				break
			}
		}
	} else if len(argv) > 2 {
		for _, x := range argv[2:] {
			if !strings.HasPrefix(x, "-") {
				n = x
				break
			}
		}
	}
	if n == "" {
		return ""
	}
	return n[strings.LastIndex(n, "/")+1:]
}

// AddAllowed refuses an add past the token's app count: each add copies the app into the box's app store, outside the area, so
// a token has at most ADD_MAX live apps (review 3 T2 / review 4 F2). A name already listed (a replace) is free.
func AddAllowed(rec runjson.Object, argv []string) error {
	name := appName(argv)
	if name == "" {
		return refused(400, "usage", "add needs --name NAME for this token (the app count is kept by name)")
	}
	limit, err := addMax()
	if err != nil {
		return err
	}
	appsLock.Lock()
	defer appsLock.Unlock()
	path, err := appsFile(rec)
	if err != nil {
		return err
	}
	names, ok := readApps(path)
	if !ok {
		return refused(507, "space", "this token's app list cannot be read: ask the box admin")
	}
	if !slices.Contains(names, name) && int64(len(names)) >= limit {
		return refused(507, "space", fmt.Sprintf("this token has %d apps (the most it may): remove one first", len(names)))
	}
	return nil
}

// NoteApp keeps the token's live app list after a successful add or remove (ok false: the call failed, nothing changes).
func NoteApp(rec runjson.Object, argv []string, ok bool) error {
	if !ok {
		return nil
	}
	name := appName(argv)
	if name == "" {
		return nil
	}
	appsLock.Lock()
	defer appsLock.Unlock()
	path, err := appsFile(rec)
	if err != nil {
		return err
	}
	names, readable := readApps(path)
	if !readable {
		return nil
	}
	switch verb := VerbOf(argv); {
	case verb == "app add" && !slices.Contains(names, name):
		names = append(names, name)
	case verb == "app remove":
		if i := slices.Index(names, name); i >= 0 {
			names = slices.Delete(names, i, i+1)
		}
	}
	return saveApps(path, names)
}

// asciiJSONString is a JSON string as Python's json.dumps writes it (ensure_ascii).
func asciiJSONString(s string) string {
	var out strings.Builder
	out.WriteByte('"')
	for _, r := range s {
		switch {
		case r == '"':
			out.WriteString(`\"`)
		case r == '\\':
			out.WriteString(`\\`)
		case r == '\n':
			out.WriteString(`\n`)
		case r == '\r':
			out.WriteString(`\r`)
		case r == '\t':
			out.WriteString(`\t`)
		case r == '\b':
			out.WriteString(`\b`)
		case r == '\f':
			out.WriteString(`\f`)
		case r < 0x20 || r > 0x7e && r != 0x7f:
			if r > 0xffff {
				r -= 0x10000
				fmt.Fprintf(&out, `\u%04x\u%04x`, 0xd800+(r>>10), 0xdc00+(r&0x3ff))
			} else {
				fmt.Fprintf(&out, `\u%04x`, r)
			}
		default:
			out.WriteRune(r)
		}
	}
	out.WriteByte('"')
	return out.String()
}

// pyRepr is Python's repr of a str (quotes chosen as Python chooses them; printable text kept).
func pyRepr(s string) string {
	quote := byte('\'')
	if strings.Contains(s, "'") && !strings.Contains(s, `"`) {
		quote = '"'
	}
	var out strings.Builder
	out.WriteByte(quote)
	for _, r := range s {
		switch {
		case r == rune(quote) || r == '\\':
			out.WriteByte('\\')
			out.WriteRune(r)
		case r == '\n':
			out.WriteString(`\n`)
		case r == '\r':
			out.WriteString(`\r`)
		case r == '\t':
			out.WriteString(`\t`)
		case r < 0x20 || r == 0x7f:
			fmt.Fprintf(&out, `\x%02x`, r)
		default:
			out.WriteRune(r)
		}
	}
	out.WriteByte(quote)
	return out.String()
}
