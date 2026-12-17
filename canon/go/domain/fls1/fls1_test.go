package fls1

import (
	"bytes"
	"embed"
	"errors"
	"flag"
	"strings"
	"testing"
)

// The fixtures are embedded: the domain reads no files (archtest). After an intended change, print a route's golden with
// go test ./domain/fls1 -count=1 -v -run TestPrintGolden -fls1-golden ROUTE | sed -n 's/^    {/{/p' > domain/fls1/testdata/ROUTE.golden.jsonl
//
//go:embed testdata
var testdata embed.FS

// routes are the ParityLab fixture traces (docs/scene/FLS1.md, fixtures): placeholders for every image, no system UI.
var routes = []string{"spring-curves", "drag-coast", "push-pop", "sheet-detent", "glass-overlap"}

var goldenRoute = flag.String("fls1-golden", "", "print this route's canonical golden lines on stdout")

// TestPrintGolden prints one route's golden (see the testdata comment above); it does nothing without -fls1-golden.
func TestPrintGolden(t *testing.T) {
	if *goldenRoute == "" {
		t.Skip("no -fls1-golden route")
	}
	out := t.Output()
	for _, f := range readRoute(t, *goldenRoute) {
		_, _ = out.Write(append(Canonical(f.Message), '\n'))
	}
}

func readRoute(t testing.TB, route string) []Frame {
	t.Helper()
	b, err := testdata.ReadFile("testdata/" + route + ".fls1")
	if err != nil {
		t.Fatal(err)
	}
	frames, _, err := ReadTrace(b, nil)
	if err != nil {
		t.Fatalf("%s: %v", route, err)
	}
	return frames
}

// Every fixture decodes, re-encodes to the same bytes, and its canonical view is the golden the viewer's tests also read.
func TestFixturesRoundTripAndMatchTheirGoldens(t *testing.T) {
	for _, route := range routes {
		t.Run(route, func(t *testing.T) {
			frames := readRoute(t, route)
			var canon bytes.Buffer
			for i, f := range frames {
				again, err := AppendMessage(nil, f.Message)
				if err != nil {
					t.Fatalf("message %d: encode: %v", i, err)
				}
				if !bytes.Equal(again, f.Raw) {
					t.Fatalf("message %d (%#x): re-encoded bytes differ", i, uint8(f.Message.tag()))
				}
				canon.Write(Canonical(f.Message))
				canon.WriteByte('\n')
			}
			want, err := testdata.ReadFile("testdata/" + route + ".golden.jsonl")
			if err != nil {
				t.Fatal(err)
			}
			if !bytes.Equal(canon.Bytes(), want) {
				got, wantLines := strings.Split(canon.String(), "\n"), strings.Split(string(want), "\n")
				for i := range min(len(got), len(wantLines)) {
					if got[i] != wantLines[i] {
						t.Fatalf("line %d differs from the golden:\n got %.300s\nwant %.300s", i+1, got[i], wantLines[i])
					}
				}
				t.Fatalf("%d lines, golden has %d (an intended change: see TestPrintGolden)", len(got), len(wantLines))
			}
		})
	}
}

func TestCapsRefuseBeforeAllocating(t *testing.T) {
	small := DefaultLimits
	small.Kids, small.String, small.Ops, small.FrameBytes = 4, 8, 2, 64
	cases := map[string][]byte{
		"kids over the cap":   {byte(TagCommit), 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, OpKids, 7, 5},
		"string over the cap": {byte(TagBye), 9, 'a', 'b', 'c', 'd', 'e', 'f', 'g', 'h', 'i'},
		"ops over the cap":    {byte(TagCommit), 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 3},
		"huge op count":       {byte(TagCommit), 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0xff, 0xff, 0xff, 0x0f},
		"non-minimal varint":  {byte(TagFeatures), 0x81, 0x00},
		"unknown tag":         {0x7e},
		"unknown group":       {byte(TagCommit), 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, OpProps, 1, 0x80, 0x80, 0x80, 0x80, 0x02},
		"bad utf-8":           {byte(TagBye), 2, 0xc3, 0x28},
		"too large":           append([]byte{byte(TagBye), 64}, bytes.Repeat([]byte{'a'}, 64)...),
		"explicit zero seq":   {byte(TagText), 1, 'a', 0},
	}
	for name, b := range cases {
		if _, err := Decode(b, &small); !errors.Is(err, ErrFormat) {
			t.Errorf("%s: %v", name, err)
		}
	}
	var f Framer
	if _, err := f.Feed([]byte{0xff, 0xff, 0xff, 0xff}); !errors.Is(err, ErrFormat) {
		t.Errorf("a 4 GiB frame length: %v", err)
	}
}

