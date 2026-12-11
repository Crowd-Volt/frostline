package plist

import (
	"bytes"
	"encoding/binary"
	"math"
	"reflect"
	"strings"
	"testing"
	"time"
)

const everyKind = `<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
	<key>zeta</key><string>a &lt;b&gt; &amp; "c"</string>
	<key>alpha</key><integer>-42</integer>
	<key>big</key><integer>18446744073709551615</integer>
	<key>real</key><real>1.5</real>
	<key>yes</key><true/>
	<key>no</key><false/>
	<key>when</key><date>2026-12-11T10:00:00Z</date>
	<key>blob</key><data>
	AAEC
	</data>
	<key>list</key><array><string>x</string><array/><dict/></array>
	<key>nested</key><dict><key>k</key><string>v</string></dict>
</dict>
</plist>`

func TestXMLKeepsEveryValueAndTheKeyOrder(t *testing.T) {
	v, err := Decode([]byte(everyKind))
	if err != nil {
		t.Fatal(err)
	}
	d, ok := v.(*Dict)
	if !ok {
		t.Fatalf("top is %T", v)
	}
	if got := strings.Join(d.Keys, ","); got != "zeta,alpha,big,real,yes,no,when,blob,list,nested" {
		t.Fatalf("keys %s", got)
	}
	want := map[string]Value{"zeta": String(`a <b> & "c"`), "alpha": Integer(-42), "big": Unsigned(18446744073709551615), "real": Real(1.5),
		"yes": Bool(true), "no": Bool(false), "when": Date(time.Date(2026, 12, 11, 10, 0, 0, 0, time.UTC)), "blob": Data{0, 1, 2}}
	for k, w := range want {
		if !reflect.DeepEqual(d.Values[k], w) {
			t.Errorf("%s = %#v, want %#v", k, d.Values[k], w)
		}
	}
	out, err := EncodeXML(d)
	if err != nil {
		t.Fatal(err)
	}
	again, err := Decode(out)
	if err != nil || !reflect.DeepEqual(again, v) {
		t.Fatalf("the written plist reads back differently (%v):\n%s", err, out)
	}
}

// bin is a binary plist of the objects given (already encoded), the first being the top.
func bin(objs ...[]byte) []byte {
	out := []byte("bplist00")
	var offsets []byte
	for _, o := range objs {
		offsets = append(offsets, byte(len(out)))
		out = append(out, o...)
	}
	table := len(out)
	out = append(out, offsets...)
	trailer := make([]byte, 32)
	trailer[6], trailer[7] = 1, 1
	binary.BigEndian.PutUint64(trailer[8:], uint64(len(objs)))
	binary.BigEndian.PutUint64(trailer[24:], uint64(table)) //nolint:gosec // a test file
	return append(out, trailer...)
}

func TestBinaryReadsEveryKind(t *testing.T) {
	date := make([]byte, 9)
	date[0] = 0x33
	binary.BigEndian.PutUint64(date[1:], 0x41c3880000000000) // 655,360,000 s after 2001
	float := make([]byte, 9)
	float[0] = 0x23
	binary.BigEndian.PutUint64(float[1:], 0x3ff8000000000000) // 1.5
	data := bin(
		[]byte{0xd6, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12}, // a dict of six: keys 1-6, values 7-12
		[]byte("\x51a"), []byte("\x51b"), []byte("\x51c"), []byte("\x51d"), []byte("\x51e"), []byte("\x51f"),
		[]byte{0x10, 0xff}, float, date, []byte{0x09}, []byte{0x62, 0x00, 0xe9, 0x00, 0x74}, []byte{0xa1, 1})
	v, err := Decode(data)
	if err != nil {
		t.Fatal(err)
	}
	d, ok := v.(*Dict)
	if !ok {
		t.Fatalf("top is %T", v)
	}
	want := []Value{Integer(255), Real(1.5), Date(appleEpoch.Add(655360000 * time.Second)), Bool(true), String("ét"), Array{String("a")}}
	for i, k := range []string{"a", "b", "c", "d", "e", "f"} {
		if !reflect.DeepEqual(d.Values[k], want[i]) {
			t.Errorf("%s = %#v, want %#v", k, d.Values[k], want[i])
		}
	}
}

