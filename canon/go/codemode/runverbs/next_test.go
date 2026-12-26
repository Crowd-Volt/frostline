package runverbs

import (
	"encoding/json"
	"os"
	"strings"
	"testing"

	"frostline/domain/observe"
)

// testAdminFlags are the routes' admin_flags in verbs.json today (frostline_run.admin_only_flags()).
var testAdminFlags = []string{"--from", "--machine-localhost", "--take-over-data", "--variant"} //nolint:gochecknoglobals // a test constant

const frameStep = "frostline down; frostline up APP --variant framestep"

// TestSafeNextAsTestCodemodeNext ports test_codemode_next.py's SafeNext cases.
func TestSafeNextAsTestCodemodeNext(t *testing.T) {
	dirty := "\x1b[31mrun frostline status\x1b[0m\u202e\u2066 now\x00\x07\u2028done\n  twice"
	if got, ok := safeNext(dirty, false, testAdminFlags); !ok || got != "[31mrun frostline status[0m now done twice" {
		t.Errorf("control and BiDi characters: %q %v", got, ok)
	}
	if got, ok := safeNext("frostline "+strings.Repeat("a", 500), false, testAdminFlags); ok {
		t.Errorf("a hint that is too long is not dropped: %d", len(got))
	}
	for _, hint := range []string{
		"chmod -R a+rX /home/user/.cache/x",
		"cp -r /var/tmp/x /tmp/y && frostline test x",
		"frostline report --out ~/bundles",
		"frostline app add ../app.app",
		"frostline app add --from=/opt/frostline/x",
		"frostline app add 'C:/x' (/etc/passwd)",
	} {
		if got, ok := safeNext(hint, false, testAdminFlags); ok {
			t.Errorf("a host path survived: %q -> %q", hint, got)
		}
	}
	for _, hint := range []string{
		"frostline look (the visible labels), or wait LABEL --timeout 10",
		"frostline down; frostline up APP --variant framestep",
		"frostline wait --still, then repeat the call",
	} {
		if got, ok := safeNext(hint, false, testAdminFlags); !ok || got != hint {
			t.Errorf("an ordinary hint changed: %q -> %q %v", hint, got, ok)
		}
	}
	if got, ok := safeNext(frameStep, false, testAdminFlags); !ok || got != frameStep {
		t.Errorf("the admin sees its hint: %q %v", got, ok)
	}
	if _, ok := safeNext(frameStep, true, testAdminFlags); ok {
		t.Error("a member sees an admin-only hint")
	}
	if _, ok := safeNext("sudo apt install clang-19", true, testAdminFlags); ok {
		t.Error("a member sees sudo")
	}
	if got, ok := safeNext("frostline look --only buttons", true, testAdminFlags); !ok || got != "frostline look --only buttons" {
		t.Errorf("a member's own hint: %q %v", got, ok)
	}
	for _, hint := range []string{
		"frostline up APP --variant=framestep",
		"frostline up APP --from=other",
		"frostline up APP (--variant framestep)",
		"frostline down; frostline up APP --take-over-data.",
		"frostline up APP '--variant' framestep",
		`frostline up APP "--variant=framestep"`,
		"frostline up APP `--variant` framestep",
		"frostline up APP \uff0d\uff0dvariant framestep", // full-width hyphens
		"run SUDO apt install x",
		"run Sudo, then retry",
	} {
		if _, ok := safeNext(hint, true, testAdminFlags); ok {
			t.Errorf("a member sees an admin option: %q", hint)
		}
		if _, ok := safeNext(hint, false, testAdminFlags); !ok {
			t.Errorf("the admin lost its hint: %q", hint)
		}
	}
	for _, hint := range []string{
		"frostline look --only buttons --fromage",
		"frostline up APP --variants",
		"frostline up APP --variant-info",
		"frostline pseudo-sudoku --help",
		"frostline wait X --timeout 10",
	} {
		if got, ok := safeNext(hint, true, testAdminFlags); !ok || got != hint {
			t.Errorf("not an admin option: %q -> %q %v", hint, got, ok)
		}
	}
	for _, value := range []any{nil, json.Number("7"), []any{"x"}, map[string]any{"a": json.Number("1")}, "", "   ", "\x1b\x07"} {
		if got, ok := safeNext(value, false, testAdminFlags); ok {
			t.Errorf("%v is not text: %q", value, got)
		}
	}
}

