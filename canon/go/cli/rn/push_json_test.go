package rn

import (
	"encoding/hex"
	"encoding/json"
	"errors"
	"os"
	"reflect"
	"strings"
	"testing"
	"time"
)

// Expected values in this file come from Python 3.12 (json.dumps, repr, plistlib).

func TestPushJSONMatchesPython(t *testing.T) {
	number := func(s string) json.Number { return json.Number(s) }
	doc, err := pushParseJSON([]byte(`{"b":[1,{"z":"\u007fé😀\u0001\"\\/","a":null}],"a":true,"é":false}`))
	if err != nil {
		t.Fatal(err)
	}
	compact, err := pushPyJSON(doc, true)
	if err != nil || compact != `{"a":true,"b":[1,{"a":null,"z":"\u007f\u00e9\ud83d\ude00\u0001\"\\/"}],"\u00e9":false}` {
		t.Fatalf("compact %q, %v", compact, err)
	}
	spaced, err := pushPyJSON(map[string]any{"b": []any{int64(1), map[string]any{"z": "x", "a": nil}}, "a": true}, false)
	if err != nil || spaced != `{"a": true, "b": [1, {"a": null, "z": "x"}]}` {
		t.Fatalf("spaced %q, %v", spaced, err)
	}
	floats := map[string]string{
		"1.0": "1.0", "0.1": "0.1", "1e16": "1e+16", "1e15": "1000000000000000.0", "123456789012345678.0": "1.2345678901234568e+17",
		"1e-4": "0.0001", "1e-5": "1e-05", "1.5e-7": "1.5e-07", "1e22": "1e+22", "1e100": "1e+100", "-0.0": "-0.0", "0.0": "0.0",
		"2.5": "2.5", "100.0": "100.0", "1234.5678": "1234.5678", "5e-324": "5e-324", "1.7976931348623157e308": "1.7976931348623157e+308",
		"0.30000000000000004": "0.30000000000000004", "1e21": "1e+21", "12345678901234567.0": "1.2345678901234568e+16", "1E3": "1000.0",
		"1e999": "Infinity", "-1e999": "-Infinity",
		"12345678901234567890": "12345678901234567890", "-0": "0", "-7": "-7",
	}
	for in, want := range floats {
		got, err := pushPyJSON(number(in), true)
		if err != nil || got != want {
			t.Errorf("%s -> %q (%v), want %q", in, got, err, want)
		}
	}
}

func TestPushJSONRefusesWhatPythonRefuses(t *testing.T) {
	if _, err := pushPyJSON([]byte("x"), true); err == nil {
		t.Fatal("bytes are not JSON")
	}
	for _, bad := range []string{``, `{"a":1} x`, `{"a":1}{"b":2}`, "\xef\xbb\xbf{}", "{\"a\":\"\xff\"}", `{"a":}`} {
		if _, err := pushParseJSON([]byte(bad)); err == nil {
			t.Errorf("%q must not parse", bad)
		}
	}
}

func TestPushTruthyMatchesPython(t *testing.T) {
	for v, want := range map[string]bool{`null`: false, `false`: false, `true`: true, `0`: false, `0.0`: false, `1`: true, `""`: false, `"a"`: true, `[]`: false, `[0]`: true, `{}`: false, `{"a":0}`: true} {
		doc, err := pushParseJSON([]byte(v))
		if err != nil {
			t.Fatal(err)
		}
		if got := pushPyTruthy(doc); got != want {
			t.Errorf("bool(%s) = %v", v, got)
		}
	}
}

func TestPushPythonErrorTexts(t *testing.T) {
	root := t.TempDir()
	_, err := pushReadFile(root + "/missing")
	if got := pushOsErr(err).Error(); got != "[Errno 2] No such file or directory: '"+root+"/missing'" {
		t.Errorf("not found: %s", got)
	}
	if got := pushOsErr(os.Rename(root+"/a", root+"/b")).Error(); got != "[Errno 2] No such file or directory: '"+root+"/a' -> '"+root+"/b'" {
		t.Errorf("rename: %s", got)
	}
	if err := os.Mkdir(root, 0o700); !strings.HasPrefix(pushOsErr(err).Error(), "[Errno 17] File exists: ") {
		t.Errorf("exists: %v", pushOsErr(err))
	}
	if got := pushOsErr(errors.New("boom")).Error(); got != "boom" {
		t.Errorf("plain: %s", got)
	}
	for in, want := range map[string]string{"a": `'a'`, "it's": `"it's"`, `a"b'c`: `'a"b\'c'`, "tab\there": `'tab\there'`, "é": `'é'`} {
		if got := pushPyRepr(in); got != want {
			t.Errorf("repr(%q) = %s, want %s", in, got, want)
		}
	}
}

