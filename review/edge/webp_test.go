package main

import (
	"bytes"
	"crypto/sha256"
	"encoding/binary"
	"encoding/hex"
	"image"
	"image/color"
	"image/png"
	"math/rand"
	"os"
	"path/filepath"
	"testing"
	"time"
)

// webpFixtures: images that reach every part of the encoder: a pixel, single rows and columns, noise (literals, every
// predictor tried), flat UI (backward references, the cache, simple codes), soft alpha edges, transparent pixels that keep
// their colour, and a gradient (the predictors).
func webpFixtures() map[string]*image.NRGBA {
	r := rand.New(rand.NewSource(7)) //nolint:gosec // test pixels
	out := map[string]*image.NRGBA{}
	mk := func(name string, w, h int, f func(x, y int) color.NRGBA) {
		m := image.NewNRGBA(image.Rect(0, 0, w, h))
		for y := range h {
			for x := range w {
				m.SetNRGBA(x, y, f(x, y))
			}
		}
		out[name] = m
	}
	mk("pixel", 1, 1, func(int, int) color.NRGBA { return color.NRGBA{12, 34, 56, 255} })
	mk("row", 300, 1, func(x, _ int) color.NRGBA { return color.NRGBA{uint8(x), 200, uint8(x * 3), uint8(255 - x/2)} }) //nolint:gosec // test
	mk("column", 1, 300, func(_, y int) color.NRGBA { return color.NRGBA{uint8(y), uint8(y), 9, 255} })                 //nolint:gosec // test
	mk("noise", 37, 29, func(int, int) color.NRGBA {
		return color.NRGBA{uint8(r.Intn(256)), uint8(r.Intn(256)), uint8(r.Intn(256)), uint8(r.Intn(256))} //nolint:gosec // test
	})
	mk("two", 64, 64, func(x, y int) color.NRGBA {
		if (x/8+y/8)%2 == 0 {
			return color.NRGBA{255, 255, 255, 255}
		}
		return color.NRGBA{0, 0, 0, 255}
	})
	mk("clear", 33, 17, func(x, y int) color.NRGBA { return color.NRGBA{uint8(x * 7), uint8(y * 13), uint8(x ^ y), 0} }) //nolint:gosec // test
	mk("gradient", 256, 64, func(x, y int) color.NRGBA { return color.NRGBA{uint8(x), uint8(y * 4), uint8((x + y) / 2), 255} })
	mk("ui", 200, 120, func(x, y int) color.NRGBA {
		bg := color.NRGBA{242, 242, 247, 255}
		// a rounded card with a soft edge, a label's strokes and a divider
		dx, dy := max(20-x, x-179, 0), max(20-y, y-99, 0)
		d := dx*dx + dy*dy
		switch {
		case y == 60 && x > 30 && x < 170:
			return color.NRGBA{198, 198, 200, 255}
		case x >= 10 && x < 190 && y >= 10 && y < 110 && d < 100:
			if y > 30 && y < 40 && x > 30 && x < 120 && (x%6 < 2 || y%5 == 0) {
				return color.NRGBA{0, 0, 0, 230}
			}
			return color.NRGBA{255, 255, 255, 255}
		case x >= 10 && x < 190 && y >= 10 && y < 110 && d < 144:
			return color.NRGBA{255, 255, 255, uint8(255 * (144 - d) / 44)} //nolint:gosec // 0..255
		}
		return bg
	})
	return out
}

