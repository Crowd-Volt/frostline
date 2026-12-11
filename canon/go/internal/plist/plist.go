// Package plist reads a property list (XML or binary `bplist00`) into typed values and writes one back as XML, keeping every
// value and the order of every dictionary's keys. It exists for the files `app add` rewrites (a device build's Info.plist and
// the entitlements of its code signature): the readers elsewhere in the tree keep only the strings they need.
//
// A Value is a String, Integer, Unsigned (an integer above the int64 range), Real, Bool, Date, Data, Array, *Dict, or UID (a
// keyed-archive reference, binary form only). Input is bounded: Decode refuses more than
// MaxBytes, a nesting deeper than maxDepth, or more than maxObjects values.
package plist

import (
	"bytes"
	"encoding/base64"
	"encoding/binary"
	"encoding/xml"
	"errors"
	"fmt"
	"io"
	"math"
	"strconv"
	"strings"
	"time"
	"unicode/utf16"
	"unicode/utf8"
)

// MaxBytes is the largest property list Decode reads.
const MaxBytes = 1 << 20

const (
	maxDepth   = 64
	maxObjects = 1 << 16
	// maxDecoded bounds the string and data bytes one binary plist may decode to: an object referenced many times is decoded
	// once per reference, so without it 1 MiB could expand to tens of gigabytes.
	maxDecoded = 4 * MaxBytes
)

// ErrInvalid is the answer for anything that is not a property list this package reads.
var ErrInvalid = errors.New("invalid property list")

// Value is one property-list value; only the types of this package are values.
type Value interface{ plistValue() }

type (
	// String is a string (or a dictionary key).
	String string
	// Integer is an integer in the int64 range.
	Integer int64
	// Unsigned is an integer above the int64 range.
	Unsigned uint64
	// Real is a floating-point number.
	Real float64
	// Bool is true or false.
	Bool bool
	// Date is a date.
	Date time.Time
	// Data is a run of bytes.
	Data []byte
	// Array is a list of values.
	Array []Value
)

func (String) plistValue()   {}
func (Integer) plistValue()  {}
func (Unsigned) plistValue() {}
func (Real) plistValue()     {}
func (Bool) plistValue()     {}
func (Date) plistValue()     {}
func (Data) plistValue()     {}
func (Array) plistValue()    {}
func (*Dict) plistValue()    {}
func (UID) plistValue()      {}

// Dict is a dictionary with its keys in the order the file gave them.
type Dict struct {
	Values map[string]Value
	Keys   []string
}

// NewDict is an empty dictionary.
func NewDict() *Dict { return &Dict{Values: map[string]Value{}} }

// Get is the value of key, if present.
func (d *Dict) Get(key string) (Value, bool) {
	v, ok := d.Values[key]
	return v, ok
}

// Set sets key, appending it when new.
func (d *Dict) Set(key string, v Value) {
	if _, ok := d.Values[key]; !ok {
		d.Keys = append(d.Keys, key)
	}
	d.Values[key] = v
}

// UID is a keyed-archive object reference (binary plists only); XML writes it as Foundation does, a dictionary {CF$UID: n}.
type UID uint64

// Decode reads an XML or binary property list.
func Decode(data []byte) (Value, error) {
	if len(data) > MaxBytes {
		return nil, ErrInvalid
	}
	if bytes.HasPrefix(data, []byte("bplist00")) {
		return decodeBinary(data)
	}
	return decodeXML(data)
}

// ---- binary

type binReader struct {
	data    []byte
	offsets []uint64
	refSize int
	visits  int
	decoded int // string and data bytes decoded so far, against maxDecoded
}

var appleEpoch = time.Date(2001, 1, 1, 0, 0, 0, 0, time.UTC)

func decodeBinary(data []byte) (Value, error) {
	if len(data) < 8+32 {
		return nil, ErrInvalid
	}
	trailer := data[len(data)-32:]
	offsetSize, refSize := int(trailer[6]), int(trailer[7])
	count := binary.BigEndian.Uint64(trailer[8:16])
	top := binary.BigEndian.Uint64(trailer[16:24])
	table := binary.BigEndian.Uint64(trailer[24:32])
	body := uint64(len(data) - 32) //nolint:gosec // at least 40 bytes, checked above
	if offsetSize < 1 || offsetSize > 8 || refSize < 1 || refSize > 8 || count == 0 || count > maxObjects || top >= count ||
		table < 8 || table > body || count*uint64(offsetSize) > body-table {
		return nil, ErrInvalid
	}
	r := &binReader{data: data[:body], refSize: refSize, offsets: make([]uint64, count)}
	for i := range uint64(len(r.offsets)) {
		r.offsets[i] = beUint(data[table+i*uint64(offsetSize):][:offsetSize]) //nolint:gosec // 1..8
	}
	return r.object(top, 0)
}

