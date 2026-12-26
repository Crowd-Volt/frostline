// Package lookdiff holds the picture and label comparison that `frostline compare` runs on the caller's machine: the PNG
// reader and writer for the pictures Frostline itself writes (8-bit RGB or RGBA, not interlaced), the label diff, the region
// diff and the pictures a compare leaves behind. It is the Go form of the diff and PNG parts of frostline_lookdiff.py and
// frostline_compare_images.py.
package lookdiff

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
)

var (
	// MaxPixels bounds a decoded picture: the largest device's at --scale native. A picture above this is refused, not decoded.
	MaxPixels = schema.MostPixels()
	// MaxPNGBytes is the largest picture file that is decoded: one with too many bytes also has too many pixels, so a picture that
	// `look --out` saved is never refused.
	MaxPNGBytes = schema.MostPNGBytes()
)

var (
	// ErrTooBig marks a picture above MaxPixels: it is refused, never decoded.
	ErrTooBig = errors.New("the picture is above the compared pixel limit")
	// ErrUnreadable marks a picture that is not an 8-bit RGB or RGBA PNG that is not interlaced, or is damaged.
	ErrUnreadable = errors.New("the picture cannot be read")
)

// Image is a decoded picture: W x H pixels as RGBA bytes.
type Image struct {
	Pix  []byte
	W, H int
}

var pngMagic = []byte("\x89PNG\r\n\x1a\n")

// PNGSize is the width and height a PNG's header names, read without decoding it.
func PNGSize(data []byte) (w, h int, ok bool) {
	if len(data) < 24 || !bytes.HasPrefix(data, pngMagic) || string(data[12:16]) != "IHDR" {
		return 0, 0, false
	}
	return int(binary.BigEndian.Uint32(data[16:])), int(binary.BigEndian.Uint32(data[20:])), true
}

// DecodePNG reads an 8-bit RGB or RGBA PNG that is not interlaced. A picture that is anything else, or damaged, gives ErrUnreadable:
// Frostline writes the pictures it compares, and one from elsewhere may not decode. A picture above MaxPixels gives ErrTooBig.
func DecodePNG(data []byte) (*Image, error) {
	if len(data) == 0 || len(data) > MaxPNGBytes || !bytes.HasPrefix(data, pngMagic) {
		return nil, ErrUnreadable
	}
	var header []byte
	var idat [][]byte
	for pos := 8; pos+8 <= len(data); {
		n := int(binary.BigEndian.Uint32(data[pos:]))
		kind := string(data[pos+4 : pos+8])
		end := min(len(data), pos+8+n)
		body := data[pos+8 : end]
		pos += 12 + n
		switch kind {
		case "IHDR":
			header = body
		case "IDAT":
			idat = append(idat, body)
		}
		if kind == "IEND" {
			break
		}
	}
	if len(header) != 13 {
		return nil, ErrUnreadable
	}
	w, h := int(binary.BigEndian.Uint32(header)), int(binary.BigEndian.Uint32(header[4:]))
	depth, ctype, interlace := header[8], header[9], header[12]
	if w*h > MaxPixels && w > 0 && h > 0 {
		return nil, fmt.Errorf("a picture of %d x %d (%d pixels) is above the %d pixels compared: %w", w, h, w*h, MaxPixels, ErrTooBig)
	}
	if depth != 8 || (ctype != 2 && ctype != 6) || interlace != 0 || w <= 0 || w > maxWidth || h <= 0 || h > maxHeight {
		return nil, ErrUnreadable
	}
	bpp := 3
	if ctype == 6 {
		bpp = 4
	}
	stride := w * bpp
	want := h * (stride + 1)
	zr, err := zlib.NewReader(bytes.NewReader(bytes.Join(idat, nil)))
	if err != nil {
		return nil, ErrUnreadable
	}
	raw := make([]byte, want+1) // a bound, not a starting size: more than the header says is a bomb
	got, err := io.ReadFull(zr, raw)
	if got != want || (!errors.Is(err, io.ErrUnexpectedEOF) && !errors.Is(err, io.EOF)) {
		return nil, ErrUnreadable
	}
	out := make([]byte, w*h*4)
	prev := make([]byte, stride)
	line := make([]byte, stride)
	for y := range h {
		filter := raw[y*(stride+1)]
		copy(line, raw[y*(stride+1)+1:(y+1)*(stride+1)])
		if !unfilter(filter, line, prev, bpp) {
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
			pa, pb, pc := abs(b-c), abs(a-c), abs(a+b-2*c)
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

func abs(v int) int {
	if v < 0 {
		return -v
	}
	return v
}

// EncodePNG writes w x h RGBA bytes as an 8-bit RGBA PNG tagged sRGB, compressed at level 6.
func EncodePNG(w, h int, rgba []byte) []byte {
	var buf bytes.Buffer
	buf.Write(pngMagic)
	chunk := func(kind string, body []byte) {
		_ = binary.Write(&buf, binary.BigEndian, uint32(len(body))) // #nosec G115 -- a chunk of a picture this package wrote
		crc := crc32.NewIEEE()
		buf.WriteString(kind)
		buf.Write(body)
		_, _ = crc.Write([]byte(kind))
		_, _ = crc.Write(body)
		_ = binary.Write(&buf, binary.BigEndian, crc.Sum32())
	}
	header := make([]byte, 13)
	binary.BigEndian.PutUint32(header, uint32(w))     // #nosec G115 -- a picture of at most 4096 x 8192
	binary.BigEndian.PutUint32(header[4:], uint32(h)) // #nosec G115 -- a picture of at most 4096 x 8192
	copy(header[8:], []byte{8, 6, 0, 0, 0})
	chunk("IHDR", header)
	chunk("sRGB", []byte{0}) // sRGB, rendering intent 0: the frames are sRGB, as the Mac simulator's screenshots are
	var packed bytes.Buffer
	zw, _ := zlib.NewWriterLevel(&packed, 6)
	for y := range h {
		_, _ = zw.Write([]byte{0})
		_, _ = zw.Write(rgba[y*w*4 : (y+1)*w*4])
	}
	_ = zw.Close()
	chunk("IDAT", packed.Bytes())
	chunk("IEND", nil)
	return buf.Bytes()
}