// The v1.1 messages round-trip; their appended fields are left out when zero, so v1.0 bytes still decode.
func TestInputMessagesRoundTrip(t *testing.T) {
	msgs := []Message{
		Hello{Major: 1, Minor: 1, Width: 402, Height: 874, Scale: 3, Media: 12.5, Features: 1, Device: "d", Inputs: InputTouch | InputKey},
		Hello{Major: 1, Width: 402, Height: 874, Scale: 3, Media: 1, Features: 1},
		Touch{Phase: TouchMoved, Finger: 1, X: 10.5, Y: 20.25, ViewerTime: 3.5, InputSeq: 7},
		Touch{Phase: TouchBegan, X: 1, Y: 2},
		Key{Down: true, Name: "shift", InputSeq: 9},
		Text{Text: "héllo", InputSeq: 10},
		Button{Button: ButtonLock, Action: ActionPress, InputSeq: 11},
		Rotate{Orientation: LandscapeLeft, InputSeq: 12},
		Ping{ID: 4, ViewerTime: 99.25},
		Clock{Media: 5, MonoNS: 6, TimeScale: 1, Orientation: LandscapeRight},
		Pong{ID: 4, ViewerTime: 99.25, Media: 1234.5},
		InputAck{InputSeq: 7, Media: 1234.5, Status: AckDone},
		Features{Bits: FeatureScene | FeatureMatchAnimations},
		Resync{LastSeq: 3, Why: "gap"},
		RawImage{Hash: ImageHash(FormatA8, 2, 1, []byte{1, 2}), Format: FormatA8, W: 2, H: 1, Pixels: []byte{1, 2}},
		Tile{TileID: 3, Media: 2, Codec: CodecRaw, W: 1, H: 1, Bytes: []byte{1, 2, 3, 4}},
	}
	for _, m := range msgs {
		b, err := AppendFrame(nil, m)
		if err != nil {
			t.Fatalf("%T: %v", m, err)
		}
		var f Framer
		got, err := f.Feed(b)
		if err != nil || len(got) != 1 {
			t.Fatalf("%T: %v", m, err)
		}
		if !bytes.Equal(Canonical(got[0].Message), Canonical(m)) {
			t.Fatalf("%T: %s != %s", m, Canonical(got[0].Message), Canonical(m))
		}
	}
	// A v1.0 HELLO (no inputs field) is the same bytes as a v1.1 HELLO with no inputs.
	b, _ := AppendMessage(nil, Hello{Major: 1, Width: 1, Height: 1, Scale: 1})
	if want := 1 + 2 + 2 + 12 + 8 + 8 + 1 + 1; len(b) != want {
		t.Fatalf("HELLO without inputs is %d bytes, want %d", len(b), want)
	}
}

func TestImageHashIsTheSpecs(t *testing.T) {
	// SPEC section 6 (the same value as the reference encoder, proto fls1.py image_hash): SHA-256("FLI1" + u8 format + u32 LE w + u32 LE h + pixels)[:16], over a 1x1 opaque red RGBA8 image.
	if got := ImageHash(FormatRGBA8, 1, 1, []byte{255, 0, 0, 255}).String(); got != "f271f4e2703daa8651083c3801a999ed" {
		t.Fatalf("hash %s", got)
	}
}

// FuzzDecode: no input panics, and whatever decodes re-encodes to the same bytes.
// Run: go test ./domain/fls1 -run '^$' -fuzz FuzzDecode -fuzztime 2m
func FuzzDecode(f *testing.F) {
	for _, route := range []string{"spring-curves", "sheet-detent", "glass-overlap"} {
		for i, fr := range readRoute(f, route) {
			if i < 40 || i%17 == 0 {
				f.Add(fr.Raw)
			}
		}
	}
	f.Fuzz(func(t *testing.T, b []byte) {
		m, err := Decode(b, nil)
		if err != nil {
			if !errors.Is(err, ErrFormat) {
				t.Fatalf("error outside ErrFormat: %v", err)
			}
			return
		}
		again, err := AppendMessage(nil, m)
		if err != nil {
			t.Fatalf("decoded but cannot re-encode: %v", err)
		}
		if !bytes.Equal(again, b) {
			t.Fatalf("re-encoded bytes differ")
		}
		_ = Canonical(m)
	})
}