func beUint(b []byte) uint64 {
	var n uint64
	for _, c := range b {
		n = n<<8 | uint64(c)
	}
	return n
}

func (r *binReader) take(at, n uint64) ([]byte, error) {
	size := uint64(len(r.data)) //nolint:gosec // a length
	if at > size || n > size-at {
		return nil, ErrInvalid
	}
	return r.data[at : at+n], nil
}

// count reads an object's length: the marker's low nibble, or a following integer object when it is 0xF.
func (r *binReader) count(at uint64, low byte) (n, next uint64, err error) {
	if low != 0xF {
		return uint64(low), at, nil
	}
	head, err := r.take(at, 1)
	if err != nil || head[0]>>4 != 0x1 || head[0]&0xF > 3 {
		return 0, 0, ErrInvalid
	}
	width := uint64(1) << (head[0] & 0xF)
	raw, err := r.take(at+1, width)
	if err != nil {
		return 0, 0, err
	}
	n = beUint(raw)
	if n > uint64(len(r.data)) { //nolint:gosec // a length
		return 0, 0, ErrInvalid
	}
	return n, at + 1 + width, nil
}

func (r *binReader) refs(at, n uint64) ([]uint64, error) {
	raw, err := r.take(at, n*uint64(r.refSize)) //nolint:gosec // refSize is 1..8, n at most the file size
	if err != nil {
		return nil, err
	}
	out := make([]uint64, n)
	for i := range out {
		out[i] = beUint(raw[i*r.refSize:][:r.refSize])
	}
	return out, nil
}

func (r *binReader) object(index uint64, depth int) (Value, error) {
	if r.visits++; depth > maxDepth || r.visits > maxObjects || index >= uint64(len(r.offsets)) {
		return nil, ErrInvalid
	}
	at := r.offsets[index]
	head, err := r.take(at, 1)
	if err != nil {
		return nil, err
	}
	kind, low := head[0]>>4, head[0]&0xF
	at++
	switch kind {
	case 0x0:
		switch low {
		case 0x8:
			return Bool(false), nil
		case 0x9:
			return Bool(true), nil
		}
		return nil, ErrInvalid // null and fill are not values of a plist that XML can say
	case 0x1:
		if low > 4 {
			return nil, ErrInvalid
		}
		width := uint64(1) << low
		raw, err := r.take(at, width)
		if err != nil {
			return nil, err
		}
		switch width {
		case 8:
			return Integer(binary.BigEndian.Uint64(raw)), nil //nolint:gosec // 8-byte integers are signed
		case 16:
			if hi := binary.BigEndian.Uint64(raw); hi != 0 && hi != math.MaxUint64 {
				return nil, ErrInvalid
			}
			lo := binary.BigEndian.Uint64(raw[8:])
			if raw[0] == 0 && lo > math.MaxInt64 {
				return Unsigned(lo), nil
			}
			return Integer(lo), nil //nolint:gosec // the two's-complement low half
		}
		return Integer(beUint(raw)), nil //nolint:gosec // at most 4 bytes
	case 0x2:
		switch low {
		case 2:
			raw, err := r.take(at, 4)
			if err != nil {
				return nil, err
			}
			return Real(math.Float32frombits(binary.BigEndian.Uint32(raw))), nil
		case 3:
			raw, err := r.take(at, 8)
			if err != nil {
				return nil, err
			}
			return Real(math.Float64frombits(binary.BigEndian.Uint64(raw))), nil
		}
		return nil, ErrInvalid
	case 0x3:
		raw, err := r.take(at, 8)
		if err != nil || low != 3 {
			return nil, ErrInvalid
		}
		secs := math.Float64frombits(binary.BigEndian.Uint64(raw))
		if math.IsNaN(secs) || math.Abs(secs) > 1e11 {
			return nil, ErrInvalid
		}
		// Whole seconds from the Unix epoch, not a time.Duration from 2001: a Duration ends 292 years away.
		whole, frac := math.Modf(secs)
		t := time.Unix(appleEpoch.Unix()+int64(whole), int64(frac*1e9)).UTC()
		if t.Year() < 1 || t.Year() > 9999 { // what an XML date can say
			return nil, ErrInvalid
		}
		return Date(t), nil
	case 0x4, 0x5, 0x6:
		n, next, err := r.count(at, low)
		if err != nil {
			return nil, err
		}
		width := uint64(1)
		if kind == 0x6 {
			width = 2
		}
		raw, err := r.take(next, n*width)
		if err != nil {
			return nil, err
		}
		if r.decoded += len(raw); r.decoded > maxDecoded {
			return nil, ErrInvalid
		}
		switch kind {
		case 0x4:
			return Data(append([]byte{}, raw...)), nil
		case 0x5:
			for _, c := range raw {
				if c > 0x7f {
					return nil, ErrInvalid
				}
			}
			return String(raw), nil
		}
		units := make([]uint16, n)
		for i := range units {
			units[i] = binary.BigEndian.Uint16(raw[2*i:])
		}
		return String(utf16.Decode(units)), nil
	case 0x8:
		raw, err := r.take(at, uint64(low)+1)
		if err != nil || low > 7 {
			return nil, ErrInvalid
		}
		return UID(beUint(raw)), nil
	case 0xA:
		n, next, err := r.count(at, low)
		if err != nil {
			return nil, err
		}
		refs, err := r.refs(next, n)
		if err != nil {
			return nil, err
		}
		out := make(Array, 0, len(refs))
		for _, ref := range refs {
			v, err := r.object(ref, depth+1)
			if err != nil {
				return nil, err
			}
			out = append(out, v)
		}
		return out, nil
	case 0xD:
		n, next, err := r.count(at, low)
		if err != nil {
			return nil, err
		}
		refs, err := r.refs(next, 2*n)
		if err != nil {
			return nil, err
		}
		d := NewDict()
		for i := range n {
			k, err := r.object(refs[i], depth+1)
			if err != nil {
				return nil, err
			}
			key, ok := k.(String)
			if !ok {
				return nil, ErrInvalid
			}
			if _, dup := d.Values[string(key)]; dup {
				return nil, ErrInvalid
			}
			v, err := r.object(refs[n+i], depth+1)
			if err != nil {
				return nil, err
			}
			d.Set(string(key), v)
		}
		return d, nil
	}
	return nil, ErrInvalid
}

