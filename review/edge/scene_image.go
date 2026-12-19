package main

import (
	"bytes"
	"image"
	"image/jpeg"
	"image/png"
	"time"
)

// Photos come from the scene as PNG at the device's pixels: one Wikipedia feed photo was 3.9 MB (MEASURED, wiki-1217b). Before
// the page is sent one, an opaque image over reduceFrom is drawn again no larger than reduceSide on its long side and sent as a
// JPEG, level 1 of the wire. Text and icons (small, or with alpha) keep their exact pixels: as a lossless WebP when that is
// smaller (webp.go), level 2, else the PNG as it came, level 0. The renderer draws an image by its own size (draw.js: uv ×
// width), so a smaller one lands where the larger would.
const (
	reduceFrom    = 48 << 10
	reduceSide    = 828 // a laptop draws the 402-pt screen at 2x at most in practice: 804 px; 3x (1206) buys nothing it can show
	reduceQuality = 75
	reducedLevel  = 1
	packedLevel   = 2        // the same pixels, as a lossless WebP
	packFrom      = 256      // a PNG smaller than this goes as it is: a WebP's own header and codes are ~60 bytes
	reducePixels  = 40 << 20 // a PNG that says it is larger than this is sent as it is, never decoded
	reducers      = 2        // at once, for all feeds: what it costs the host is bounded
	reducePending = 8        // started and not yet collected, of one feed: the goroutines and bytes a dropped feed leaves
)

var reduceSlots = make(chan struct{}, reducers)

type reduced struct {
	im    *sceneImage
	bytes []byte        // nil: send the PNG as it is
	level byte          // bytes' level: reducedLevel or packedLevel
	took  time.Duration // the work, for the edge's own account of what scenes cost it
}

// wantsReduce: worth decoding to see. A PNG with alpha is found out only once decoded.
func wantsReduce(png []byte) bool {
	if len(png) < packFrom {
		return false
	}
	cfg, err := pngConfig(png)
	most := reducePixels
	if len(png) < reduceFrom { // only ever a lossless WebP: never a small PNG that says it is huge
		most = webpPixels
	}
	return err == nil && cfg.Width > 0 && cfg.Height > 0 && cfg.Width*cfg.Height <= most
}

func pngConfig(b []byte) (image.Config, error) { return png.DecodeConfig(bytes.NewReader(b)) }

// reduce runs off the sender's loop. It never fails: what it cannot make smaller goes as it is.
func reduce(im *sceneImage, done chan<- reduced) {
	reduceSlots <- struct{}{}
	defer func() { <-reduceSlots }()
	out, start := reduced{im: im}, time.Now()
	defer func() { out.took = time.Since(start); done <- out }()
	src, err := png.Decode(bytes.NewReader(im.png))
	if err != nil {
		return
	}
	if len(im.png) < reduceFrom || !opaque(src) { // exact: a lossless WebP when it is smaller
		if w := webpLossless(src); w != nil && len(w) < len(im.png) {
			out.bytes, out.level = w, packedLevel
		}
		return
	}
	b := src.Bounds()
	w, h := b.Dx(), b.Dy()
	if long := max(w, h); long > reduceSide {
		w, h = max(1, w*reduceSide/long), max(1, h*reduceSide/long)
	}
	dst := shrinkArea(src, w, h)
	var buf bytes.Buffer
	if jpeg.Encode(&buf, dst, &jpeg.Options{Quality: reduceQuality}) != nil || buf.Len() >= len(im.png) {
		return
	}
	out.bytes, out.level = buf.Bytes(), reducedLevel
}

func opaque(m image.Image) bool {
	if o, ok := m.(interface{ Opaque() bool }); ok {
		return o.Opaque()
	}
	return false
}

// shrinkArea draws an opaque image at w x h (no larger than it is) by the mean of the source pixels under each, so text in a
// photo stays as legible as at that size it can be. The edge keeps no dependencies, so no x/image here.
func shrinkArea(src image.Image, w, h int) *image.RGBA {
	b := src.Bounds()
	sw, sh := b.Dx(), b.Dy()
	dst := image.NewRGBA(image.Rect(0, 0, w, h))
	rgba, _ := src.(*image.RGBA)
	at := func(x, y int) (r, g, bl uint32) {
		if rgba != nil {
			i := rgba.PixOffset(b.Min.X+x, b.Min.Y+y)
			return uint32(rgba.Pix[i]), uint32(rgba.Pix[i+1]), uint32(rgba.Pix[i+2])
		}
		r16, g16, b16, _ := src.At(b.Min.X+x, b.Min.Y+y).RGBA()
		return r16 >> 8, g16 >> 8, b16 >> 8
	}
	for y := range h {
		y0, y1 := y*sh/h, max(y*sh/h+1, (y+1)*sh/h)
		for x := range w {
			x0, x1 := x*sw/w, max(x*sw/w+1, (x+1)*sw/w)
			var r, g, bl, n uint32
			for sy := y0; sy < y1; sy++ {
				for sx := x0; sx < x1; sx++ {
					pr, pg, pb := at(sx, sy)
					r, g, bl, n = r+pr, g+pg, bl+pb, n+1
				}
			}
			i := dst.PixOffset(x, y)
			dst.Pix[i], dst.Pix[i+1], dst.Pix[i+2], dst.Pix[i+3] = uint8(r/n), uint8(g/n), uint8(bl/n), 255 //nolint:gosec // a mean of 8-bit values is at most 255
		}
	}
	return dst
}
