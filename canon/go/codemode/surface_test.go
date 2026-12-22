package codemode

import (
	"crypto/sha256"
	"encoding/hex"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
)

func TestPythonNumberAndString(t *testing.T) {
	for literal, want := range map[string]string{
		"5": "5", "-3": "-3", "0.5": "0.5", "1.0": "1.0", "1e3": "1000.0", "2.50": "2.5",
		"1e16": "1e+16", "1.5e-5": "1.5e-05", "0.0001": "0.0001", "123456789012345.0": "123456789012345.0",
	} {
		if got := pythonNumber(literal); got != want {
			t.Errorf("pythonNumber(%s) = %s, want %s", literal, got, want)
		}
	}
	for _, c := range []struct {
		in, ascii, plain string
	}{
		{"a\"b\\c", `"a\"b\\c"`, `"a\"b\\c"`},
		{"\n\t\x01\x7f", `"\n\t\u0001\u007f"`, "\"\\n\\t\\u0001\x7f\""},
		{"café ·", `"caf\u00e9 \u00b7"`, `"café ·"`},
		{"😀", `"\ud83d\ude00"`, `"😀"`},
	} {
		if got := pythonString(c.in, true); got != c.ascii {
			t.Errorf("ascii %q = %s, want %s", c.in, got, c.ascii)
		}
		if got := pythonString(c.in, false); got != c.plain {
			t.Errorf("plain %q = %s, want %s", c.in, got, c.plain)
		}
	}
}

func TestDecodeOrderedRefusesDuplicatesAndTrailingData(t *testing.T) {
	for _, input := range []string{`{"a":1,"a":2}`, `{"a":1} {}`, `{"a":`} {
		if _, err := decodeOrdered([]byte(input)); err == nil {
			t.Errorf("%s decoded", input)
		}
	}
	v, err := decodeOrdered([]byte(`{"z":1,"a":[true,null,"x"]}`))
	if err != nil {
		t.Fatal(err)
	}
	if got := v.pythonJSON(true); got != `{"z": 1, "a": [true, null, "x"]}` {
		t.Fatalf("order not kept: %s", got)
	}
}

func TestCapabilityGatedMethods(t *testing.T) {
	plain, err := Load(nil)
	if err != nil {
		t.Fatal(err)
	}
	tape, err := Load([]Capability{"network-tape"})
	if err != nil {
		t.Fatal(err)
	}
	has := func(s *Surface, path string) bool {
		return slices.ContainsFunc(s.Entries(), func(e Entry) bool { return e.Path == path })
	}
	if has(plain, "d.net.record") || has(tape, "d.net.record") || has(plain, "d.net.replay") {
		t.Fatal("the network tape has no methods: net record and replay are deleted")
	}
	if !has(plain, "d.tap") || !has(plain, "d.look") {
		t.Fatal("core methods missing")
	}
}

// The execute description (what an agent reads before its first call): every core signature inline, one line per namespace with its
// count, the saved-check rule, the ways to work on several devices, and short. It was once also rendered by Python for a parity
// test; the Go front serves it, so it is checked here.
func TestExecuteDescriptionListsTheCoreAndTheNamespaces(t *testing.T) {
	for _, caps := range [][]Capability{nil, {"network-tape"}} {
		surface, err := Load(caps)
		if err != nil {
			t.Fatal(err)
		}
		lines := strings.Split(surface.ExecuteDescription(), "\n")
		var signatures, core, namespaces []string
		for _, line := range lines {
			if strings.HasPrefix(line, "d.") && strings.Contains(line, ":") && !strings.Contains(line, " · ") {
				signatures = append(signatures, line)
			}
			if head, _, found := strings.Cut(line, " · "); found {
				namespaces = append(namespaces, head)
			}
		}
		for _, entry := range surface.Entries() {
			if strings.Count(entry.Path, ".") == 1 && entry.Group != "advanced" {
				core = append(core, Brief(entry.Signature, briefMembers))
			}
		}
		want := []string{"d.frame (5)", "d.net (3)", "d.state (6)", "d.device (23)", "d.test (2)", "d.artifacts (2)", "d.app (2)", "d.run (2)"}
		description := strings.Join(lines, "\n")
		switch {
		case !slices.Equal(signatures, core):
			t.Errorf("caps %v: signatures %q, want %q", caps, signatures, core)
		case !slices.Equal(namespaces, want):
			t.Errorf("caps %v: namespaces %q", caps, namespaces)
		case !slices.Contains(lines, surface.catalog.text("saved_check_lifecycle")) || !slices.Contains(lines, surface.catalog.text("several_devices")):
			t.Errorf("caps %v: a catalog line is missing", caps)
		case strings.Contains(description, "d.net.record") || len(description) >= 3500:
			t.Errorf("caps %v: %d bytes or a deleted method", caps, len(description))
		}
	}
}

