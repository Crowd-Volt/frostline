package rn

import (
	"bytes"
	"encoding/base64"
	"encoding/binary"
	"encoding/xml"
	"errors"
	"io"
	"math"
	"strconv"
	"strings"
	"time"
	"unicode/utf16"
)

// This file reads a property list the way Python's plistlib.load does, for the one file `rn push` reads: the shell's
// Info.plist. No plist library is vendored, so both on-disk forms are read here: the XML one and the binary one (`bplist00`,
// which Xcode writes into built apps). Nothing is written.

const (
	pushMaxPlistBytes = 64 << 20
	pushMaxPlistDepth = 256
	pushMaxPlistNodes = 1 << 20
)

// pushPlistUID is a keyed-archive UID, kept only so it counts as a value.
type pushPlistUID uint64

// pushParsePlist returns the top-level dictionary of an XML or binary property list.
func pushParsePlist(data []byte) (map[string]any, error) {
	if len(data) > pushMaxPlistBytes {
		return nil, pushValueErr("property list is too large")
	}
	var root any
	var err error
	if bytes.HasPrefix(data, []byte("bplist00")) {
		root, err = pushParseBinaryPlist(data)
	} else {
		root, err = pushParseXMLPlist(data)
	}
	if err != nil {
		return nil, err
	}
	dict, ok := root.(map[string]any)
	if !ok {
		return nil, pushValueErr("the property list is not a dictionary")
	}
	return dict, nil
}

// ---- binary

type pushBinaryPlist struct {
	data    []byte
	offsets []int
	refSize int
	nodes   int
}

func pushParseBinaryPlist(data []byte) (any, error) {
	if len(data) < 8+32 {
		return nil, pushValueErr("invalid binary property list")
	}
	trailer := data[len(data)-32:]
	offSize, refSize := int(trailer[6]), int(trailer[7])
	count := binary.BigEndian.Uint64(trailer[8:16])
	top := binary.BigEndian.Uint64(trailer[16:24])
	table := binary.BigEndian.Uint64(trailer[24:32])
	limit := len(data) - 32 // the file is at most maxPlistBytes, so every offset below fits an int
	ulimit := uint64(limit) //nolint:gosec // non-negative: the file holds the trailer
	if offSize < 1 || offSize > 8 || refSize < 1 || refSize > 8 || count == 0 || count > ulimit || top >= count ||
		table > ulimit || (ulimit-table)/uint64(offSize) < count {
		return nil, pushValueErr("invalid binary property list")
	}
	p := &pushBinaryPlist{data: data[:limit], refSize: refSize, offsets: make([]int, count)}
	for i := range p.offsets {
		start := int(table) + i*offSize //nolint:gosec // table <= limit
		off := pushBigEndian(data[start : start+offSize])
		if off >= ulimit {
			return nil, pushValueErr("invalid binary property list")
		}
		p.offsets[i] = int(off) //nolint:gosec // off < limit
	}
	return p.object(int(top), 0) //nolint:gosec // top < count <= limit
}

func pushBigEndian(b []byte) uint64 {
	var v uint64
	for _, c := range b {
		v = v<<8 | uint64(c)
	}
	return v
}

func (p *pushBinaryPlist) take(off, n int) ([]byte, error) {
	if n < 0 || off < 0 || off > len(p.data) || n > len(p.data)-off {
		return nil, pushValueErr("invalid binary property list")
	}
	return p.data[off : off+n], nil
}

// length reads the object's count: the low nibble, or a following integer object when it is 0xF.
func (p *pushBinaryPlist) length(off int, low byte) (count, next int, err error) {
	if low != 0xf {
		return int(low), off + 1, nil
	}
	head, err := p.take(off+1, 1)
	if err != nil || head[0]>>4 != 0x1 {
		return 0, 0, pushValueErr("invalid binary property list")
	}
	size := 1 << (head[0] & 0xf)
	raw, err := p.take(off+2, size)
	if err != nil || size > 8 {
		return 0, 0, pushValueErr("invalid binary property list")
	}
	n := pushBigEndian(raw)
	if n > uint64(len(p.data)) {
		return 0, 0, pushValueErr("invalid binary property list")
	}
	return int(n), off + 2 + size, nil //nolint:gosec // n <= len(data)
}

func (p *pushBinaryPlist) ref(raw []byte) (int, error) {
	idx := pushBigEndian(raw)
	if idx >= uint64(len(p.offsets)) {
		return 0, pushValueErr("invalid binary property list")
	}
	return int(idx), nil //nolint:gosec // idx < len(offsets)
}