func TestPushRelativePathAndSuffix(t *testing.T) {
	for in, want := range map[string]string{"main.jsbundle": "main.jsbundle", "./a//b/": "a/b", "assets": "assets", "a/./b": "a/b"} {
		if got, err := pushRelativePath(in); err != nil || got != want {
			t.Errorf("%q -> %q, %v", in, got, err)
		}
	}
	for _, bad := range []string{"", ".", "/", "/abs", "..", "a/../b", "../a"} {
		if _, err := pushRelativePath(bad); err == nil {
			t.Errorf("%q must be refused", bad)
		}
	}
	for in, want := range map[string]string{"Demo.app": ".app", ".app": "", "a.b.c": ".c", "noext": "", "dot.": "", "/x/y.app": ".app"} {
		if got := pushPySuffix(in); got != want {
			t.Errorf("suffix(%q) = %q, want %q", in, got, want)
		}
	}
}

func TestPushResolveFollowsLinksOfExistingPrefixOnly(t *testing.T) {
	root, err := pushPyResolve(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	ptWriteFile(t, root+"/real/file", "")
	ptMust(t, os.Symlink(root+"/real", root+"/link"))
	ptMust(t, os.Symlink("real", root+"/rel"))
	for in, want := range map[string]string{
		root + "/link/file":          root + "/real/file",
		root + "/rel/file":           root + "/real/file",
		root + "/link/nope/../x":     root + "/real/x",
		root + "/missing/a/./b":      root + "/missing/a/b",
		root + "/link/../real/file":  root + "/real/file",
		root + "/./real//file":       root + "/real/file",
		"/":                          "/",
		root + "/real/file/../../..": ptFilepathDir(root),
	} {
		if got, err := pushPyResolve(in); err != nil || got != want {
			t.Errorf("resolve(%s) = %q, %v, want %q", in, got, err, want)
		}
	}
}

func ptFilepathDir(p string) string { return p[:strings.LastIndex(p, "/")] }

const ptBinaryPlistHex = "62706c6973743030dc0102030405060708090a0b0c0d0e0f1011121317181d1e1f534269675a445453444b4275696c6459445453444b4e616d6557445458636f64655c445458636f64654275696c645444617461544c697374534e6567564e6573746564534e756d545265616c515412000111705532334335335f10136970686f6e6573696d756c61746f7232362e325432363230583137433530353361427879a314151651616200e92603100313fffffffffffffffdd1191a516ba21b1c100110021005233ff800000000000009082125303a424f54595d64686d6f747a90959ea1a5a7acaeb7babcbfc1c3c5ce00000000000001010000000000000020000000000000000000000000000000cf"

const ptXMLPlist = `<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
	<key>Big</key>
	<integer>70000</integer>
	<key>DTSDKBuild</key>
	<string>23C53</string>
	<key>DTSDKName</key>
	<string>iphonesimulator26.2</string>
	<key>DTXcode</key>
	<string>2620</string>
	<key>DTXcodeBuild</key>
	<string>17C5053a</string>
	<key>Data</key>
	<data>
	eHk=
	</data>
	<key>List</key>
	<array>
		<string>a</string>
		<string>é☃</string>
		<integer>3</integer>
	</array>
	<key>Neg</key>
	<integer>-3</integer>
	<key>Nested</key>
	<dict>
		<key>k</key>
		<array>
			<integer>1</integer>
			<integer>2</integer>
		</array>
	</dict>
	<key>Num</key>
	<integer>5</integer>
	<key>Real</key>
	<real>1.5</real>
	<key>T</key>
	<true/>
</dict>
</plist>
`

func TestPushPlistReadsBinaryAndXMLAsPlistlibDoes(t *testing.T) {
	want := map[string]any{
		"DTXcode": "2620", "DTXcodeBuild": "17C5053a", "DTSDKName": "iphonesimulator26.2", "DTSDKBuild": "23C53",
		"Num": int64(5), "Real": 1.5, "T": true, "List": []any{"a", "é☃", int64(3)}, "Data": []byte("xy"),
		"Nested": map[string]any{"k": []any{int64(1), int64(2)}}, "Big": int64(70000), "Neg": int64(-3),
	}
	raw, err := hex.DecodeString(ptBinaryPlistHex)
	if err != nil {
		t.Fatal(err)
	}
	for name, data := range map[string][]byte{"binary": raw, "xml": []byte(ptXMLPlist)} {
		got, err := pushParsePlist(data)
		if err != nil || !reflect.DeepEqual(got, want) {
			t.Errorf("%s: %v, %v", name, got, err)
		}
	}
}

func TestPushPlistKindsAndRefusals(t *testing.T) {
	got, err := pushParsePlist([]byte(`<plist version="1.0"><dict><key>f</key><false/><key>d</key><date>2001-01-01T00:00:10Z</date>` +
		`<key>h</key><integer>0x10</integer><key>e</key><string/></dict></plist>`))
	if err != nil {
		t.Fatal(err)
	}
	date, ok := got["d"].(time.Time)
	if !ok || got["f"] != false || got["h"] != int64(16) || got["e"] != "" || !date.Equal(time.Date(2001, 1, 1, 0, 0, 10, 0, time.UTC)) {
		t.Fatalf("kinds %v", got)
	}
	for name, bad := range map[string]string{
		"empty":        ``,
		"not a plist":  `<html/>`,
		"array root":   `<plist><array/></plist>`,
		"no value":     `<plist></plist>`,
		"missing key":  `<plist><dict><string>x</string></dict></plist>`,
		"missing val":  `<plist><dict><key>k</key></dict></plist>`,
		"bad integer":  `<plist><dict><key>k</key><integer>x</integer></dict></plist>`,
		"bad element":  `<plist><dict><key>k</key><blob/></dict></plist>`,
		"truncated":    `<plist><dict><key>k</key>`,
		"bad date":     `<plist><dict><key>k</key><date>yesterday</date></dict></plist>`,
		"bplist short": `bplist00`,
	} {
		if _, perr := pushParsePlist([]byte(bad)); perr == nil {
			t.Errorf("%s must be refused", name)
		}
	}
	raw, err := hex.DecodeString(ptBinaryPlistHex)
	if err != nil {
		t.Fatal(err)
	}
	for _, cut := range []int{len(raw) - 1, len(raw) - 32, 40, 9} {
		if _, err := pushParsePlist(raw[:cut]); err == nil {
			t.Errorf("a binary plist cut to %d bytes must be refused", cut)
		}
	}
	// a reference to an object that is itself: no endless walk
	loop := append([]byte("bplist00"), 0xa1, 0x00)
	loop = append(loop, 0x08)               // offset table: object 0 at offset 8
	loop = append(loop, make([]byte, 5)...) // trailer: unused
	// sortVersion, offsetSize 1, refSize 1, then: one object, top object 0, offset table at 10
	loop = append(loop, 0x00, 0x01, 0x01, 0, 0, 0, 0, 0, 0, 0, 0x01, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0x0a)
	if _, err := pushParsePlist(loop); err == nil {
		t.Error("a self-containing binary plist must be refused")
	}
}

func TestPushShellToolchainReadsInfoPlist(t *testing.T) {
	dir := t.TempDir()
	ptWriteFile(t, dir+"/Info.plist", ptDemoInfo())
	got, err := pushShellToolchain(dir)
	if want := []any{"2620", "x", "sim", "y"}; err != nil || !reflect.DeepEqual(got, want) {
		t.Fatalf("toolchain %v, %v", got, err)
	}
	raw, err := hex.DecodeString(ptBinaryPlistHex)
	if err != nil {
		t.Fatal(err)
	}
	ptMust(t, os.WriteFile(dir+"/Info.plist", raw, 0o600))
	if got, err = pushShellToolchain(dir); err != nil || len(got) != 4 || got[3] != "23C53" {
		t.Fatalf("binary toolchain %v, %v", got, err)
	}
}
