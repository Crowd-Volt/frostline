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

func TestPreludeFillsEveryPlaceholder(t *testing.T) {
	surface, err := Load(nil)
	if err != nil {
		t.Fatal(err)
	}
	prelude := surface.Prelude(42)
	if strings.Contains(prelude, "{{") || !strings.Contains(prelude, "origin: 42,") {
		t.Fatal("prelude placeholders left unfilled")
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