func (p *pushBinaryPlist) object(idx, depth int) (any, error) {
	p.nodes++
	if depth > pushMaxPlistDepth || p.nodes > pushMaxPlistNodes {
		return nil, pushValueErr("the property list is too deeply nested")
	}
	off := p.offsets[idx]
	marker := p.data[off]
	high, low := marker>>4, marker&0xf
	switch high {
	case 0x0:
		return p.simple(low)
	case 0x1:
		raw, err := p.take(off+1, 1<<low)
		if err != nil || low > 3 {
			return nil, pushValueErr("invalid binary property list integer")
		}
		if low == 3 {
			return int64(binary.BigEndian.Uint64(raw)), nil //nolint:gosec // an 8-byte plist integer is signed
		}
		return int64(pushBigEndian(raw)), nil //nolint:gosec // at most 4 bytes
	case 0x2:
		return p.real(off, low)
	case 0x3:
		if low != 3 {
			return nil, pushValueErr("invalid binary property list date")
		}
		raw, err := p.take(off+1, 8)
		if err != nil {
			return nil, err
		}
		secs := math.Float64frombits(binary.BigEndian.Uint64(raw))
		return time.Date(2001, 1, 1, 0, 0, 0, 0, time.UTC).Add(time.Duration(secs * float64(time.Second))), nil
	case 0x4, 0x5, 0x6:
		return p.text(off, high, low)
	case 0x8:
		raw, err := p.take(off+1, int(low)+1)
		if err != nil {
			return nil, err
		}
		return pushPlistUID(pushBigEndian(raw)), nil
	case 0xa, 0xd:
		return p.container(off, high, low, depth)
	default:
		return nil, pushValueErr("unknown binary property list object 0x%02x", marker)
	}
}

func (p *pushBinaryPlist) simple(low byte) (any, error) {
	switch low {
	case 0x0:
		return nil, nil //nolint:nilnil // a plist null is a real value
	case 0x8:
		return false, nil
	case 0x9:
		return true, nil
	default:
		return nil, pushValueErr("unknown binary property list object 0x%02x", low)
	}
}

func (p *pushBinaryPlist) real(off int, low byte) (any, error) {
	switch low {
	case 2:
		raw, err := p.take(off+1, 4)
		if err != nil {
			return nil, err
		}
		return float64(math.Float32frombits(binary.BigEndian.Uint32(raw))), nil
	case 3:
		raw, err := p.take(off+1, 8)
		if err != nil {
			return nil, err
		}
		return math.Float64frombits(binary.BigEndian.Uint64(raw)), nil
	default:
		return nil, pushValueErr("invalid binary property list real")
	}
}

func (p *pushBinaryPlist) text(off int, high, low byte) (any, error) {
	count, start, err := p.length(off, low)
	if err != nil {
		return nil, err
	}
	switch high {
	case 0x4:
		raw, err := p.take(start, count)
		if err != nil {
			return nil, err
		}
		return append([]byte(nil), raw...), nil
	case 0x5:
		raw, err := p.take(start, count)
		if err != nil {
			return nil, err
		}
		return string(raw), nil
	default:
		if count > len(p.data)/2 {
			return nil, pushValueErr("invalid binary property list")
		}
		raw, err := p.take(start, count*2)
		if err != nil {
			return nil, err
		}
		units := make([]uint16, count)
		for i := range units {
			units[i] = binary.BigEndian.Uint16(raw[i*2:])
		}
		return string(utf16.Decode(units)), nil
	}
}

func (p *pushBinaryPlist) container(off int, high, low byte, depth int) (any, error) {
	count, start, err := p.length(off, low)
	if err != nil {
		return nil, err
	}
	width := p.refSize
	if high == 0xd {
		width *= 2
	}
	if count > len(p.data)/width {
		return nil, pushValueErr("invalid binary property list")
	}
	refs, err := p.take(start, count*width)
	if err != nil {
		return nil, err
	}
	if high == 0xa {
		items := make([]any, count)
		for i := range items {
			idx, err := p.ref(refs[i*p.refSize : (i+1)*p.refSize])
			if err != nil {
				return nil, err
			}
			if items[i], err = p.object(idx, depth+1); err != nil {
				return nil, err
			}
		}
		return items, nil
	}
	dict := make(map[string]any, count)
	values := refs[count*p.refSize:]
	for i := 0; i < count; i++ {
		kidx, err := p.ref(refs[i*p.refSize : (i+1)*p.refSize])
		if err != nil {
			return nil, err
		}
		vidx, err := p.ref(values[i*p.refSize : (i+1)*p.refSize])
		if err != nil {
			return nil, err
		}
		key, err := p.object(kidx, depth+1)
		if err != nil {
			return nil, err
		}
		name, ok := key.(string)
		if !ok {
			return nil, pushValueErr("invalid binary property list: a dictionary key is not a string")
		}
		if dict[name], err = p.object(vidx, depth+1); err != nil {
			return nil, err
		}
	}
	return dict, nil
}

// ---- XML