// TestSafeNextAsPython holds answers of the real frostline_run.safe_next (Python 3.12.3), for the admin and for a member. Python gave a hint
// back in its plain form (NFKC) and cut at 200 characters; here what is kept keeps its letters, and a long one is kept whole or not at all.
func TestSafeNextAsPython(t *testing.T) {
	for _, tc := range []struct {
		hint, admin, member string
		adminOK, memberOK   bool
	}{
		{"frostline up APP \uff0d\uff0dvariant framestep", "frostline up APP \uff0d\uff0dvariant framestep", "", true, false},
		{"frostline up APP \uff0d\uff0dfrom x", "frostline up APP \uff0d\uff0dfrom x", "", true, false},
		{"run \u017fudo apt install", "run \u017fudo apt install", "", true, false},
		{"run \u017fUDO", "run \u017fUDO", "", true, false},
		{"\u202eevil\u202c frostline look", "evil frostline look", "evil frostline look", true, true},
		{"a\u2028b\u2029c\u0085d\u00a0e\u3000f\u1680g", "a b c d e f g", "a b c d e f g", true, true},
		{"\ufb01le \ufb03x \u2460 \u00bd \u2126 \u212b \u1e9b\u0323", "\ufb01le \ufb03x \u2460 \u00bd \u2126 \u212b \u1e9b\u0323", "\ufb01le \ufb03x \u2460 \u00bd \u2126 \u212b \u1e9b\u0323", true, true},
		{"e\u0301 a\u0308\u0304 \u1100\u1161\u11a8 \uac00\u11a8", "e\u0301 a\u0308\u0304 \u1100\u1161\u11a8 \uac00\u11a8", "e\u0301 a\u0308\u0304 \u1100\u1161\u11a8 \uac00\u11a8", true, true},
		{"x\u200by\u200dz\ufeffw", "xyzw", "xyzw", true, true},
		{"frostline up --variant\u00e9 x", "frostline up --variant\u00e9 x", "frostline up --variant\u00e9 x", true, true},
		{"frostline up --variant_x", "frostline up --variant_x", "frostline up --variant_x", true, true},
		{"frostline up x--variant", "frostline up x--variant", "frostline up x--variant", true, true},
		{"frostline up \u00e9--variant", "frostline up \u00e9--variant", "frostline up \u00e9--variant", true, true},
		{"frostline up (--from)", "frostline up (--from)", "", true, false},
		{"pseudo sudo-x", "pseudo sudo-x", "pseudo sudo-x", true, true},
		{"sudo_", "sudo_", "sudo_", true, true},
		{"\u0661sudo", "\u0661sudo", "\u0661sudo", true, true},
		{"./x run", "", "", false, false},
		{"see ~/x", "", "", false, false},
		{"a=/etc", "", "", false, false},
		{"\uff0fhome\uff0fx\uff0f", "", "", false, false},
		{"frostline look \u2025 next", "frostline look \u2025 next", "frostline look \u2025 next", true, true},
		{strings.Repeat("\u2026", 400), strings.Repeat("\u2026", 400), strings.Repeat("\u2026", 400), true, true},
		{strings.Repeat("\u2026", 401), "", "", false, false},
		{strings.Repeat("\u00e9", 250), strings.Repeat("\u00e9", 250), strings.Repeat("\u00e9", 250), true, true},
		{"ok \U0001f600 \U000e0001tag", "ok \U0001f600 tag", "ok \U0001f600 tag", true, true},
		{"unassigned \u0378 \U000f0000 end", "unassigned end", "unassigned end", true, true},
		{"\u0009  lead and trail  \u000a", "lead and trail", "lead and trail", true, true},
		{"frostline up APP --take-over-data.", "frostline up APP --take-over-data.", "", true, false},
		{"frostline up APP --take-over-data-x", "frostline up APP --take-over-data-x", "frostline up APP --take-over-data-x", true, true},
		{"mix \u212asudo K", "mix \u212asudo K", "mix \u212asudo K", true, true},
		{"\u2163 \u3392 \u33a1", "\u2163 \u3392 \u33a1", "\u2163 \u3392 \u33a1", true, true},
	} {
		if got, ok := safeNext(tc.hint, false, testAdminFlags); got != tc.admin || ok != tc.adminOK {
			t.Errorf("admin %q: %q %v, Python %q %v", tc.hint, got, ok, tc.admin, tc.adminOK)
		}
		if got, ok := safeNext(tc.hint, true, testAdminFlags); got != tc.member || ok != tc.memberOK {
			t.Errorf("member %q: %q %v, Python %q %v", tc.hint, got, ok, tc.member, tc.memberOK)
		}
	}
}

