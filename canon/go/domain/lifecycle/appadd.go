package lifecycle

import (
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"path"
	"regexp"
	"strconv"
	"strings"
	"unicode/utf8"
)

// The rules of `frostline add` that need no host: what a registry name may be, whose an app is, and the fingerprints the
// registry keeps beside a copy. They are frostline_users.app_name_error / namespaced / app_check and frostline_human's
// check_archive_entry, _tree_rows and _digest, kept byte for byte where an older record is compared with a new one.

// The archive limits of one app (frostline_human.APP_ARCHIVE_*).
const (
	AppArchiveBytes         = int64(4) << 30
	AppArchiveEntries       = 50000
	AppArchiveDepth         = 48
	AppArchiveMetadataBytes = int64(64) << 20
)

const (
	memberNameLimit = 64
	appAliasLimit   = 200
	appAliasBytes   = 255 - len(".source.json.") - 10
)

var ownerName = regexp.MustCompile(`^[A-Za-z0-9_][A-Za-z0-9._-]{0,63}$`)

// AppNameError is why name cannot be a registry name, "" when it can (frostline_users.app_name_error: an alias, or MEMBER/ALIAS).
func AppNameError(name string) string {
	parts := strings.Split(name, "/")
	if len(parts) > 2 {
		return "--name takes an app alias or MEMBER/ALIAS"
	}
	if len(parts) == 2 {
		if n := utf8.RuneCountInString(parts[0]); n > memberNameLimit {
			return fmt.Sprintf("member name allows at most %d characters (got %d)", memberNameLimit, n)
		}
		if !ownerName.MatchString(parts[0]) {
			return fmt.Sprintf("member name must match %s", "[A-Za-z0-9_][A-Za-z0-9._-]{0,63}")
		}
	}
	alias := parts[len(parts)-1]
	if n := utf8.RuneCountInString(alias); n > appAliasLimit {
		return fmt.Sprintf("app alias allows at most %d characters (got %d)", appAliasLimit, n)
	}
	if n := len(alias); n > appAliasBytes {
		return fmt.Sprintf("app alias allows at most %d filename bytes (got %d)", appAliasBytes, n)
	}
	if alias == "" || strings.HasPrefix(alias, ".") || strings.ContainsRune(alias, 0) {
		return "app alias must be nonempty and cannot start with a dot or contain a NUL"
	}
	return ""
}

// NamespacedApp is the name `add` files an app under: USER/NAME on a team box (unless --shared or a name with its own
// owner/); a box with no account is the name itself.
func NamespacedApp(name, user string, shared bool) string {
	if user == "" || shared || strings.Contains(name, "/") {
		return name
	}
	return user + "/" + name
}

// InstalledApp is an app already in the registry, as the ownership rule sees it.
type InstalledApp struct {
	// Owner is its namespace folder, else the account that added it as shared, else "".
	Owner string
	// Stem is the .app folder's name without the suffix.
	Stem string
	// Namespaced is true for an app under apps/OWNER/, false for one at the top of the registry.
	Namespaced bool
}

// AppRefusal is a refusal of the registry rules: the message and what to do next.
type AppRefusal struct{ Message, Next string }

// CheckAppOwner is frostline_users.app_check: nil when user may replace or remove the app (verb is "add" or "remove"), else
// why not. user "" is a box with no accounts: nobody is refused. admin says whether user is an administrator, force that the
// call carries --force.
func CheckAppOwner(app InstalledApp, user string, admin, force bool, verb string) *AppRefusal {
	if user == "" || app.Owner == user || (admin && force) {
		return nil
	}
	name := app.Stem
	if app.Owner != "" && app.Namespaced {
		name = app.Owner + "/" + app.Stem
	}
	who := "a shared app added before multi-user mode belongs to the admins"
	if app.Owner != "" {
		who = "it belongs to " + app.Owner
	}
	var next string
	switch {
	case admin:
		next = fmt.Sprintf("frostline %s %s --force   (you are an admin)", verb, name)
	case verb == "add":
		next = fmt.Sprintf("frostline add PATH --name %s   (your own copy, %s/%s)", app.Stem, user, app.Stem)
	default:
		next = fmt.Sprintf("frostline apps   (yours are listed as %s/NAME)", user)
	}
	needs := " or an admin with --force"
	if admin {
		needs = " (or --force)"
	}
	return &AppRefusal{Message: fmt.Sprintf("%s is not yours (%s): %s needs its owner%s", name, who, verb, needs), Next: next}
}

