package observe

import (
	"bytes"
	"encoding/base64"
	"encoding/binary"
	"reflect"
	"runtime"
	"strings"
	"testing"
)

// Both fixtures are Python plistlib's output for one document with three schemes in two entries.
const (
	fixtureBinary = "YnBsaXN0MDDSAQIDDF8QEENGQnVuZGxlVVJMVHlwZXNRS6IECdEFBl8QEkNGQnVuZGxlVVJMU2NoZW1lc6IHCFVteWFwcFVvdGhlctEFCqELVXRoaXJkpQ0ODxAREAEjQAQAAAAAAABRc0FkCQgNICIlKD1ARkxPUVddX2hqbAAAAAAAAAEBAAAAAAAAABIAAAAAAAAAAAAAAAAAAABt"
	fixtureXML    = "PD94bWwgdmVyc2lvbj0iMS4wIiBlbmNvZGluZz0iVVRGLTgiPz4KPCFET0NUWVBFIHBsaXN0IFBVQkxJQyAiLS8vQXBwbGUvL0RURCBQTElTVCAxLjAvL0VOIiAiaHR0cDovL3d3dy5hcHBsZS5jb20vRFREcy9Qcm9wZXJ0eUxpc3QtMS4wLmR0ZCI+CjxwbGlzdCB2ZXJzaW9uPSIxLjAiPgo8ZGljdD4KCTxrZXk+Q0ZCdW5kbGVVUkxUeXBlczwva2V5PgoJPGFycmF5PgoJCTxkaWN0PgoJCQk8a2V5PkNGQnVuZGxlVVJMU2NoZW1lczwva2V5PgoJCQk8YXJyYXk+CgkJCQk8c3RyaW5nPm15YXBwPC9zdHJpbmc+CgkJCQk8c3RyaW5nPm90aGVyPC9zdHJpbmc+CgkJCTwvYXJyYXk+CgkJPC9kaWN0PgoJCTxkaWN0PgoJCQk8a2V5PkNGQnVuZGxlVVJMU2NoZW1lczwva2V5PgoJCQk8YXJyYXk+CgkJCQk8c3RyaW5nPnRoaXJkPC9zdHJpbmc+CgkJCTwvYXJyYXk+CgkJPC9kaWN0PgoJPC9hcnJheT4KCTxrZXk+Szwva2V5PgoJPGFycmF5PgoJCTxpbnRlZ2VyPjE8L2ludGVnZXI+CgkJPHJlYWw+Mi41PC9yZWFsPgoJCTxzdHJpbmc+czwvc3RyaW5nPgoJCTxkYXRhPgoJCVpBPT0KCQk8L2RhdGE+CgkJPHRydWUvPgoJPC9hcnJheT4KPC9kaWN0Pgo8L3BsaXN0Pgo="
)

func fixture(t *testing.T, text string) []byte {
	t.Helper()
	data, err := base64.StdEncoding.DecodeString(text)
	if err != nil {
		t.Fatal(err)
	}
	return data
}

func TestURLSchemesReadBothFormats(t *testing.T) {
	want := []string{"myapp", "other", "third"}
	for name, text := range map[string]string{"binary": fixtureBinary, "xml": fixtureXML} {
		if got := URLSchemes(fixture(t, text)); !reflect.DeepEqual(got, want) {
			t.Errorf("%s: %v, want %v", name, got, want)
		}
	}
	for _, empty := range [][]byte{nil, {}, []byte("bplist00"), []byte("<plist></plist>"), []byte("not a plist")} {
		if got := URLSchemes(empty); got == nil || len(got) != 0 {
			t.Errorf("%q: %#v, want an empty list", empty, got)
		}
	}
}

// next is a small deterministic generator, so the damage is the same on every run.
func next(state *uint64) uint64 {
	*state ^= *state << 13
	*state ^= *state >> 7
	*state ^= *state << 17
	return *state
}

func TestURLSchemesNeverPanicOnDamagedPlists(t *testing.T) {
	state := uint64(0x9e3779b97f4a7c15)
	for _, doc := range [][]byte{fixture(t, fixtureBinary), fixture(t, fixtureXML)} {
		for cut := range len(doc) {
			URLSchemes(doc[:cut]) // a truncation is never a panic
		}
		for range 4000 {
			mutated := bytes.Clone(doc)
			for range 1 + next(&state)%4 {
				mutated[next(&state)%uint64(len(mutated))] = byte(next(&state)) //nolint:gosec // a byte of the generator's output
			}
			URLSchemes(mutated)
		}
	}
	// Every object pointing at itself, and a document far deeper than any real one.
	loop := fixture(t, fixtureBinary)
	for i := 8; i < len(loop)-32; i++ {
		loop[i] = 0xA1
	}
	URLSchemes(loop)
	deep := []byte(`<?xml version="1.0"?><plist version="1.0">` + strings.Repeat("<array>", 5000) + strings.Repeat("</array>", 5000) + `</plist>`)
	if got := URLSchemes(deep); len(got) != 0 {
		t.Fatalf("deep plist: %v", got)
	}
	if got := URLSchemes(bytes.Repeat([]byte("a"), MaxPlistBytes+1)); got == nil || len(got) != 0 {
		t.Fatalf("an oversize plist must give an empty list: %#v", got)
	}
}

