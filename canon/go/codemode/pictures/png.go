// Package pictures holds the pictures a Code Mode run attaches to its reply: the PNG reader and writer for the pictures Frostline
// writes (8-bit RGB or RGBA, not interlaced), the one size policy for an inline picture (FitPNG, frostline_mcpimg.py), and what a look
// earns of its presented frame (TakePresented and Perceive, frostline_lookdiff.py). It is neutral (archtest outer ring): the front's
// cli/lookdiff holds a reader of its own, which this package cannot import.
package pictures

import (
	"bytes"
	"compress/zlib"
	"encoding/binary"
	"errors"
	"fmt"
	"hash/crc32"
	"io"

	"frostline/schema"
)

const (
	maxWidth  = 4096
	maxHeight = 8192
	// frameBytes and framePixels bound a take's own frame (frostline_motion.png_read reads any size; a 2x iPad frame is 5.7
	// million pixels).
	frameBytes  = 1 << 30
	framePixels = 16384 * 16384
	// deflateRatio is the most deflate expands: a stream of N bytes holds at most this many times N.
	deflateRatio = 1032
)

var (
	// MaxPixels bounds a decoded picture: the largest device's at --scale native. A picture above this is refused, not decoded.
	MaxPixels = schema.MostPixels()
	// MaxPNGBytes is the largest picture file that is decoded: one with too many bytes also has too many pixels.
	MaxPNGBytes = schema.MostPNGBytes()
)

var (
	// ErrTooBig marks a picture above MaxPixels: it is refused, never decoded (frostline_lookdiff.PngTooBig).
	ErrTooBig = errors.New("the picture is above the compared pixel limit")
	// ErrUnreadable marks a picture that is not an 8-bit RGB or RGBA PNG that is not interlaced, or is damaged.
	ErrUnreadable = errors.New("the picture cannot be read")
)

// Image is a decoded picture: W x H pixels as RGBA bytes.
type Image struct {
	Pix  []byte
	W, H int
}

// pngMagic is the PNG signature; srgbChunk is frostline_record.SRGB_CHUNK (sRGB, rendering intent 0).
const (
	pngMagic  = "\x89PNG\r\n\x1a\n"
	srgbChunk = "\x00\x00\x00\x01sRGB\x00\xae\xce\x1c\xe9"
)

// DecodePNG is frostline_lookdiff.decode_png: an 8-bit RGB or RGBA PNG that is not interlaced, of at most MaxPNGBytes, 4096 x 8192
// and MaxPixels. Anything else gives ErrUnreadable; a picture above MaxPixels gives ErrTooBig.
func DecodePNG(data []byte) (*Image, error) {
	return decode(data, MaxPNGBytes, MaxPixels, maxWidth, maxHeight)
}

// DecodeFrame reads a frame of a take (frostline_motion.png_read): the same pictures, of any size a recorder writes.
func DecodeFrame(data []byte) (*Image, error) {
	return decode(data, frameBytes, framePixels, 16384, 16384)
}

func decode(data []byte, maxBytes, maxPixels, maxW, maxH int) (*Image, error) {
	if len(data) == 0 || len(data) > maxBytes || !bytes.HasPrefix(data, []byte(pngMagic)) {
		return nil, ErrUnreadable
	}
	var header []byte
	var idat [][]byte
	for pos := 8; pos+8 <= len(data); {
		n := int(binary.BigEndian.Uint32(data[pos:]))
		kind := string(data[pos+4 : pos+8])
		body := data[pos+8 : min(len(data), pos+8+n)]
		pos += 12 + n
		if kind == "IEND" {
			break
		}
		switch kind {
		case "IHDR":
			if len(body) != 13 {
				return nil, ErrUnreadable
			}
			header = body
		case "IDAT":
			idat = append(idat, body)
		}
	}
	if header == nil { // no IHDR chunk: body is a slice of data, never nil
		return nil, ErrUnreadable
	}
	w, h := int(binary.BigEndian.Uint32(header)), int(binary.BigEndian.Uint32(header[4:]))
	depth, ctype, interlace := header[8], header[9], header[12]
	if w > 0 && h > 0 && (w > maxPixels || h > maxPixels || w*h > maxPixels) {
		pixels := uint64(w) * uint64(h) // #nosec G115 -- each side is a 32-bit field
		return nil, fmt.Errorf("a picture of %d x %d (%d pixels) is above the %d pixels compared: %w", w, h, pixels, maxPixels, ErrTooBig)
	}
	if depth != 8 || (ctype != 2 && ctype != 6) || interlace != 0 || w <= 0 || w > maxW || h <= 0 || h > maxH {
		return nil, ErrUnreadable
	}
	bpp := 3
	if ctype == 6 {
		bpp = 4
	}
	stride := w * bpp
	want := h * (stride + 1)
	compressed := bytes.Join(idat, nil)
	zr, err := zlib.NewReader(bytes.NewReader(compressed))
	if err != nil {
		return nil, ErrUnreadable
	}
	// a bound, not a starting size: more than the header says is a bomb. Deflate expands at most 1032:1, so the data bounds it
	// too: a header that claims 16384 x 16384 over a few bytes asks for what those bytes can hold, never a gigabyte.
	raw := make([]byte, min(want+1, deflateRatio*len(compressed)+1))
	got, err := io.ReadFull(zr, raw)
	if got != want || (!errors.Is(err, io.ErrUnexpectedEOF) && !errors.Is(err, io.EOF)) {
		return nil, ErrUnreadable
	}
	out := make([]byte, w*h*4)
	prev := make([]byte, stride)
	line := make([]byte, stride)
	for y := range h {
		copy(line, raw[y*(stride+1)+1:(y+1)*(stride+1)])
		if !unfilter(raw[y*(stride+1)], line, prev, bpp) {
			return nil, ErrUnreadable
		}
		row := out[y*w*4 : (y+1)*w*4]
		if bpp == 4 {
			copy(row, line)
		} else {
			for x := range w {
				copy(row[x*4:], line[x*3:x*3+3])
				row[x*4+3] = 255
			}
		}
		prev, line = line, prev
	}
	return &Image{W: w, H: h, Pix: out}, nil
}