func TestBriefCountsTheOptionsItLeavesOut(t *testing.T) {
	for _, c := range []struct{ in, want string }{
		{"d.up(app: string, options?: { a?: number; b?: X; c?: { d?: number; e?: number } }): R", "d.up(app: string, options?: { a?: number; b?: X; … 1 more }): R"},
		{"d.f(options: { a?: 1; b?: 2; need: string; c?: 3 } | { x: number }): R", "d.f(options: { a?: 1; b?: 2; need: string; … 1 more } | { x: number }): R"},
		{"d.g(): R", "d.g(): R"},
	} {
		if got := Brief(c.in, 2); got != c.want {
			t.Errorf("Brief(%q) = %q, want %q", c.in, got, c.want)
		}
	}
}

func TestPreludeFillsEveryPlaceholder(t *testing.T) {
	surface, err := Load(nil)
	if err != nil {
		t.Fatal(err)
	}
	prelude := surface.Prelude()
	if strings.Contains(prelude, "{{") || !strings.HasSuffix(prelude, "clock.origin = run.origin_ms; return eval(run.script); })((typeof __flBoot === \"function\" ? __flBoot : () => { throw new Error(\"this kit's Code Mode worker is older than the CLI: install the kit and the CLI of one release\"); })());\n") {
		t.Fatal("prelude placeholders left unfilled, or the prelude does not end by asking for its run")
	}
	if !strings.Contains(prelude, strings.TrimSpace(surface.reducers)[:40]) {
		t.Fatal("prelude lacks the fl reducers")
	}
	if got := GuestBody("return 1"); got != "(async () => {return 1\n})().then(__flValue, __flUncaught);" {
		t.Fatalf("guest body %q", got)
	}
}

func TestSearchPaging(t *testing.T) {
	surface, err := Load(nil)
	if err != nil {
		t.Fatal(err)
	}
	all, err := surface.Search(nil)
	if err != nil || len(all.Items) != DefaultSearchLimit || all.Next == nil || *all.Next != DefaultSearchLimit {
		t.Fatalf("default page %+v %v", all, err)
	}
	last, err := surface.Search([]byte(`{"offset": 1099511627776, "limit": 50}`))
	if err != nil || len(last.Items) != 0 || last.Remaining != 0 || last.Next != nil {
		t.Fatalf("far page %+v %v", last, err)
	}
	if _, err := surface.Search([]byte(`{"limit": 2.0}`)); err == nil {
		t.Fatal("a float limit was accepted")
	}
}

func TestKitCapabilitiesNeedsMatchingDigest(t *testing.T) {
	kit := t.TempDir()
	record := filepath.Join(kit, "core-record.json")
	body := []byte(`{"capabilities":["network-tape","kqchan-eof-exit"]}`)
	if err := os.WriteFile(record, body, 0o600); err != nil {
		t.Fatal(err)
	}
	digest := sha256.Sum256(body)
	write := func(sum string) {
		if err := os.MkdirAll(filepath.Join(kit, "stack"), 0o700); err != nil {
			t.Fatal(err)
		}
		pointer := `{"core":{"path":"` + record + `","sha256":"` + sum + `"}}`
		if err := os.WriteFile(filepath.Join(kit, "stack", "core.json"), []byte(pointer), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	write(hex.EncodeToString(digest[:]))
	if got := KitCapabilities(kit); !slices.Equal(got, []Capability{"network-tape", "kqchan-eof-exit"}) {
		t.Fatalf("capabilities %v", got)
	}
	write(strings.Repeat("0", 64))
	if got := KitCapabilities(kit); got != nil {
		t.Fatalf("mismatched digest gave %v", got)
	}
	if got := KitCapabilities(t.TempDir()); got != nil {
		t.Fatalf("missing recipe gave %v", got)
	}
}
