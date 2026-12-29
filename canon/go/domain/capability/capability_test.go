package capability

import (
	"errors"
	"regexp"
	"slices"
	"strings"
	"testing"

	"frostline/domain/nextstep"
)

// The catalog is sorted (find is a binary search), its names are lowercase words joined by '-', and every entry says what is
// missing or why when it is not supported.
func TestCatalogShape(t *testing.T) {
	name := regexp.MustCompile(`^[a-z0-9]+(-[a-z0-9]+)*$`)
	if !slices.IsSortedFunc(catalog, func(a, b Capability) int { return strings.Compare(a.Name, b.Name) }) {
		t.Fatal("the catalog is not sorted by name: find would miss entries")
	}
	for i := range catalog {
		c := &catalog[i]
		if i > 0 && catalog[i-1].Name == c.Name {
			t.Errorf("%s is listed twice", c.Name)
		}
		if !name.MatchString(c.Name) || c.Title == "" {
			t.Errorf("%q: a name is lowercase words joined by '-', with a title", c.Name)
		}
		switch c.Status {
		case Supported:
		case Partial, Unsupported:
			if c.Detail == "" {
				t.Errorf("%s is %s without saying what is missing or why", c.Name, c.Status)
			}
		default:
			t.Errorf("%s: unknown status %q", c.Name, c.Status)
		}
		if c.NoVerb != "" && c.Status != Unsupported {
			t.Errorf("%s waits for the command %q but is %s", c.Name, c.NoVerb, c.Status)
		}
		if c.Fact != "" && c.Fact != FactXCTest && c.Fact != FactShaderTools {
			t.Errorf("%s needs the unknown box fact %q", c.Name, c.Fact)
		}
	}
}

func TestParse(t *testing.T) {
	got, err := Parse(" Push, keychain,push ,,maps")
	if err != nil || !slices.Equal(got, []string{"push", "keychain", "maps"}) {
		t.Fatalf("Parse = %v, %v", got, err)
	}
	_, err = Parse("push,nfc,hologram")
	var unknown *UnknownError
	if !errors.As(err, &unknown) || !slices.Equal(unknown.Names, []string{"nfc", "hologram"}) {
		t.Fatalf("unknown names: %v", err)
	}
	if msg := err.Error(); !strings.Contains(msg, "unknown capability nfc, hologram") || !strings.Contains(msg, "known: audio, ") ||
		!strings.Contains(msg, ", xctest") {
		t.Fatalf("the error does not list the known names: %s", msg)
	}
	if _, err := Parse(" , "); err == nil || !strings.Contains(err.Error(), "known: audio") {
		t.Fatalf("an empty list: %v", err)
	}
}