func unfilter(filter byte, line, prev []byte, bpp int) bool {
	left := func(i int) int {
		if i >= bpp {
			return int(line[i-bpp])
		}
		return 0
	}
	upLeft := func(i int) int {
		if i >= bpp {
			return int(prev[i-bpp])
		}
		return 0
	}
	switch filter {
	case 0:
	case 1:
		for i := bpp; i < len(line); i++ {
			line[i] += line[i-bpp]
		}
	case 2:
		for i := range line {
			line[i] += prev[i]
		}
	case 3:
		for i := range line {
			line[i] += byte((left(i) + int(prev[i])) >> 1)
		}
	case 4:
		for i := range line {
			a, b, c := left(i), int(prev[i]), upLeft(i)
			pa, pb, pc := absInt(b-c), absInt(a-c), absInt(a+b-2*c)
			switch {
			case pa <= pb && pa <= pc:
				line[i] += byte(a)
			case pb <= pc:
				line[i] += byte(b)
			default:
				line[i] += byte(c)
			}
		}
	default:
		return false
	}
	return true
}

func absInt(v int) int {
	if v < 0 {
		return -v
	}
	return v
}

// EncodePNG is frostline_record.png: w x h RGBA bytes written as an 8-bit RGB PNG (the alpha is dropped) tagged sRGB, its pixels
// compressed at zlib level (1 for a look's frame, 6 for a shrunk picture or a contact strip).
func EncodePNG(rgba []byte, w, h, level int) []byte {
	var buf bytes.Buffer
	buf.WriteString(pngMagic)
	chunk := func(kind string, body []byte) {
		var size [4]byte
		binary.BigEndian.PutUint32(size[:], uint32(len(body))) // #nosec G115 -- a chunk of a picture of at most 16384 x 16384
		buf.Write(size[:])
		crc := crc32.NewIEEE()
		buf.WriteString(kind)
		buf.Write(body)
		_, _ = crc.Write([]byte(kind))
		_, _ = crc.Write(body)
		var sum [4]byte
		binary.BigEndian.PutUint32(sum[:], crc.Sum32())
		buf.Write(sum[:])
	}
	header := make([]byte, 13)
	binary.BigEndian.PutUint32(header, uint32(w))     // #nosec G115 -- a picture's width, at most 16384
	binary.BigEndian.PutUint32(header[4:], uint32(h)) // #nosec G115 -- a picture's height, at most 16384
	copy(header[8:], []byte{8, 2, 0, 0, 0})
	chunk("IHDR", header)
	buf.WriteString(srgbChunk)
	var packed bytes.Buffer
	zw, err := zlib.NewWriterLevel(&packed, level)
	if err != nil {
		zw = zlib.NewWriter(&packed)
	}
	line := make([]byte, 1+w*3)
	for y := range h {
		src := rgba[y*w*4 : (y+1)*w*4]
		for x := range w {
			copy(line[1+x*3:1+x*3+3], src[x*4:x*4+3])
		}
		_, _ = zw.Write(line)
	}
	_ = zw.Close()
	chunk("IDAT", packed.Bytes())
	chunk("IEND", nil)
	return buf.Bytes()
}