// ---- XML

type xmlReader struct {
	dec    *xml.Decoder
	visits int
}

func decodeXML(data []byte) (Value, error) {
	if !utf8.Valid(data) {
		return nil, ErrInvalid
	}
	r := &xmlReader{dec: xml.NewDecoder(bytes.NewReader(data))}
	r.dec.Strict = true
	start, ok, err := r.next()
	if err != nil || !ok {
		return nil, ErrInvalid
	}
	if start.Name.Local == "plist" {
		if start, ok, err = r.next(); err != nil || !ok {
			return nil, ErrInvalid
		}
	}
	return r.value(start, 0)
}

// next is the next start element, skipping text, comments and directives; false at an end element.
func (r *xmlReader) next() (xml.StartElement, bool, error) {
	for {
		tok, err := r.dec.Token()
		if err != nil {
			return xml.StartElement{}, false, ErrInvalid
		}
		switch t := tok.(type) {
		case xml.StartElement:
			return t, true, nil
		case xml.EndElement:
			return xml.StartElement{}, false, nil
		case xml.CharData:
			if len(bytes.TrimSpace(t)) != 0 {
				return xml.StartElement{}, false, ErrInvalid
			}
		}
	}
}

// text is the character data of a leaf element up to its end tag.
func (r *xmlReader) text() (string, error) {
	var b strings.Builder
	for {
		tok, err := r.dec.Token()
		if err != nil {
			return "", ErrInvalid
		}
		switch t := tok.(type) {
		case xml.CharData:
			if b.Len()+len(t) > MaxBytes {
				return "", ErrInvalid
			}
			b.Write(t)
		case xml.EndElement:
			return b.String(), nil
		case xml.StartElement:
			return "", ErrInvalid
		}
	}
}