// ArchiveEntryError is frostline_human.check_archive_entry: why an entry of an app archive is refused, "" when it is not.
func ArchiveEntryError(name string, entries int, size int64) string {
	parts := strings.Split(name, "/")
	if path.IsAbs(name) || len(parts) > AppArchiveDepth {
		return "The archive has an unsafe path: " + name
	}
	for _, p := range parts {
		if p == ".." {
			return "The archive has an unsafe path: " + name
		}
	}
	if entries > AppArchiveEntries {
		return fmt.Sprintf("The app exceeds the archive entry limit (%d)", AppArchiveEntries)
	}
	if size > AppArchiveBytes {
		return fmt.Sprintf("The app exceeds the expanded byte limit (%d bytes)", AppArchiveBytes)
	}
	return ""
}

// TreeRow is one entry of an .app tree as `add` records it: its path, size, mtime, mode and link target (Link is nil unless
// the entry is a symlink). A directory has size, mtime and mode 0; mode is 0 unless the entry is a regular file.
type TreeRow struct {
	Link    *string
	Path    string
	Size    int64
	MtimeNS int64
	Mode    uint32
}

// TreeDigest is frostline_human._digest of the rows: sha256 of Python's json.dumps(rows, separators=(',', ':')), first 32
// hex digits. A source signature digests [name, rows] instead (SourceTreeSig).
func TreeDigest(rows []TreeRow) string { return digest(pyRows(rows)) }

// SourceTreeSig is frostline_human.source_sig of an .app folder: "tree:" and the digest of [folder name, rows].
func SourceTreeSig(name string, rows []TreeRow) string {
	return "tree:" + digest(`[`+pyString([]byte(name))+`,`+pyRows(rows)+`]`)
}

func digest(doc string) string {
	sum := sha256.Sum256([]byte(doc))
	return hex.EncodeToString(sum[:])[:32]
}

func pyRows(rows []TreeRow) string {
	var b strings.Builder
	b.WriteByte('[')
	for i := range rows {
		if i > 0 {
			b.WriteByte(',')
		}
		r := &rows[i]
		b.WriteByte('[')
		b.WriteString(pyString([]byte(r.Path)))
		b.WriteString("," + strconv.FormatInt(r.Size, 10) + "," + strconv.FormatInt(r.MtimeNS, 10) + "," + strconv.FormatUint(uint64(r.Mode), 10) + ",")
		if r.Link == nil {
			b.WriteString("null")
		} else {
			b.WriteString(pyString([]byte(*r.Link)))
		}
		b.WriteByte(']')
	}
	b.WriteByte(']')
	return b.String()
}

// pyString is json.dumps of a str read from a file name: ensure_ascii, and a byte that is not UTF-8 becomes the lone
// surrogate U+DC00+byte that Python's surrogateescape makes of it.
func pyString(s []byte) string {
	var b strings.Builder
	b.WriteByte('"')
	for len(s) > 0 {
		r, n := utf8.DecodeRune(s)
		if r == utf8.RuneError && n <= 1 {
			fmt.Fprintf(&b, `\u%04x`, 0xdc00+int(s[0]))
			s = s[1:]
			continue
		}
		s = s[n:]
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
		case r < 0x20 || (r > 0x7e && r < 0x10000):
			fmt.Fprintf(&b, `\u%04x`, r)
		case r >= 0x10000:
			r -= 0x10000
			fmt.Fprintf(&b, `\u%04x\u%04x`, 0xd800+(r>>10), 0xdc00+(r&0x3ff))
		default:
			b.WriteRune(r)
		}
	}
	b.WriteByte('"')
	return b.String()
}

// AppInfo is an app bundle's Info.plist as the registry shows it (frostline_human.app_info). Platforms is nil when the plist
// names none.
type AppInfo struct {
	BundleID   *string
	Version    *string
	Executable *string
	Name       string
	Path       string
	Display    string
	Platforms  []string
}