// selfReferencingPlist is a binary property list of two objects: a dictionary that claims n entries, whose keys all name
// the string "a" and whose values all name the dictionary itself.
func selfReferencingPlist(n int) []byte {
	out := []byte("bplist00")
	dict := len(out)
	out = append(out, 0xDF, 0x12, byte(n>>24), byte(n>>16), byte(n>>8), byte(n)) // dict, 4-byte count
	out = append(out, bytes.Repeat([]byte{1}, n)...)                             // keys: object 1
	out = append(out, make([]byte, n)...)                                        // values: object 0
	str := len(out)
	out = append(out, 0x51, 'a')
	table := len(out)
	out = append(out, byte(dict), byte(str))
	trailer := make([]byte, 32)
	trailer[6], trailer[7] = 1, 1 // offset size, reference size
	binary.BigEndian.PutUint64(trailer[8:], 2)
	binary.BigEndian.PutUint64(trailer[24:], uint64(table))
	return append(out, trailer...)
}

// review of #1447 M1: a 200 KB plist made each look allocate about 173 MB, because every level sized its map for the
// count the file claimed before the depth limit failed it. A guest app must not make the service allocate 860 times its size.
func TestAHostilePlistCannotMakeTheReaderAllocateMuchMoreThanItsSize(t *testing.T) {
	plist := selfReferencingPlist(100_000)
	if len(plist) > 250_000 || len(plist) > MaxPlistBytes {
		t.Fatalf("test plist is %d bytes", len(plist))
	}
	var before, after runtime.MemStats
	runtime.GC()
	runtime.ReadMemStats(&before)
	if schemes := URLSchemes(plist); len(schemes) != 0 {
		t.Fatalf("schemes %v", schemes)
	}
	runtime.ReadMemStats(&after)
	if used := after.TotalAlloc - before.TotalAlloc; used > 8<<20 {
		t.Fatalf("reading a %d byte plist allocated %d bytes", len(plist), used)
	}
}

// Ruling 36, rule 3, for the parser itself: hostile documents of both formats end quickly, never allocate much more than the
// document's size, and never put invalid UTF-8 or a half-read value in the answer.
func TestPlistParserSurvivesHostileDocuments(t *testing.T) {
	scheme := func(inner string) string {
		return `<plist><dict><key>CFBundleURLTypes</key><array><dict><key>CFBundleURLSchemes</key><array>` + inner + `</array></dict></array></dict></plist>`
	}
	bomb := `<?xml version="1.0"?><!DOCTYPE plist [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;"><!ENTITY c "&b;&b;&b;&b;&b;&b;&b;&b;&b;&b;"><!ENTITY d "&c;&c;&c;&c;&c;&c;&c;&c;&c;&c;">]>` +
		scheme("<string>&d;&d;&d;&d;&d;&d;&d;&d;&d;&d;</string>")
	deep := scheme(strings.Repeat("<array>", 20_000) + strings.Repeat("</array>", 20_000))
	deepDict := strings.Repeat("<dict><key>k</key>", 5_000) + "<string>x</string>" + strings.Repeat("</dict>", 5_000)
	hugeText := scheme("<string>" + strings.Repeat("a", MaxPlistBytes-400) + "</string>")
	manyKeys := "<plist><dict>" + strings.Repeat("<key>k</key><true/>", 40_000) + "</dict></plist>"
	invalidBinary := []byte("bplist00\xd1\x01\x02\x51\xff\x51\xfe" + strings.Repeat("\x00", 8))
	for name, doc := range map[string][]byte{
		"entity bomb":                   []byte(bomb),
		"20k nested arrays":             []byte(deep),
		"5k nested dictionaries":        []byte("<plist>" + deepDict + "</plist>"),
		"one text node of the budget":   []byte(hugeText),
		"40k keys":                      []byte(manyKeys),
		"invalid UTF-8 in XML":          []byte(scheme("<string>a\xc3\x28b</string>")),
		"binary with invalid UTF-8":     invalidBinary,
		"empty":                         {},
		"just the magic":                []byte("bplist00"),
		"NUL bytes":                     make([]byte, 4096),
		"unterminated element":          []byte("<plist><dict><key>CFBundleURLTypes"),
		"truncated binary":              []byte(fixture(t, fixtureBinary)[:40]),
		"mismatched case in plist tag":  []byte("<PLIST><dict/></PLIST>"),
		"processing instruction flood":  []byte("<plist>" + strings.Repeat("<?x y?>", 100_000) + "<dict/></plist>"),
		"comment flood inside the dict": []byte("<plist><dict>" + strings.Repeat("<!-- c -->", 90_000) + "</dict></plist>"),
	} {
		var before, after runtime.MemStats
		runtime.GC()
		runtime.ReadMemStats(&before)
		schemes := URLSchemes(doc)
		runtime.ReadMemStats(&after)
		if used := after.TotalAlloc - before.TotalAlloc; used > 64<<20 {
			t.Errorf("%s: a %d byte document allocated %d bytes", name, len(doc), used)
		}
		for _, s := range schemes {
			if !validScheme(s) {
				t.Errorf("%s: invalid scheme %q reached the answer", name, s)
			}
		}
		if schemes == nil {
			t.Errorf("%s: the answer is nil, not an empty list", name)
		}
	}
}
