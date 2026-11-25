package observe

import (
	"bytes"
	"encoding/base64"
	"encoding/binary"
	"reflect"
	"runtime"
	"strings"
	"testing"
	"unicode/utf16"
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

// schemePlist is a binary property list whose one URL type lists refs as its schemes: object 6 is text, and objects 7 on
// (aliases of them) name text's own bytes again, as a hostile offset table can.
func schemePlist(text string, refs []int, aliases int) []byte {
	return schemePlistOf(false, text, refs, aliases)
}

// schemePlistFirst is schemePlist with the scheme "first" (object 7) named before text's references.
func schemePlistFirst(first, text string, refs []int) []byte {
	return schemePlistOf(false, text, append([]int{7}, refs...), 0, first)
}

// schemePlistWide is schemePlist with text stored as UTF-16.
func schemePlistWide(text string, refs []int, aliases int) []byte {
	return schemePlistOf(true, text, refs, aliases)
}

func schemePlistOf(wide bool, text string, refs []int, aliases int, extra ...string) []byte {
	be := func(n int) []byte { return binary.BigEndian.AppendUint32(nil, uint32(n)) } //nolint:gosec // small test sizes
	head := func(kind byte, n int) []byte {
		if n < 15 {
			return []byte{kind<<4 | byte(n)}
		}
		return append([]byte{kind<<4 | 0xF, 0x12}, be(n)...)
	}
	list := func(refs ...int) []byte {
		out := []byte{}
		for _, r := range refs {
			out = append(out, be(r)...)
		}
		return out
	}
	objects := [][]byte{
		append(append(head(0xD, 1), list(1)...), list(2)...),
		append(head(0x5, 16), "CFBundleURLTypes"...),
		append(head(0xA, 1), list(3)...),
		append(append(head(0xD, 1), list(4)...), list(5)...),
		append(head(0x5, 18), "CFBundleURLSchemes"...),
		append(head(0xA, len(refs)), list(refs...)...),
		append(head(0x5, len(text)), text...),
	}
	for _, e := range extra {
		objects = append(objects, append(head(0x5, len(e)), e...))
	}
	if wide {
		units := utf16.Encode([]rune(text))
		objects[6] = head(0x6, len(units))
		for _, u := range units {
			objects[6] = binary.BigEndian.AppendUint16(objects[6], u)
		}
	}
	out, offsets := []byte("bplist00"), []int{}
	for _, o := range objects {
		offsets = append(offsets, len(out))
		out = append(out, o...)
	}
	for range aliases {
		offsets = append(offsets, offsets[6])
	}
	table := len(out)
	out = append(out, list(offsets...)...)
	trailer := make([]byte, 32)
	trailer[6], trailer[7] = 4, 4
	binary.BigEndian.PutUint64(trailer[8:], uint64(len(offsets)))
	binary.BigEndian.PutUint64(trailer[24:], uint64(table)) //nolint:gosec // a small test offset
	return append(out, trailer...)
}

func aliasRefs(n int) []int {
	out := make([]int, n)
	for i := range out {
		out[i] = 6 + i
	}
	return out
}

// sharedRefs names the text object n times.
func sharedRefs(n int) []int {
	out := make([]int, n)
	for i := range out {
		out[i] = 6
	}
	return out
}

// REVIEW-1614: a string named by many references is decoded once, so a real document that shares one stays within the
// decode budget (4 times its size) and is read whole.
func TestAStringSharedByManyReferencesIsDecodedOnce(t *testing.T) {
	scheme := "MyApp" + strings.Repeat("x", 50_000)
	plist := schemePlist(scheme, sharedRefs(100), 0)
	if got := URLSchemes(plist); !reflect.DeepEqual(got, []string{strings.ToLower(scheme)}) {
		t.Fatalf("schemes: %d", len(got))
	}
	// the same bytes under 100 indices are 100 strings: past the budget, the look gives none
	if got := URLSchemes(schemePlist(scheme, aliasRefs(100), 99)); len(got) != 0 {
		t.Fatalf("aliased: %d schemes", len(got))
	}
	if got := URLSchemes(schemePlistWide(scheme, sharedRefs(100), 0)); !reflect.DeepEqual(got, []string{strings.ToLower(scheme)}) {
		t.Fatalf("UTF-16 schemes: %d", len(got))
	}
	if got := URLSchemes(schemePlistWide(scheme, aliasRefs(100), 99)); len(got) != 0 {
		t.Fatalf("UTF-16 aliased: %d schemes", len(got))
	}
	// a name checked more times than the look's work allows: the schemes read up to there stand (REVIEW-1614 r2)
	long := strings.Repeat("a", 200_000)
	if got := URLSchemes(schemePlist(long, sharedRefs(maxSchemeWork/len(long)+1), 0)); !reflect.DeepEqual(got, []string{long}) {
		t.Fatalf("past the work: %d schemes", len(got))
	}
	if got := URLSchemes(schemePlist(long, sharedRefs(maxSchemeWork/len(long)), 0)); len(got) != 1 {
		t.Fatalf("within the work: %d schemes", len(got))
	}
}

// utf16Text is utf16.Decode without its rune slice: pairs, lone and swapped surrogates, and an odd last byte.
func TestUTF16TextDecodesAsTheStandardLibrary(t *testing.T) {
	state := uint64(0x2545f4914f6cdd1d)
	for range 20_000 {
		units := make([]uint16, next(&state)%8)
		body := make([]byte, 0, 2*len(units)+1)
		for i := range units {
			units[i] = uint16(next(&state)) //nolint:gosec // a unit of the generator's output
			if next(&state)%2 == 0 {
				units[i] = 0xD800 + uint16(next(&state)%0x800) //nolint:gosec // below 0x800
			}
			body = binary.BigEndian.AppendUint16(body, units[i])
		}
		if want := string(utf16.Decode(units)); utf16Text(body) != want || utf16Text(append(body, 0x41)) != want {
			t.Fatalf("%x: %q, want %q", units, utf16Text(body), want)
		}
	}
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
	// REVIEW-1614 r2: past the work cap the schemes read so far stand (an invalid name this long is not a scheme in the
	// Python reader either, so the answer there is ["myapp"])
	pastTheWork := schemePlistFirst("myapp", "1"+strings.Repeat("a", 199_999), sharedRefs(maxSchemeWork/200_000+2))
	if got := URLSchemes(pastTheWork); !reflect.DeepEqual(got, []string{"myapp"}) {
		t.Fatalf("past the work: %q", got)
	}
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
		// REVIEW-1614: one 200 KB string named 99,000 times (decoded once), and under 1,000 indices (the decode budget)
		"200 KB string shared 99k times":    schemePlist(strings.Repeat("a", 200_000), sharedRefs(99_000), 0),
		"200 KB string under 1,000 indices": schemePlist(strings.Repeat("a", 200_000), aliasRefs(1000), 999),
		"200 KB UTF-16 under 1,000 indices": schemePlistWide(strings.Repeat("a", 100_000), aliasRefs(1000), 999),
		"myapp then a shared 200 KB name":   pastTheWork,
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