// One large string referenced from many places decodes once per reference; the decode stops at its byte budget instead of
// growing to gigabytes.
func TestASharedStringCannotMultiplyPastTheBudget(t *testing.T) {
	big := append([]byte{0x4f, 0x12}, binary.BigEndian.AppendUint32(nil, 200_000)...) // data, 200,000 bytes
	big = append(big, make([]byte, 200_000)...)
	refs := bytes.Repeat([]byte{1}, 100) // an array of 100 references to it: 20 MB decoded
	arr := append([]byte{0xaf, 0x10, 100}, refs...)
	data := []byte("bplist00")
	offs := []uint32{uint32(len(data))} //nolint:gosec // a test file
	data = append(data, arr...)
	offs = append(offs, uint32(len(data))) //nolint:gosec // a test file
	data = append(data, big...)
	table := len(data)
	for _, o := range offs {
		data = binary.BigEndian.AppendUint32(data, o)
	}
	trailer := make([]byte, 32)
	trailer[6], trailer[7] = 4, 1
	binary.BigEndian.PutUint64(trailer[8:], uint64(len(offs)))
	binary.BigEndian.PutUint64(trailer[24:], uint64(table)) //nolint:gosec // a test file
	if _, err := Decode(append(data, trailer...)); err == nil {
		t.Fatal("a 200 KB plist decoded to 20 MB")
	}
}

func TestMalformedInputIsRefused(t *testing.T) {
	deep := strings.Repeat("<array>", maxDepth+2) + strings.Repeat("</array>", maxDepth+2)
	for name, in := range map[string][]byte{
		"too deep XML":               []byte(deep),
		"too large":                  bytes.Repeat([]byte(" "), MaxBytes+1),
		"a key without a value":      []byte("<plist><dict><key>a</key></dict></plist>"),
		"a duplicate key":            []byte("<plist><dict><key>a</key><true/><key>a</key><true/></dict></plist>"),
		"an array that holds itself": bin([]byte{0xa1, 0}),
		"a reference past the table": bin([]byte{0xa1, 9}),
		"a short trailer":            []byte("bplist00\x00"),
		"a string past the end":      bin([]byte{0x5f, 0x10, 0x7f}),
		"bad base64":                 []byte("<plist><data>!!</data></plist>"),
	} {
		t.Run(name, func(t *testing.T) {
			if _, err := Decode(in); err == nil {
				t.Fatal("accepted")
			}
		})
	}
}

func binaryDate(secs float64) []byte {
	date := make([]byte, 9)
	date[0] = 0x33
	binary.BigEndian.PutUint64(date[1:], math.Float64bits(secs))
	return bin(date)
}

// A date past ±292 years from 2001 overflowed time.Duration: 1e10 s after 2001 read as 1708. It reads as the
// date it is; one before year 1, which no plist can write back, is refused.
func TestBinaryDatesFarFrom2001(t *testing.T) {
	v, err := Decode(binaryDate(1e10))
	if err != nil {
		t.Fatal(err)
	}
	got, ok := v.(Date)
	if want := time.Unix(978307200+1e10, 0).UTC(); !ok || !time.Time(got).Equal(want) {
		t.Fatalf("1e10 s after 2001 = %v, want %v", time.Time(got), want)
	}
	if out, err := EncodeXML(v); err != nil || !strings.Contains(string(out), "<date>2317-11-") {
		t.Fatalf("written as %s (%v)", out, err)
	}
	for _, secs := range []float64{-7e10, 1e11 + 1, math.NaN()} {
		if v, err := Decode(binaryDate(secs)); err == nil {
			t.Errorf("%g s after 2001 read as %v", secs, v)
		}
	}
}