func TestCheck(t *testing.T) {
	box := Box{FactXCTest: {Known: true, OK: true}, FactShaderTools: {Known: true, Saw: "clang-19 is not installed", Step: nextstep.Program("sudo", "apt", "install", "clang-19")}}
	rep := Check([]string{"keychain", "metal", "background-tasks", "metal-runtime-shaders", "xctest"}, Launch{}, box)
	want := map[string]Status{"keychain": Supported, "metal": Partial, "background-tasks": Unsupported, "metal-runtime-shaders": Unsupported, "xctest": Supported}
	for _, r := range rep.Results {
		if r.Status != want[r.Name] {
			t.Errorf("%s: %s, want %s", r.Name, r.Status, want[r.Name])
		}
	}
	if rep.OK || !slices.Equal(rep.Unsupported, []string{"background-tasks", "metal-runtime-shaders"}) {
		t.Fatalf("report: ok %v, unsupported %v", rep.OK, rep.Unsupported)
	}
	if r := rep.Results[3]; r.Detail != "clang-19 is not installed" || r.Next != "sudo apt install clang-19" {
		t.Fatalf("a box fact that fails says what the box saw and the fix: %+v", r)
	}

	off := Check([]string{"live-activities", "keychain"}, Launch{Variant: []string{"noliveact", "lean"}}, nil)
	if off.OK || off.Results[0].Status != Unsupported || !strings.Contains(off.Results[0].Detail, "--variant noliveact") ||
		off.Results[1].Status != Supported {
		t.Fatalf("a variant token switches its capability off, and only it: %+v", off)
	}
	behind := []string{"calendar", "calls", "game-center", "health", "secure-enclave", "sign-in", "storekit", "translation"}
	if none := Check(append(behind, "contacts"), Launch{Variant: []string{"noappsvc"}}, nil); !slices.Equal(none.Unsupported, behind) {
		t.Fatalf("noappsvc switches off what the app services answer, and only it: %v", none.Unsupported)
	}
	replayed := Check([]string{"webkit"}, Launch{Recipe: []string{"nowebkit"}}, nil)
	if r := replayed.Results[0]; r.Status != Unsupported || !strings.Contains(r.Detail, "saved variant") || !strings.Contains(r.Hint, "--no-recipe") {
		t.Fatalf("a token the saved recipe replays switches it off too, and says how to launch without it: %+v", r)
	}

	unknown := Check([]string{"xctest"}, Launch{}, Box{FactXCTest: {Saw: "machine.json is unreadable"}})
	if !unknown.OK || unknown.Results[0].Status != Partial || !strings.Contains(unknown.Results[0].Detail, "machine.json is unreadable") {
		t.Fatalf("a fact the box could not tell is partial, with what it saw: %+v", unknown)
	}
	if none := Check([]string{"xctest"}, Launch{}, nil); none.Results[0].Status != Partial {
		t.Fatalf("no box facts: %+v", none)
	}
}

func TestLines(t *testing.T) {
	marks := map[Status]string{Supported: "ok", Partial: "~", Unsupported: "x"}
	rep := Check([]string{"keychain", "background-tasks"}, Launch{}, nil)
	got := strings.Join(Lines(&rep, marks), "\n")
	want := "ok keychain          supported: kept with the app's data; up --clear-state erases it unless --keep-keychain\n" +
		"x background-tasks  unsupported: BGTaskScheduler takes no task in a simulator, on a Mac neither (BGTaskSchedulerErrorDomain 1), and no command runs one\n" +
		"\n" +
		"x Not available here: background-tasks."
	if got != want {
		t.Fatalf("lines:\n%s\nwant:\n%s", got, want)
	}
	partial := Check([]string{"metal"}, Launch{}, nil)
	if l := Lines(&partial, marks); l[len(l)-1] != "~ Available, with the limits above." {
		t.Fatalf("partial verdict: %q", l[len(l)-1])
	}
	all := Check([]string{"webkit"}, Launch{}, nil)
	if l := Lines(&all, marks); l[len(l)-1] != "ok All available." {
		t.Fatalf("supported verdict: %q", l[len(l)-1])
	}
}

// A name that did not come through Parse is answered unsupported, never dropped.
func TestCheckAnswersAnUnknownNameUnsupported(t *testing.T) {
	rep := Check([]string{"hologram"}, Launch{}, nil)
	if rep.OK || rep.Results[0].Status != Unsupported || !slices.Equal(rep.Unsupported, []string{"hologram"}) {
		t.Fatalf("%+v", rep)
	}
}

// `doctor --requires` on a named phone answers with commands for that phone.
func TestACapabilitysNextStepNamesThePhoneOfTheCall(t *testing.T) {
	t.Parallel()
	named := 0
	names := []string{}
	for _, one := range Catalog() {
		names = append(names, one.Name)
	}
	for _, result := range Check(names, Launch{Device: "d1"}, Box{}).Results {
		if words := strings.Fields(result.Next); len(words) > 1 && words[0] == "frostline" && !nextstep.AboutNoPhone(words[1:]) {
			named++
			if !strings.HasPrefix(result.Next, "frostline --device d1 ") {
				t.Errorf("%s: %+v", result.Name, result.Said)
			}
		}
	}
	if named == 0 {
		t.Fatal("no capability has a step about a phone")
	}
}
