package observe

import (
	"math"
	"strconv"
)

// The images Python's OCR hands Tesseract (frostline_ocr._images, the PIL branch the kit installs python3-pil for): the frame
// upscaled 3x with Pillow's Lanczos resampling, then two 8-bit images of it, grayscale and a local-contrast image (each pixel's
// largest colour difference from a 30 px box blur, inverted, autocontrast with 1% cut at each end), on which light text on a
// coloured button reads as dark text on white. The arithmetic is Pillow 10.2's fixed point (Resample.c, BoxBlur.c, Convert.c,
// ImageOps.autocontrast), so the bytes are Python's (ocr_oracle.json's images).

// OCRScale is how many times the frame is upscaled before Tesseract reads it.
const OCRScale = 3

// ocrBlurRadius is the box blur's radius in upscaled pixels.
const ocrBlurRadius = 30

// OCRImage is one 8-bit image of the upscaled frame; Tag names it in its passes ("g" grayscale, "c" local contrast).
type OCRImage struct {
	Tag           string
	Gray          []byte
	Width, Height int
}

// PGM is the image as the binary PGM file Python writes for Tesseract.
func (im *OCRImage) PGM() []byte {
	header := "P5\n" + strconv.Itoa(im.Width) + " " + strconv.Itoa(im.Height) + "\n255\n"
	return append([]byte(header), im.Gray...)
}

// OCRImages are the grayscale and local-contrast images of an RGBA frame of width x height points, in Python's order.
func OCRImages(rgba []byte, width, height int) []OCRImage {
	w, h := width*OCRScale, height*OCRScale
	up := resizeLanczos(rgbOf(rgba, width, height), width, height, w, h)
	blur := boxBlurRGB(up, w, h, ocrBlurRadius)
	gray, contrast := make([]byte, w*h), make([]byte, w*h)
	for i := range w * h {
		r, g, b := up[3*i], up[3*i+1], up[3*i+2]
		gray[i] = byte((int(r)*19595 + int(g)*38470 + int(b)*7471 + 0x8000) >> 16)
		d := max(absDiff(r, blur[3*i]), absDiff(g, blur[3*i+1]), absDiff(b, blur[3*i+2]))
		contrast[i] = 255 - d
	}
	autocontrast(contrast, 1)
	return []OCRImage{{Tag: "g", Gray: gray, Width: w, Height: h}, {Tag: "c", Gray: contrast, Width: w, Height: h}}
}

func rgbOf(rgba []byte, width, height int) []byte {
	out := make([]byte, 3*width*height)
	for i := range width * height {
		copy(out[3*i:3*i+3], rgba[4*i:4*i+3])
	}
	return out
}

func absDiff(a, b byte) byte {
	if a > b {
		return a - b
	}
	return b - a
}

// resamplePrecision is Pillow's PRECISION_BITS for 8-bit images (32 - 8 - 2).
const resamplePrecision = 22

func lanczos(x float64) float64 {
	if -3.0 <= x && x < 3.0 {
		return sinc(x) * sinc(x/3)
	}
	return 0.0
}

func sinc(x float64) float64 {
	if x == 0.0 {
		return 1.0
	}
	x *= math.Pi
	return math.Sin(x) / x
}

// resampleCoeffs is Pillow's precompute_coeffs and normalize_coeffs_8bpc for a whole axis (box 0..inSize): for each output
// pixel, the first input pixel, how many it reads, and the fixed-point weights (ksize per pixel).
func resampleCoeffs(inSize, outSize int) (bounds []int, weights []int32, ksize int) {
	scale := float64(float32(inSize)) / float64(outSize)
	filterscale := max(scale, 1.0)
	support := 3.0 * filterscale
	ksize = int(math.Ceil(support))*2 + 1
	bounds, weights = make([]int, 2*outSize), make([]int32, outSize*ksize)
	k := make([]float64, ksize)
	for xx := range outSize {
		center := (float64(xx) + 0.5) * scale
		ww, ss := 0.0, 1.0/filterscale
		xmin := max(int(center-support+0.5), 0)
		xmax := min(int(center+support+0.5), inSize) - xmin
		for x := range ksize {
			k[x] = 0
		}
		for x := range xmax {
			w := lanczos((float64(x+xmin) - center + 0.5) * ss)
			k[x] = w
			ww += w
		}
		for x := range xmax {
			if ww != 0.0 {
				k[x] /= ww
			}
		}
		for x := range ksize {
			// float64() rounds the product before the add: Go may fuse x*y+z (arm64 does), and Pillow's C does not.
			if scaled := float64(k[x] * (1 << resamplePrecision)); k[x] < 0 {
				weights[xx*ksize+x] = int32(-0.5 + scaled)
			} else {
				weights[xx*ksize+x] = int32(0.5 + scaled)
			}
		}
		bounds[2*xx], bounds[2*xx+1] = xmin, xmax
	}
	return bounds, weights, ksize
}

func clip8(v int32) byte {
	v >>= resamplePrecision
	if v < 0 {
		return 0
	}
	if v > 255 {
		return 255
	}
	return byte(v)
}

