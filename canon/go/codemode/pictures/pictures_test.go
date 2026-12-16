package pictures

import (
	"bytes"
	"compress/zlib"
	"encoding/base64"
	"encoding/binary"
	"encoding/json"
	"errors"
	"hash/crc32"
	"math/rand/v2"
	"runtime"
	"strings"
	"testing"

	"frostline/codemode/runjson"
)

// picture is a UI-like RGBA frame (test_mcp_images.picture): a flat page with bars of noisy colour, so a 402x874 one is hundreds
// of KB, and its PNG as frostline_record.png writes it (level 1).
func picture(w, h int, seed uint64) []byte {
	rnd := rand.New(rand.NewPCG(seed, seed)) // #nosec G404 -- a test picture
	rgba := bytes.Repeat([]byte{0xf2, 0xf2, 0xf7, 0xff}, w*h)
	for y := range h - 1 {
		if (y/6)%2 == 1 {
			continue
		}
		for i := (y*w + 10) * 4; i < (y*w+w-10)*4; i++ {
			rgba[i] = byte(rnd.Uint32())
		}
	}
	for i := 3; i < len(rgba); i += 4 {
		rgba[i] = 0xff
	}
	return EncodePNG(rgba, w, h, 1)
}

func TestASmallPictureGoesInAsItIs(t *testing.T) {
	png := picture(60, 120, 0)
	out, note := FitPNG(png, len(png)+1)
	if !bytes.Equal(out, png) || len(note) != 2 || note["inline"] != true || note["bytes"] != number(len(png)) {
		t.Fatalf("got %d bytes, note %s", len(out), runjson.Encode(note))
	}
}

func TestABigOneIsShrunkByAWholeFactorUntilItFitsAndSaysSo(t *testing.T) {
	png := picture(402, 874, 0)
	limit := len(png) / 3
	out, note := FitPNG(png, limit)
	if out == nil || len(out) > limit {
		t.Fatalf("got %d bytes for a %d byte cap: %s", len(out), limit, runjson.Encode(note))
	}
	if got := string(runjson.Encode(note["scaled_from"])); got != "[402,874]" {
		t.Errorf("scaled_from %s", got)
	}
	pic, err := DecodePNG(out)
	if err != nil {
		t.Fatal(err)
	}
	scaled := note["scaled_to"].([]any) //nolint:forcetypeassert // the note's shape
	if !bytes.Equal(runjson.Encode(scaled), runjson.Encode([]any{number(pic.W), number(pic.H)})) || pic.W >= 402 {
		t.Errorf("scaled_to %v, decoded %d x %d", scaled, pic.W, pic.H)
	}
	if note["original_bytes"] != number(len(png)) || note["inline"] != true {
		t.Errorf("note %s", runjson.Encode(note))
	}
}

func TestOneThatCannotFitIsNotInlinedAndTheNoteSaysWhy(t *testing.T) {
	png := picture(402, 874, 0)
	out, note := FitPNG(png, 300)
	why, _ := note["why"].(string)
	if out != nil || note["inline"] != false || !strings.Contains(why, "still over") || !strings.HasSuffix(why, "at 1/8") {
		t.Fatalf("got %d bytes, note %s", len(out), runjson.Encode(note))
	}
}

func TestAFileThatIsNotAPNGIsNotInlined(t *testing.T) {
	for _, data := range [][]byte{[]byte("GIF89a...."), nil} {
		if out, note := FitPNG(data, 0); out != nil || note["inline"] != false || note["why"] != "not a PNG" {
			t.Errorf("%q: %s", data, runjson.Encode(note))
		}
	}
	// A PNG over the cap that cannot be decoded says so rather than being dropped silently.
	junk := append([]byte(pngMagic), bytes.Repeat([]byte{1}, 40000)...)
	if out, note := FitPNG(junk, 1<<14); out != nil || !strings.Contains(note["why"].(string), "cannot be shrunk here") { //nolint:forcetypeassert // the note's shape
		t.Errorf("junk: %s", runjson.Encode(note))
	}
}

func TestTheCapComesFromTheEnvironment(t *testing.T) {
	for _, c := range []struct {
		value string
		want  int
	}{{"", 1 << 20}, {"100", 1 << 14}, {"\t2_000_000\n", 2_000_000}, {"+70000", 70000}, {"x", 1 << 20}, {"1__0", 1 << 20}} {
		t.Setenv(ImageCapEnv, c.value)
		if got := ImageCap(); got != c.want {
			t.Errorf("%q: cap %d, want %d", c.value, got, c.want)
		}
	}
}