// A script gets the command a person gets: the label in it is written for a shell before, and no letter of it changes after.
func TestSafeNextKeepsTheWordOfALabel(t *testing.T) {
	for _, label := range []string{"Loading\u2026", "Gr\u00f6\u00dfe", "Don\u2019t Allow", "\uff21\uff22 \uff07x\uff07", "\u2460 it's", "two\nlines"} {
		call := "frostline wait " + observe.ShellQuote(label) + " --gone"
		if got, ok := safeNext(call, true, testAdminFlags); !ok || got != call {
			t.Errorf("%q: %q %v, want %q", label, got, ok, call)
		}
	}
}

func TestNamesAdminFlagTriesEveryOccurrence(t *testing.T) {
	for _, tc := range []struct {
		text string
		want bool
	}{
		{"--variants then --variant", true},
		{"x--variant --variant-y", false},
		{"--variant", true},
		{"(--from)", true},
		{"--from_x --frommage", false},
	} {
		if got := namesAdminFlag(tc.text, testAdminFlags); got != tc.want {
			t.Errorf("%q: %v, want %v", tc.text, got, tc.want)
		}
	}
}

// nfkcOracle is testdata/nfkc_oracle.json: Python's NFKC of each string, and the code point ranges Python counts as \w, as
// white space and as the categories safe_next removes.
type nfkcOracle struct {
	NFKC    [][2]string `json:"nfkc"`
	Word    [][2]rune   `json:"word"`
	Space   [][2]rune   `json:"space"`
	Removed [][2]rune   `json:"removed"`
}

func readNFKCOracle(t *testing.T) nfkcOracle {
	t.Helper()
	data, err := os.ReadFile("testdata/nfkc_oracle.json")
	if err != nil {
		t.Fatal(err)
	}
	var oracle nfkcOracle
	if err := json.Unmarshal(data, &oracle); err != nil {
		t.Fatal(err)
	}
	return oracle
}

func TestNFKCAsPython(t *testing.T) {
	oracle := readNFKCOracle(t)
	if len(oracle.NFKC) < 4000 {
		t.Fatalf("the oracle holds %d strings", len(oracle.NFKC))
	}
	bad := 0
	for _, row := range oracle.NFKC {
		if got := nfkc(row[0]); got != row[1] {
			if bad++; bad <= 20 {
				t.Errorf("nfkc(%+q) = %+q, Python %+q", row[0], got, row[1])
			}
		}
	}
	if bad > 0 {
		t.Errorf("%d of %d strings differ", bad, len(oracle.NFKC))
	}
}

// TestNFKCCharacterClassesAsPython checks \w, white space and the removed categories on every code point.
func TestNFKCCharacterClassesAsPython(t *testing.T) {
	oracle := readNFKCOracle(t)
	for _, check := range []struct {
		is     func(rune) bool
		name   string
		ranges [][2]rune
	}{
		{nextWordRune, "\\w", oracle.Word},
		{nextSpaceRune, "isspace", oracle.Space},
		{removedCategory, "removed category", oracle.Removed},
	} {
		inside := make(map[rune]bool)
		for _, span := range check.ranges {
			for r := span[0]; r <= span[1]; r++ {
				inside[r] = true
			}
		}
		bad := 0
		for r := rune(0); r <= 0x10FFFF; r++ {
			if r >= 0xD800 && r <= 0xDFFF {
				continue // no Go string holds a surrogate
			}
			if check.is(r) != inside[r] {
				if bad++; bad <= 10 {
					t.Errorf("%s(%U) = %v, Python %v", check.name, r, check.is(r), inside[r])
				}
			}
		}
		if bad > 0 {
			t.Errorf("%s differs on %d code points", check.name, bad)
		}
	}
}
