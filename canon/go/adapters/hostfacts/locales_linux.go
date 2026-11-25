package hostfacts

import (
	"bytes"
	"encoding/binary"
	"io"
	"os"
	"path/filepath"
	"strings"
	"sync"

	"frostline/domain/status"
)

const (
	localeArchiveLimit = 64 << 20
	localeCtypeLimit   = 4 << 20
)

// Locales says which locales the host has installed, as glibc's setlocale finds them: a compiled folder under
// /usr/lib/locale, or a name in its locale-archive (read once, at most 64 MiB). Python's CLI prints ASCII marks for an
// installed locale whose codeset is not UTF-8 (status.MarksFor).
type Locales struct {
	codesets map[string]string // a compiled locale's own codeset (normalized), by folder
	archived map[string]bool   // the names in the locale archive
	root     string
	mu       sync.Mutex
	once     sync.Once
}

// NewLocales reads the host's own locale folder.
func NewLocales() *Locales { return &Locales{root: "/usr/lib/locale", codesets: map[string]string{}} }

// Installed says whether a locale name resolves to an installed locale: the name as given, or with glibc's normalized
// codeset (en_US.ISO-8859-1 is installed as en_US.iso88591).
func (l *Locales) Installed(name string) bool {
	// a caller's locale name: one path element under the locale folder, never a way out of it
	if l == nil || name == "" || len(name) > 255 || strings.ContainsAny(name, "/\x00") || name == "." || name == ".." {
		return false
	}
	l.once.Do(l.load)
	_, codeset, hasCodeset := strings.Cut(strings.SplitN(name, "@", 2)[0], ".")
	want := canonicalCodeset(codeset)
	for _, n := range localeNames(name) {
		if n == "" || n == "." || n == ".." { // a name of only a codeset or modifier: no folder of its own
			continue
		}
		_, kept, keeps := strings.Cut(strings.SplitN(n, "@", 2)[0], ".")
		exact := !hasCodeset || keeps && canonicalCodeset(kept) == want
		if st, err := os.Stat(filepath.Join(l.root, n, "LC_CTYPE")); err == nil && st.Mode().IsRegular() {
			// a name without the asked codeset stands in only when its own codeset is the one asked for (glibc)
			if exact || l.codeset(n) == want {
				return true
			}
		}
		if exact && l.archived[n] {
			return true
		}
	}
	return false
}

// codeset is a compiled locale's own codeset, normalized: the one in its LC_CTYPE that names a codeset.
func (l *Locales) codeset(n string) string {
	l.mu.Lock()
	defer l.mu.Unlock()
	if c, ok := l.codesets[n]; ok {
		return c
	}
	c := ""
	if f, err := os.Open(filepath.Join(l.root, n, "LC_CTYPE")); err == nil { //nolint:gosec // one checked name under the locale folder
		data, _ := io.ReadAll(io.LimitReader(f, localeCtypeLimit))
		_ = f.Close()
		for field := range bytes.SplitSeq(data, []byte{0}) {
			if s := string(field); len(s) >= 3 && len(s) <= 32 && codesetName(s) {
				c = canonicalCodeset(s)
				break
			}
		}
	}
	l.codesets[n] = c
	return c
}

// codesetName says whether a string is a codeset's name (ISO-8859-1, UTF-8, KOI8-R, ANSI_X3.4-1968, EUC-JP, ...).
func codesetName(s string) bool {
	for _, p := range []string{"ISO-", "ISO_", "UTF-", "KOI8-", "ANSI_X3.4", "EUC-", "CP", "BIG5", "GB", "TIS-", "ARMSCII",
		"GEORGIAN-", "TCVN", "VISCII", "SHIFT_JIS", "PT154", "RK1048"} {
		if strings.HasPrefix(s, p) {
			return true
		}
	}
	return false
}

func (l *Locales) load() {
	f, err := os.Open(filepath.Join(l.root, "locale-archive"))
	if err != nil {
		return
	}
	defer func() { _ = f.Close() }()
	data, err := io.ReadAll(io.LimitReader(f, localeArchiveLimit))
	if err == nil {
		l.archived = archiveNames(data)
	}
}

// localeNames are the names glibc's setlocale looks a locale up by (_nl_make_l10nflist): language[_territory]
// [.codeset][@modifier], with the codeset as given and normalized, and each optional part left out in turn.
func localeNames(name string) []string {
	base, mod, hasMod := strings.Cut(name, "@")
	base, codeset, hasCodeset := strings.Cut(base, ".")
	lang, terr, hasTerr := strings.Cut(base, "_")
	terrs, codesets, mods := []string{""}, []string{""}, []string{""}
	if hasTerr {
		terrs = append(terrs, "_"+terr)
	}
	if hasCodeset {
		codesets = append(codesets, "."+codeset, "."+status.NormalizeCodeset(codeset))
	}
	if hasMod {
		mods = append(mods, "@"+mod)
	}
	seen := map[string]bool{}
	var out []string
	for _, t := range terrs {
		for _, c := range codesets {
			for _, m := range mods {
				if n := lang + t + c + m; !seen[n] {
					seen[n] = true
					out = append(out, n)
				}
			}
		}
	}
	return out
}

// archiveNames are the locale names a glibc locale-archive holds: its name hash table's used entries (struct
// locarhead and struct namehashent), each a NUL-terminated name. A file that is not one gives none.
func archiveNames(data []byte) map[string]bool {
	const magic, header, entry = 0xde020109, 56, 12
	u32 := func(at int) uint32 { return binary.NativeEndian.Uint32(data[at : at+4]) }
	out := map[string]bool{}
	if len(data) < header || u32(0) != magic {
		return out
	}
	table, size := int(u32(8)), int(u32(16))
	if table < 0 || size < 0 || size > len(data)/entry || table > len(data)-size*entry {
		return out
	}
	for i := range size {
		e := table + i*entry
		name, record := int(u32(e+4)), u32(e+8)
		if record == 0 || name <= 0 || name >= len(data) {
			continue
		}
		end := bytes.IndexByte(data[name:], 0)
		if end <= 0 || end > 255 {
			continue
		}
		out[string(data[name:name+end])] = true
	}
	return out
}

// canonicalCodeset is a codeset normalized and its common gconv aliases folded (glibc compares a locale's codeset with
// the asked one through them: en_US.latin1 is en_US's ISO-8859-1).
func canonicalCodeset(c string) string {
	n := status.NormalizeCodeset(c)
	switch n {
	case "latin1", "l1", "iso885911987":
		return "iso88591"
	case "latin2", "l2":
		return "iso88592"
	case "latin3", "l3":
		return "iso88593"
	case "latin4", "l4":
		return "iso88594"
	case "latin5", "l5":
		return "iso88599"
	case "latin6", "l6":
		return "iso885910"
	case "latin7", "l7":
		return "iso885913"
	case "latin8", "l8":
		return "iso885914"
	case "latin9", "l9", "latin0":
		return "iso885915"
	case "latin10", "l10":
		return "iso885916"
	case "ascii", "usascii", "us", "iso646us", "ansix341986":
		return "ansix341968"
	}
	return n
}