func TestTheImageBlockIsTheMCPContentBlock(t *testing.T) {
	block := ImageBlock([]byte("\x89PNG"))
	var got map[string]string
	if err := json.Unmarshal(block, &got); err != nil {
		t.Fatal(err)
	}
	if got["type"] != "image" || got["mimeType"] != "image/png" || got["data"] != base64.StdEncoding.EncodeToString([]byte("\x89PNG")) {
		t.Errorf("block %s", block)
	}
	if !strings.HasPrefix(string(block), `{"type":"image","data":`) {
		t.Errorf("keys out of Python's order: %s", block)
	}
}

func TestAFrameSurvivesTheWriterAndTheReader(t *testing.T) {
	w, h := 402, 874
	raw := bytes.Repeat([]byte{250, 250, 250, 255}, w*h)
	for y := 200; y < 230; y++ {
		for x := 10; x < 60; x++ {
			copy(raw[(y*w+x)*4:], []byte{255, 0, 0, 255})
		}
	}
	got, err := DecodePNG(EncodePNG(raw, w, h, 1))
	if err != nil || got.W != w || got.H != h || !bytes.Equal(got.Pix, raw) {
		t.Fatalf("round trip: %v", err)
	}
	if !bytes.Contains(EncodePNG(raw, w, h, 6), []byte(srgbChunk)) {
		t.Error("the picture is not tagged sRGB")
	}
}

func TestPNGFiltersAndRGBAreReadAndNonsenseIsRefused(t *testing.T) {
	chunk := func(kind string, body []byte) []byte {
		out := binary.BigEndian.AppendUint32(nil, uint32(len(body))) // #nosec G115 -- a test chunk
		out = append(out, kind...)
		out = append(out, body...)
		return binary.BigEndian.AppendUint32(out, crc32.ChecksumIEEE(append([]byte(kind), body...)))
	}
	w, h := 4, 4
	var rows []byte
	prev := make([]byte, w*3)
	for y := range h {
		line := make([]byte, w*3)
		for x := range w {
			for c := range 3 {
				line[x*3+c] = byte((y*40 + x*10 + c) % 256)
			}
		}
		f := y % 5
		enc := make([]byte, len(line))
		for i := range line {
			a, b, c := 0, int(prev[i]), 0
			if i >= 3 {
				a, c = int(line[i-3]), int(prev[i-3])
			}
			paeth := c
			if absInt(b-c) <= absInt(a-c) && absInt(b-c) <= absInt(a+b-2*c) {
				paeth = a
			} else if absInt(a-c) <= absInt(a+b-2*c) {
				paeth = b
			}
			pred := []int{0, a, b, (a + b) >> 1, paeth}[f]
			enc[i] = byte((int(line[i]) - pred) & 255)
		}
		rows = append(rows, byte(f))
		rows = append(rows, enc...)
		prev = line
	}
	var packed bytes.Buffer
	zw := zlib.NewWriter(&packed)
	_, _ = zw.Write(rows)
	_ = zw.Close()
	header := binary.BigEndian.AppendUint32(nil, uint32(w))   // #nosec G115 -- a test size
	header = binary.BigEndian.AppendUint32(header, uint32(h)) // #nosec G115 -- a test size
	header = append(header, 8, 2, 0, 0, 0)
	data := append([]byte(pngMagic), chunk("IHDR", header)...)
	data = append(data, chunk("IDAT", packed.Bytes())...)
	data = append(data, chunk("IEND", nil)...)
	got, err := DecodePNG(data)
	if err != nil || got.W != w || got.H != h || len(got.Pix) != w*h*4 || !bytes.Equal(got.Pix[:4], []byte{0, 1, 2, 255}) {
		t.Fatalf("decoded %+v, %v", got, err)
	}
	for _, bad := range [][]byte{nil, []byte("not a png"), data[:30], append([]byte(pngMagic), make([]byte, 40)...)} {
		if _, err := DecodePNG(bad); !errors.Is(err, ErrUnreadable) {
			t.Errorf("%q: %v", bad, err)
		}
	}
	huge := append([]byte(pngMagic), chunk("IHDR", []byte{0, 0, 16, 0, 0, 0, 16, 0, 8, 6, 0, 0, 0})...)
	if _, err := DecodePNG(huge); !errors.Is(err, ErrTooBig) || !strings.Contains(err.Error(), "4096 x 4096 (16777216 pixels)") {
		t.Errorf("a 4096 x 4096 picture: %v", err)
	}
}