// Each fixture's WebP, byte for byte, as libwebp 1.3.2 decoded back to the same pixels (Pillow, 2026-12-19). A change to
// the encoder changes these: decode the new files with libwebp (WEBP_FIXTURES=dir writes them) before taking new digests.
var webpGolden = map[string]string{
	"clear":    "b62a8f8cb1a823d25a8ddc8a54cc90c49fffb295646638777b5592c9fbd642ca",
	"column":   "44a6f2fe7412b5e1f830dc3cf07530f2b7edfcc9d829ee19678db0e5a2ade641",
	"gradient": "6755808540c99acca0b3c0f6824fc43c75252ea325a983331ecb612e2386d7b4",
	"noise":    "9cd549d32b4377fbeac7b03de87e8ee10630a1f72eb8f578685e9b3462e4e5a1",
	"pixel":    "c2da0fffa0f59831e939aef7d62d0a541937c5923d8d9b67292e5c86f3a3bc7f",
	"row":      "3486f467eb6cd30242ff1fba5d9cf8052f1e4f4c54784c3693c53b927d2b3b09",
	"two":      "08806c8f8d59c5148ab3925979fc0d361c28ad67e3c7786acc8f3d25c37859dc",
	"ui":       "b2df51e5dc496b3027e65d9af839fb7dc64f6e32e76befa35341af4de5371968",
}

func TestWebPLosslessGolden(t *testing.T) {
	dir := os.Getenv("WEBP_FIXTURES")
	for name, m := range webpFixtures() {
		w := webpLossless(m)
		if w == nil {
			t.Fatalf("%s: not written", name)
		}
		if string(w[0:4]) != "RIFF" || string(w[8:16]) != "WEBPVP8L" || int(binary.LittleEndian.Uint32(w[4:])) != len(w)-8 ||
			int(binary.LittleEndian.Uint32(w[16:]))+20+int(binary.LittleEndian.Uint32(w[16:]))&1 != len(w) || w[20] != 0x2f {
			t.Fatalf("%s: header % x", name, w[:min(len(w), 25)])
		}
		bits := binary.LittleEndian.Uint32(w[21:])
		if b := m.Bounds(); int(bits&0x3fff)+1 != b.Dx() || int(bits>>14&0x3fff)+1 != b.Dy() {
			t.Fatalf("%s: size bits %x for %v", name, bits, b)
		}
		sum := sha256.Sum256(w)
		got := hex.EncodeToString(sum[:])
		if dir != "" {
			var p bytes.Buffer
			_ = png.Encode(&p, m)
			_ = os.WriteFile(filepath.Join(dir, name+".png"), p.Bytes(), 0o600)
			_ = os.WriteFile(filepath.Join(dir, name+".webp"), w, 0o600)
			t.Logf("%q: %q,", name, got)
			continue
		}
		if webpGolden[name] != got {
			t.Errorf("%s: %s, want %s", name, got, webpGolden[name])
		}
	}
}

func TestWebPPrefixCodes(t *testing.T) {
	for v := 1; v <= 1<<20; v++ { // the decoder's reading of each, RFC 9649 5.2.2
		sym, nb, ex := prefixOf(v)
		got := sym + 1
		if sym >= 4 {
			eb := (sym - 2) >> 1
			if uint(eb) != nb {
				t.Fatalf("%d: %d extra bits, the decoder reads %d", v, nb, eb)
			}
			got = (2+sym&1)<<eb + int(ex) + 1
		} else if nb != 0 {
			t.Fatalf("%d: extra bits on a short code", v)
		}
		if got != v || sym >= 40 || ex >= 1<<nb {
			t.Fatalf("%d: symbol %d extra %d/%d reads back as %d", v, sym, ex, nb, got)
		}
	}
	if distCode(402, 402) != 1 || distCode(1, 402) != 2 || distCode(2, 402) != 122 || distCode(1, 1) != 1 {
		t.Fatal("distance codes")
	}
}

func TestWebPCodeLengths(t *testing.T) {
	r := rand.New(rand.NewSource(3)) //nolint:gosec // test counts
	for i := range 400 {
		limit := []int{7, 15}[i%2]
		n := 2 + r.Intn([]int{18, 1303}[i%2]) // the code-length code's 19 symbols; the largest alphabet, green with a cache
		counts := make([]uint32, n)
		for s := range counts {
			if r.Intn(3) > 0 {
				counts[s] = uint32(r.ExpFloat64() * float64(1+r.Intn(1<<r.Intn(20)))) //nolint:gosec // test
			}
		}
		lens, used, kraft := huffLengths(counts, limit), 0, 0.0
		for s, l := range lens {
			if (counts[s] > 0) != (l > 0) || int(l) > limit {
				t.Fatalf("case %d: symbol %d count %d length %d (limit %d)", i, s, counts[s], l, limit)
			}
			if l > 0 {
				used++
				kraft += 1 / float64(int(1)<<l)
			}
		}
		if used > 1 && kraft != 1 { // a decoder refuses a code that is not complete
			t.Fatalf("case %d: Kraft sum %v", i, kraft)
		}
	}
}

