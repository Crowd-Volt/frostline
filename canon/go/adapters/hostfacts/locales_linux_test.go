package hostfacts

import (
	"encoding/binary"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"
	"testing"

	"frostline/domain/status"
)

// The marks status picks for a caller's locale are the ones Python's CLI prints with on this host: its stderr
// encoding under `python3 -I` with only that locale set.
func TestMarksForMatchPythonOnThisHost(t *testing.T) {
	if _, err := exec.LookPath("python3"); err != nil {
		t.Skip("no python3")
	}
	l := NewLocales()
	for _, loc := range []string{"", "C", "POSIX", "C.UTF-8", "C.utf8", "en_US.UTF-8", "en_US.utf8", "en_US", "en_US.ISO-8859-1",
		"en_US.ISO-8859-15", "en_US.iso885915", "en_US.ISO-8859-15@euro", "fr_FR.ISO-8859-15", "de_DE", "xx_YY",
		"en_US.latin1", "en", "en.ISO-8859-1", "fr_FR@euro", "fr_FR.ISO-8859-15@euro", "de_DE.latin1",
		"de_DE.UTF-8@euro", "en_US.ascii", "C.UTF-8@x"} {
		cmd := exec.CommandContext(t.Context(), "python3", "-I", "-c", "import sys;print(sys.stderr.encoding)")
		cmd.Env = []string{"PATH=/usr/bin:/bin", "LANG=" + loc}
		out, err := cmd.Output()
		if err != nil {
			t.Fatalf("%q: %v", loc, err)
		}
		enc := strings.ReplaceAll(strings.ToLower(strings.TrimSpace(string(out))), "-", "")
		want := status.ASCIIMarks
		if enc == "utf8" || enc == "utf8mb4" {
			want = status.UnicodeMarks
		}
		if got := status.MarksFor(loc, l.Installed); got != want {
			t.Errorf("%q: python %s, go %+v", loc, enc, got)
		}
	}
}

// A glibc locale archive's names are read from its name table, not found as bytes anywhere in it: an archive built by
// localedef holds exactly its two locales, and other names are not installed however its bytes look.
func TestLocaleArchiveNames(t *testing.T) {
	if _, err := exec.LookPath("localedef"); err != nil {
		t.Skip("no localedef")
	}
	prefix := t.TempDir()
	root := filepath.Join(prefix, "usr", "lib", "locale")
	if err := os.MkdirAll(root, 0o700); err != nil {
		t.Fatal(err)
	}
	for _, args := range [][]string{{"-i", "en_US", "-f", "UTF-8", "en_US.UTF-8"}, {"-i", "de_DE", "-f", "ISO-8859-1", "de_DE.ISO-8859-1"}} {
		cmd := exec.CommandContext(t.Context(), "localedef", append([]string{"--prefix=" + prefix}, args...)...) //nolint:gosec // fixed arguments, a test folder
		if out, err := cmd.CombinedOutput(); err != nil {
			t.Skipf("localedef: %v %s", err, out)
		}
	}
	data, err := os.ReadFile(filepath.Join(root, "locale-archive")) //nolint:gosec // the test's own archive
	if err != nil {
		t.Fatal(err)
	}
	if got := archiveNames(data); len(got) != 2 || !got["en_US.utf8"] || !got["de_DE.iso88591"] {
		t.Fatalf("%v", got)
	}
	l := &Locales{root: root, codesets: map[string]string{}}
	for name, want := range map[string]bool{"de_DE.ISO-8859-1": true, "de_DE.iso88591": true, "en_US.UTF-8": true, "de_DE": false,
		"xx_YY": false, "en": false, "C": false} {
		if got := l.Installed(name); got != want {
			t.Errorf("%q: %v", name, got)
		}
	}
}

// Damaged or hostile archive bytes give no names and no panic.
func TestLocaleArchiveDamaged(t *testing.T) {
	header := make([]byte, 56)
	binary.NativeEndian.PutUint32(header, 0xde020109)
	for _, data := range [][]byte{nil, []byte("not an archive"), header,
		func() []byte {
			b := slices.Clone(header)
			binary.NativeEndian.PutUint32(b[8:], 1<<31)  // table past the end
			binary.NativeEndian.PutUint32(b[16:], 1<<30) // entries past any size
			return b
		}(),
		func() []byte {
			b := append(slices.Clone(header), make([]byte, 24)...)
			binary.NativeEndian.PutUint32(b[8:], 56)
			binary.NativeEndian.PutUint32(b[16:], 2)
			binary.NativeEndian.PutUint32(b[56+4:], 1<<30) // a name past the end
			binary.NativeEndian.PutUint32(b[56+8:], 1)
			return b
		}()} {
		if got := archiveNames(data); len(got) != 0 {
			t.Errorf("%q: %v", data, got)
		}
	}
}

// A name of only a codeset or a modifier has no folder of its own: it never stands for the locale folder itself.
func TestLocaleNamesNeverTheFolderItself(t *testing.T) {
	root := t.TempDir()
	if err := os.WriteFile(filepath.Join(root, "LC_CTYPE"), []byte("ISO-8859-1\x00"), 0o600); err != nil {
		t.Fatal(err)
	}
	l := &Locales{root: root, codesets: map[string]string{}}
	for _, name := range []string{"@x", ".x", ".ISO-8859-1", "..", ".", "..@x"} {
		if l.Installed(name) {
			t.Errorf("%q counted as installed", name)
		}
	}
}