// rgbaPNG is a PNG whose header says w x h RGBA and whose IDAT is zeros (filter 0 rows) of payload bytes, inflated.
func rgbaPNG(t *testing.T, w, h, payload int) []byte {
	t.Helper()
	chunk := func(kind string, body []byte) []byte {
		out := binary.BigEndian.AppendUint32(nil, uint32(len(body))) // #nosec G115 -- a test chunk
		out = append(out, kind...)
		out = append(out, body...)
		return binary.BigEndian.AppendUint32(out, crc32.ChecksumIEEE(append([]byte(kind), body...)))
	}
	var packed bytes.Buffer
	zw, err := zlib.NewWriterLevel(&packed, zlib.BestCompression)
	if err != nil {
		t.Fatal(err)
	}
	zeros := make([]byte, 1<<20)
	for left := payload; left > 0; left -= len(zeros) {
		_, _ = zw.Write(zeros[:min(left, len(zeros))])
	}
	_ = zw.Close()
	header := binary.BigEndian.AppendUint32(nil, uint32(w))   // #nosec G115 -- a test size
	header = binary.BigEndian.AppendUint32(header, uint32(h)) // #nosec G115 -- a test size
	header = append(header, 8, 6, 0, 0, 0)
	data := append([]byte(pngMagic), chunk("IHDR", header)...)
	data = append(data, chunk("IDAT", packed.Bytes())...)
	return append(data, chunk("IEND", nil)...)
}

// test_lookdiff.Bombs: a small file whose pixels inflate far past what its header says is refused, and so is one a byte short.
func TestASmallFileThatInflatesFarPastItsHeaderIsRefused(t *testing.T) {
	const w, h = 400, 800
	want := h * (w*4 + 1)
	bomb := rgbaPNG(t, w, h, 64<<20) // 64 MB of pixels under a header that says 1.3 MB
	if len(bomb) > 1<<20 {
		t.Fatalf("the bomb is %d bytes, not a small file", len(bomb))
	}
	for name, data := range map[string][]byte{"bomb": bomb, "a byte short": rgbaPNG(t, w, h, want-1), "short": rgbaPNG(t, 10, 10, 10)} {
		if pic, err := DecodePNG(data); pic != nil || !errors.Is(err, ErrUnreadable) {
			t.Errorf("%s: decoded %v, %v", name, pic != nil, err)
		}
	}
	if pic, err := DecodePNG(rgbaPNG(t, w, h, want)); err != nil || pic.W != w || pic.H != h {
		t.Fatalf("the exact payload: %v", err)
	}
}

// pngOf is a PNG of the given IHDR size (8-bit RGBA) over IDAT: no CRCs, which the reader does not check.
func pngOf(w, h uint32, idat []byte) []byte {
	var out bytes.Buffer
	out.WriteString(pngMagic)
	chunk := func(kind string, body []byte) {
		_ = binary.Write(&out, binary.BigEndian, uint32(len(body))) // #nosec G115 -- a test's small chunk
		out.WriteString(kind)
		out.Write(body)
		out.Write([]byte{0, 0, 0, 0})
	}
	header := binary.BigEndian.AppendUint32(binary.BigEndian.AppendUint32(nil, w), h)
	chunk("IHDR", append(header, 8, 6, 0, 0, 0))
	chunk("IDAT", idat)
	chunk("IEND", nil)
	return out.Bytes()
}

// SEC-3192 F5: a take frame's header is not trusted for an allocation. One that claims 16384 x 16384 over a few bytes of data is
// refused having asked for about what the data holds, never the gigabyte the header names; a frame whose data is whole reads.
func TestAFrameHeaderNeverSizesAnAllocation(t *testing.T) {
	var small bytes.Buffer
	zw := zlib.NewWriter(&small)
	_, _ = zw.Write(make([]byte, 4096))
	_ = zw.Close()
	var before, after runtime.MemStats
	runtime.GC()
	runtime.ReadMemStats(&before)
	_, err := DecodeFrame(pngOf(16384, 16384, small.Bytes()))
	runtime.ReadMemStats(&after)
	if !errors.Is(err, ErrUnreadable) {
		t.Fatalf("a frame with too little data: %v", err)
	}
	if allocated := after.TotalAlloc - before.TotalAlloc; allocated > 1<<20 {
		t.Fatalf("a header of 16384 x 16384 over 4 KiB of pixels allocated %d MiB", allocated>>20)
	}
	var whole bytes.Buffer
	zw = zlib.NewWriter(&whole)
	_, _ = zw.Write(bytes.Repeat(append([]byte{0}, 1, 2, 3, 4, 5, 6, 7, 8), 2)) // two rows of two RGBA pixels, filter 0
	_ = zw.Close()
	pic, err := DecodeFrame(pngOf(2, 2, whole.Bytes()))
	if err != nil || pic.W != 2 || pic.H != 2 || !bytes.Equal(pic.Pix[:8], []byte{1, 2, 3, 4, 5, 6, 7, 8}) {
		t.Fatalf("a whole frame: %+v %v", pic, err)
	}
	zw = zlib.NewWriter(&whole)
	whole.Reset()
	_, _ = zw.Write(make([]byte, 19)) // one byte more than 2 x 2 holds: a bomb
	_ = zw.Close()
	if _, err = DecodeFrame(pngOf(2, 2, whole.Bytes())); !errors.Is(err, ErrUnreadable) {
		t.Fatalf("more data than the header: %v", err)
	}
}