// resizeLanczos is Pillow's ImagingResample of an RGB image with the Lanczos filter: a horizontal pass over the rows the
// vertical pass reads, then the vertical pass.
func resizeLanczos(rgb []byte, inW, inH, outW, outH int) []byte {
	hb, hk, hks := resampleCoeffs(inW, outW)
	vb, vk, vks := resampleCoeffs(inH, outH)
	first, last := vb[0], vb[2*outH-2]+vb[2*outH-1]
	rows := last - first
	temp := make([]byte, 3*outW*rows)
	for yy := range rows {
		src := rgb[3*inW*(yy+first):]
		for xx := range outW {
			xmin, xmax, k := hb[2*xx], hb[2*xx+1], hk[xx*hks:]
			for c := range 3 {
				ss := int32(1 << (resamplePrecision - 1))
				for x := range xmax {
					ss += int32(src[3*(x+xmin)+c]) * k[x]
				}
				temp[3*(yy*outW+xx)+c] = clip8(ss)
			}
		}
	}
	out := make([]byte, 3*outW*outH)
	for yy := range outH {
		ymin, ymax, k := vb[2*yy]-first, vb[2*yy+1], vk[yy*vks:]
		for xx := range outW {
			for c := range 3 {
				ss := int32(1 << (resamplePrecision - 1))
				for y := range ymax {
					ss += int32(temp[3*((y+ymin)*outW+xx)+c]) * k[y]
				}
				out[3*(yy*outW+xx)+c] = clip8(ss)
			}
		}
	}
	return out
}

// boxBlurRGB is Pillow's ImagingBoxBlur with one pass and the same radius on both axes: each row, then each column (Pillow
// transposes and blurs rows again, which is the same arithmetic).
func boxBlurRGB(rgb []byte, w, h, radius int) []byte {
	out := make([]byte, len(rgb))
	line := make([]byte, 3*max(w, h))
	blurred := make([]byte, 3*max(w, h))
	for y := range h {
		boxBlurLine(blurred[:3*w], rgb[3*w*y:3*w*(y+1)], radius)
		copy(out[3*w*y:], blurred[:3*w])
	}
	for x := range w {
		for y := range h {
			copy(line[3*y:3*y+3], out[3*(y*w+x):3*(y*w+x)+3])
		}
		boxBlurLine(blurred[:3*h], line[:3*h], radius)
		for y := range h {
			copy(out[3*(y*w+x):3*(y*w+x)+3], blurred[3*y:3*y+3])
		}
	}
	return out
}

// boxBlurLine is ImagingLineBoxBlur32 over one line of RGB pixels: a running sum of 2r+1 pixels (the edge pixel repeated
// beyond the line) in 24-bit fixed point.
func boxBlurLine(out, in []byte, radius int) {
	size := len(in) / 3
	lastx := size - 1
	ww := uint32(float32(1<<24) / (float32(float32(radius)*2) + 1))
	fw := ((1 << 24) - uint32(radius*2+1)*ww) / 2 //nolint:gosec // the blur's radius, 30
	edgeA, edgeB := min(radius+1, size), max(size-radius-1, 0)
	lead, tail := uint32(radius+1), uint32(radius-edgeA+1) //nolint:gosec // the blur's radius (30) and its edge, never negative
	px := func(x, c int) uint32 { return uint32(in[3*x+c]) }
	for c := range 3 {
		acc := px(0, c) * lead
		for x := 0; x < edgeA-1; x++ {
			acc += px(x, c)
		}
		acc += px(lastx, c) * tail
		step := func(x, subtract, add, left, right int) {
			acc += px(add, c) - px(subtract, c)
			bulk := acc*ww + (px(left, c)+px(right, c))*fw
			out[3*x+c] = byte((bulk + (1 << 23)) >> 24)
		}
		if edgeA <= edgeB {
			for x := 0; x < edgeA; x++ {
				step(x, 0, x+radius, 0, x+radius+1)
			}
			for x := edgeA; x < edgeB; x++ {
				step(x, x-radius-1, x+radius, x-radius-1, x+radius+1)
			}
			for x := edgeB; x <= lastx; x++ {
				step(x, x-radius-1, lastx, x-radius-1, lastx)
			}
		} else {
			for x := 0; x < edgeB; x++ {
				step(x, 0, x+radius, 0, x+radius+1)
			}
			for x := edgeB; x < edgeA; x++ {
				step(x, 0, lastx, 0, lastx)
			}
			for x := edgeA; x <= lastx; x++ {
				step(x, x-radius-1, lastx, x-radius-1, lastx)
			}
		}
	}
}

// autocontrast is ImageOps.autocontrast of an 8-bit image with cutoff percent cut from each end of its histogram, in place.
func autocontrast(gray []byte, cutoff int) {
	var hist [256]int
	for _, v := range gray {
		hist[v]++
	}
	n := len(gray)
	cut := n * cutoff / 100
	for lo := 0; lo < 256; lo++ {
		if cut > hist[lo] {
			cut -= hist[lo]
			hist[lo] = 0
		} else {
			hist[lo] -= cut
			cut = 0
		}
		if cut <= 0 {
			break
		}
	}
	cut = n * cutoff / 100
	for hi := 255; hi >= 0; hi-- {
		if cut > hist[hi] {
			cut -= hist[hi]
			hist[hi] = 0
		} else {
			hist[hi] -= cut
			cut = 0
		}
		if cut <= 0 {
			break
		}
	}
	lo, hi := 0, 255
	for lo < 255 && hist[lo] == 0 {
		lo++
	}
	for hi > 0 && hist[hi] == 0 {
		hi--
	}
	if hi <= lo {
		return
	}
	scale := 255.0 / float64(hi-lo)
	offset := float64(-float64(lo) * scale) // rounded here, so no later add fuses with it
	var lut [256]byte
	for ix := range 256 {
		lut[ix] = byte(min(max(int(float64(float64(ix)*scale)+offset), 0), 255)) // no fused multiply-add, as Python computes it
	}
	for i, v := range gray {
		gray[i] = lut[v]
	}
}