func TestWebPRefuses(t *testing.T) {
	half := image.NewRGBA(image.Rect(0, 0, 4, 4))
	half.Pix[3] = 128 // premultiplied with alpha: its straight colours are not exact
	for name, m := range map[string]image.Image{
		"gray":          image.NewGray(image.Rect(0, 0, 4, 4)),
		"16-bit":        image.NewNRGBA64(image.Rect(0, 0, 4, 4)),
		"premultiplied": half,
		"wide":          &image.NRGBA{Rect: image.Rect(0, 0, webpSide+1, 1)},
		"many":          &image.NRGBA{Rect: image.Rect(0, 0, 4096, 1025)},
		"empty":         image.NewNRGBA(image.Rect(0, 0, 0, 0)),
	} {
		if webpLossless(m) != nil {
			t.Errorf("%s: written", name)
		}
	}
	opaque := image.NewRGBA(image.Rect(0, 0, 4, 4))
	for i := 3; i < len(opaque.Pix); i += 4 {
		opaque.Pix[i] = 255
	}
	if webpLossless(opaque) == nil {
		t.Error("an opaque RGBA (Go's PNG decoder, no alpha channel) not written")
	}
	sub := webpFixtures()["ui"].SubImage(image.Rect(50, 20, 90, 70))
	if w := webpLossless(sub); w == nil || binary.LittleEndian.Uint32(w[21:])&0x3fff != 39 {
		t.Error("a sub-image is written at its own bounds")
	}
}

// The edge sends an image with alpha, or a small one, as a lossless WebP when that is smaller (level 2); an opaque photo
// still as a JPEG (level 1); a PNG under packFrom as it came.
func TestReduceLevels(t *testing.T) {
	enc := func(m image.Image) []byte {
		var b bytes.Buffer
		if err := png.Encode(&b, m); err != nil {
			t.Fatal(err)
		}
		return b.Bytes()
	}
	run := func(body []byte) reduced {
		done := make(chan reduced, 1)
		reduce(&sceneImage{png: body}, done)
		select {
		case r := <-done:
			return r
		case <-time.After(10 * time.Second):
			t.Fatal("reduce never answered")
		}
		return reduced{}
	}
	ui := enc(webpFixtures()["ui"])
	if !wantsReduce(ui) {
		t.Fatal("a UI bitmap is not looked at")
	}
	if r := run(ui); r.level != packedLevel || len(r.bytes) == 0 || len(r.bytes) >= len(ui) || string(r.bytes[8:16]) != "WEBPVP8L" {
		t.Fatalf("ui: level %d, %d bytes (PNG %d)", r.level, len(r.bytes), len(ui))
	}
	photo := secNoisePNG(t, 1)
	if r := run(photo); r.level != reducedLevel || !bytes.HasPrefix(r.bytes, []byte{0xff, 0xd8}) {
		t.Fatalf("photo: level %d", r.level)
	}
	if tiny := enc(webpFixtures()["pixel"]); wantsReduce(tiny) {
		t.Fatalf("a %d-byte PNG is looked at", len(tiny))
	}
	flat := enc(image.NewNRGBA(image.Rect(0, 0, 4096, 1025))) // a small PNG that says it is huge: never decoded
	if len(flat) >= reduceFrom || wantsReduce(flat) {
		t.Fatalf("a %d-byte PNG of %d pixels is looked at", len(flat), 4096*1025)
	}
	if r := run(enc(webpFixtures()["noise"])); r.bytes != nil && r.level != packedLevel { // noise: WebP only if smaller
		t.Fatalf("noise: level %d", r.level)
	}
}