func pushParseXMLPlist(data []byte) (any, error) {
	dec := xml.NewDecoder(bytes.NewReader(data))
	for {
		tok, err := dec.Token()
		if err != nil {
			return nil, pushPlistXMLErr(err)
		}
		start, ok := tok.(xml.StartElement)
		if !ok {
			continue
		}
		if start.Name.Local != "plist" {
			return nil, pushValueErr("not a property list: the root element is %s", start.Name.Local)
		}
		break
	}
	for {
		tok, err := dec.Token()
		if err != nil {
			return nil, pushPlistXMLErr(err)
		}
		if start, ok := tok.(xml.StartElement); ok {
			return pushXMLValue(dec, start, 0)
		}
		if _, ok := tok.(xml.EndElement); ok {
			return nil, pushValueErr("the property list has no value")
		}
	}
}

func pushPlistXMLErr(err error) error {
	if errors.Is(err, io.EOF) {
		return pushValueErr("the property list ends unexpectedly")
	}
	return &pushPyError{msg: err.Error(), err: err}
}

// pushXMLText collects the character data of a leaf element up to its end tag.
func pushXMLText(dec *xml.Decoder) (string, error) {
	var b strings.Builder
	for {
		tok, err := dec.Token()
		if err != nil {
			return "", pushPlistXMLErr(err)
		}
		switch t := tok.(type) {
		case xml.CharData:
			b.Write(t)
		case xml.EndElement:
			return b.String(), nil
		case xml.StartElement:
			return "", pushValueErr("unexpected element %s in the property list", t.Name.Local)
		}
	}
}

func pushXMLValue(dec *xml.Decoder, start xml.StartElement, depth int) (any, error) {
	if depth > pushMaxPlistDepth {
		return nil, pushValueErr("the property list is too deeply nested")
	}
	switch start.Name.Local {
	case "dict":
		return pushXMLDict(dec, depth)
	case "array":
		return pushXMLArray(dec, depth)
	case "true", "false":
		if _, err := pushXMLText(dec); err != nil {
			return nil, err
		}
		return start.Name.Local == "true", nil
	}
	text, err := pushXMLText(dec)
	if err != nil {
		return nil, err
	}
	switch start.Name.Local {
	case "string":
		return text, nil
	case "integer":
		return pushPlistInteger(text)
	case "real":
		f, err := strconv.ParseFloat(strings.TrimSpace(text), 64)
		if err != nil {
			return nil, pushValueErr("could not convert string to float: %s", pushPyRepr(text))
		}
		return f, nil
	case "date":
		t, err := time.Parse("2006-01-02T15:04:05Z", strings.TrimSpace(text))
		if err != nil {
			return nil, pushValueErr("invalid property list date %s", pushPyRepr(text))
		}
		return t, nil
	case "data":
		raw, err := base64.StdEncoding.DecodeString(strings.Join(strings.Fields(text), ""))
		if err != nil {
			return nil, pushValueErr("invalid property list data")
		}
		return raw, nil
	default:
		return nil, pushValueErr("unexpected element %s in the property list", start.Name.Local)
	}
}

func pushPlistInteger(text string) (any, error) {
	text = strings.TrimSpace(text)
	var n int64
	var err error
	if strings.HasPrefix(text, "0x") || strings.HasPrefix(text, "0X") {
		n, err = strconv.ParseInt(text[2:], 16, 64)
	} else {
		n, err = strconv.ParseInt(text, 10, 64)
	}
	if err != nil {
		return nil, pushValueErr("invalid literal for int() with base 10: %s", pushPyRepr(text))
	}
	return n, nil
}

func pushXMLArray(dec *xml.Decoder, depth int) (any, error) {
	items := []any{}
	for {
		tok, err := dec.Token()
		if err != nil {
			return nil, pushPlistXMLErr(err)
		}
		switch t := tok.(type) {
		case xml.StartElement:
			v, err := pushXMLValue(dec, t, depth+1)
			if err != nil {
				return nil, err
			}
			items = append(items, v)
		case xml.EndElement:
			return items, nil
		}
	}
}

func pushXMLDict(dec *xml.Decoder, depth int) (any, error) {
	dict := map[string]any{}
	key, haveKey := "", false
	for {
		tok, err := dec.Token()
		if err != nil {
			return nil, pushPlistXMLErr(err)
		}
		switch t := tok.(type) {
		case xml.StartElement:
			if t.Name.Local == "key" {
				if key, err = pushXMLText(dec); err != nil {
					return nil, err
				}
				haveKey = true
				continue
			}
			if !haveKey {
				return nil, pushValueErr("missing key in dictionary of the property list")
			}
			v, err := pushXMLValue(dec, t, depth+1)
			if err != nil {
				return nil, err
			}
			dict[key], haveKey = v, false
		case xml.EndElement:
			if haveKey {
				return nil, pushValueErr("missing value for key %s in the property list", pushPyRepr(key))
			}
			return dict, nil
		}
	}
}