func (r *xmlReader) value(start xml.StartElement, depth int) (Value, error) {
	if r.visits++; depth > maxDepth || r.visits > maxObjects {
		return nil, ErrInvalid
	}
	switch start.Name.Local {
	case "dict":
		d := NewDict()
		for {
			k, ok, err := r.next()
			if err != nil {
				return nil, err
			}
			if !ok {
				return d, nil
			}
			if k.Name.Local != "key" {
				return nil, ErrInvalid
			}
			key, err := r.text()
			if err != nil {
				return nil, err
			}
			vs, ok, err := r.next()
			if err != nil || !ok {
				return nil, ErrInvalid
			}
			if _, dup := d.Values[key]; dup {
				return nil, ErrInvalid
			}
			v, err := r.value(vs, depth+1)
			if err != nil {
				return nil, err
			}
			d.Set(key, v)
		}
	case "array":
		out := Array{}
		for {
			item, ok, err := r.next()
			if err != nil {
				return nil, err
			}
			if !ok {
				return out, nil
			}
			v, err := r.value(item, depth+1)
			if err != nil {
				return nil, err
			}
			out = append(out, v)
		}
	case "true", "false":
		if s, err := r.text(); err != nil || strings.TrimSpace(s) != "" {
			return nil, ErrInvalid
		}
		return Bool(start.Name.Local == "true"), nil
	}
	s, err := r.text()
	if err != nil {
		return nil, err
	}
	switch start.Name.Local {
	case "string", "key":
		return String(s), nil
	case "integer":
		s = strings.TrimSpace(s)
		if n, err := strconv.ParseInt(s, 0, 64); err == nil {
			return Integer(n), nil
		}
		if n, err := strconv.ParseUint(s, 0, 64); err == nil {
			return Unsigned(n), nil
		}
	case "real":
		if f, err := strconv.ParseFloat(strings.TrimSpace(s), 64); err == nil {
			return Real(f), nil
		}
	case "date":
		if t, err := time.Parse(time.RFC3339, strings.TrimSpace(s)); err == nil {
			return Date(t.UTC()), nil
		}
	case "data":
		clean := strings.Map(func(c rune) rune {
			if c == ' ' || c == '\t' || c == '\n' || c == '\r' {
				return -1
			}
			return c
		}, s)
		if b, err := base64.StdEncoding.DecodeString(clean); err == nil {
			return Data(b), nil
		}
	}
	return nil, ErrInvalid
}

// ---- writing

// EncodeXML writes v as an XML property list, the way Xcode's tools lay one out (tab indents).
func EncodeXML(v Value) ([]byte, error) {
	var b bytes.Buffer
	b.WriteString(`<?xml version="1.0" encoding="UTF-8"?>` + "\n" +
		`<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">` + "\n" +
		`<plist version="1.0">` + "\n")
	if err := encode(&b, v, 0); err != nil {
		return nil, err
	}
	b.WriteString("</plist>\n")
	return b.Bytes(), nil
}

func escaped(w io.Writer, s string) {
	_ = xml.EscapeText(w, []byte(s))
}

func encode(b *bytes.Buffer, v Value, depth int) error {
	if depth > maxDepth {
		return ErrInvalid
	}
	indent := strings.Repeat("\t", depth)
	b.WriteString(indent)
	switch t := v.(type) {
	case String:
		b.WriteString("<string>")
		escaped(b, string(t))
		b.WriteString("</string>\n")
	case Integer:
		fmt.Fprintf(b, "<integer>%d</integer>\n", int64(t))
	case Unsigned:
		fmt.Fprintf(b, "<integer>%d</integer>\n", uint64(t))
	case Real:
		f := float64(t)
		if math.IsInf(f, 0) || math.IsNaN(f) {
			return ErrInvalid
		}
		fmt.Fprintf(b, "<real>%s</real>\n", strconv.FormatFloat(f, 'g', -1, 64))
	case Bool:
		if t {
			b.WriteString("<true/>\n")
		} else {
			b.WriteString("<false/>\n")
		}
	case Date:
		fmt.Fprintf(b, "<date>%s</date>\n", time.Time(t).UTC().Format("2006-01-02T15:04:05Z"))
	case Data:
		fmt.Fprintf(b, "<data>%s</data>\n", base64.StdEncoding.EncodeToString(t))
	case UID:
		fmt.Fprintf(b, "<dict>\n%s\t<key>CF$UID</key>\n%s\t<integer>%d</integer>\n%s</dict>\n", indent, indent, uint64(t), indent)
	case Array:
		if len(t) == 0 {
			b.WriteString("<array/>\n")
			return nil
		}
		b.WriteString("<array>\n")
		for _, item := range t {
			if err := encode(b, item, depth+1); err != nil {
				return err
			}
		}
		b.WriteString(indent + "</array>\n")
	case *Dict:
		if t == nil {
			return ErrInvalid
		}
		if len(t.Keys) == 0 {
			b.WriteString("<dict/>\n")
			return nil
		}
		b.WriteString("<dict>\n")
		for _, k := range t.Keys {
			b.WriteString(indent + "\t<key>")
			escaped(b, k)
			b.WriteString("</key>\n")
			if err := encode(b, t.Values[k], depth+1); err != nil {
				return err
			}
		}
		b.WriteString(indent + "</dict>\n")
	default:
		return fmt.Errorf("%w: a %T", ErrInvalid, v)
	}
	return nil
}
