package observe

import (
	"bytes"
	"encoding/binary"
	"encoding/xml"
	"errors"
	"slices"
	"strings"
	"unicode"
	"unicode/utf16"
	"unicode/utf8"
)

// MaxPlistBytes bounds the Info.plist a look reads.
const MaxPlistBytes = 1 << 20

// maxFixtureRoute is the longest fixture route a session may advertise.
const maxFixtureRoute = 120

const (
	maxPlistDepth   = 32
	maxPlistObjects = 100_000
	// plistDecodeShare bounds the string bytes a binary look decodes at 4 times the document's size (REVIEW-1614): the
	// offset table can name one string body under many indices, which memoising by index cannot fold.
	plistDecodeShare = 4
	// maxSchemeWork bounds the scheme bytes a look checks: a binary list can name one long string many times, and each
	// name is checked and lowered (REVIEW-1614). A look past it gives no schemes.
	maxSchemeWork = 16 * MaxPlistBytes
)

var errPlist = errors.New("invalid property list")

// plistIgnored stands for a value a look never reads (a number, a date, a flag, data).
type plistIgnored struct{}

// size widens a length that is never negative.
func size(n int) uint64 { return uint64(n) } //nolint:gosec // lengths are not negative

// URLSchemes returns the custom URL schemes an app registers in its Info.plist
// (CFBundleURLTypes, then CFBundleURLSchemes), lower case, unique and sorted. A
// property list that cannot be read, or that has no such entries, gives none.
// Both the binary and the XML format are read.
//
// Ruling 38: this parse of guest-authored bytes stays in the core as a bounded exception to ruling 36 rule 1. Its input
// is at most MaxPlistBytes, read through adapters/guest; a binary list's objects are decoded once each, its strings
// within plistDecodeShare times the input, and the names checked within maxSchemeWork.
func URLSchemes(plist []byte) []string {
	if len(plist) == 0 || len(plist) > MaxPlistBytes {
		return []string{}
	}
	var top any
	var err error
	if bytes.HasPrefix(plist, []byte("bplist00")) {
		top, err = parseBinaryPlist(plist)
	} else {
		top, err = parseXMLPlist(plist)
	}
	root, ok := top.(map[string]any)
	if err != nil || !ok {
		return []string{}
	}
	types, ok := root["CFBundleURLTypes"].([]any)
	if !ok {
		return []string{}
	}
	set, work := map[string]struct{}{}, 0
scan:
	for _, entry := range types {
		fields, isDict := entry.(map[string]any)
		if !isDict {
			continue
		}
		names, isList := fields["CFBundleURLSchemes"].([]any)
		if !isList {
			continue
		}
		for _, name := range names {
			text, isString := name.(string)
			if !isString {
				continue
			}
			if work += len(text); work > maxSchemeWork {
				break scan // the schemes collected so far stand, as the Python reader answers for a list it can read
			}
			if validScheme(text) {
				set[strings.ToLower(text)] = struct{}{}
			}
		}
	}
	out := make([]string, 0, len(set))
	for scheme := range set {
		out = append(out, scheme)
	}
	slices.Sort(out)
	return out
}

// validScheme is ^[A-Za-z][A-Za-z0-9+.-]*$ matched against the whole string.
func validScheme(s string) bool {
	if s == "" {
		return false
	}
	for i := 0; i < len(s); i++ {
		c := s[i]
		letter := c >= 'a' && c <= 'z' || c >= 'A' && c <= 'Z'
		if i == 0 && !letter || !letter && (c < '0' || c > '9') && c != '+' && c != '.' && c != '-' {
			return false
		}
	}
	return true
}

// LinkScheme is the lower-case scheme of a link, or "" when it is not a link the
// look advertises: a scheme, a colon, something after it, at most 4096 bytes, and
// no space or unprintable character anywhere.
func LinkScheme(link string) string {
	scheme, rest, found := strings.Cut(link, ":")
	if !found || rest == "" || len(link) > 4096 || !validScheme(scheme) {
		return ""
	}
	for _, r := range link {
		if !unicode.IsPrint(r) || unicode.IsSpace(r) {
			return ""
		}
	}
	return strings.ToLower(scheme)
}

// FixtureRoutes keeps the session's fixture routes that fit and that use a
// scheme the app registers.
func FixtureRoutes(routes, schemes []string) []string {
	out := []string{}
	for _, route := range routes {
		if utf8.RuneCountInString(route) <= maxFixtureRoute && slices.Contains(schemes, LinkScheme(route)) {
			out = append(out, route)
		}
	}
	return out
}

type plistReader struct {
	done    map[uint64]any // decoded objects by index, as plistlib's _objects: a shared string is decoded once
	data    []byte
	offsets []uint64
	refSize int
	visits  int
	decoded uint64 // string bytes decoded so far
	budget  uint64 // the most string bytes the look may decode
}

func parseBinaryPlist(data []byte) (any, error) {
	if len(data) < 8+32 {
		return nil, errPlist
	}
	trailer := data[len(data)-32:]
	offsetSize, refSize := int(trailer[6]), int(trailer[7])
	count := binary.BigEndian.Uint64(trailer[8:16])
	top := binary.BigEndian.Uint64(trailer[16:24])
	tableAt := binary.BigEndian.Uint64(trailer[24:32])
	if offsetSize < 1 || offsetSize > 8 || refSize < 1 || refSize > 8 || count == 0 || count > maxPlistObjects || top >= count ||
		tableAt < 8 || tableAt > size(len(data)-32) || count*uint64(offsetSize) > size(len(data)-32)-tableAt {
		return nil, errPlist
	}
	reader := &plistReader{data: data[:len(data)-32], refSize: refSize, offsets: make([]uint64, count), done: map[uint64]any{},
		budget: plistDecodeShare * size(len(data))}
	for i := range reader.offsets {
		start := tableAt + size(i)*uint64(offsetSize)
		reader.offsets[i] = readUint(data[start : start+uint64(offsetSize)])
	}
	return reader.object(top, 0)
}

func readUint(b []byte) uint64 {
	var v uint64
	for _, c := range b {
		v = v<<8 | uint64(c)
	}
	return v
}

// length decodes the count in an object marker: the low nibble, or a following integer when it is 0xF.
func (r *plistReader) length(at *uint64, info byte) (uint64, error) {
	if info != 0xF {
		return uint64(info), nil
	}
	if *at >= size(len(r.data)) {
		return 0, errPlist
	}
	marker := r.data[*at]
	*at++
	if marker>>4 != 0x1 || marker&0xF > 3 {
		return 0, errPlist
	}
	width := uint64(1) << (marker & 0xF)
	if *at+width > size(len(r.data)) {
		return 0, errPlist
	}
	n := readUint(r.data[*at : *at+width])
	*at += width
	return n, nil
}

// charge spends n bytes of the decode budget, or says the look has decoded all it may.
func (r *plistReader) charge(n uint64) bool {
	if n > r.budget-r.decoded {
		return false
	}
	r.decoded += n
	return true
}

// object is the object at index, decoded once: a later reference gets the same value (REVIEW-1614).
func (r *plistReader) object(index uint64, depth int) (any, error) {
	r.visits++
	if depth > maxPlistDepth || r.visits > maxPlistObjects || index >= size(len(r.offsets)) {
		return nil, errPlist
	}
	if v, ok := r.done[index]; ok {
		return v, nil
	}
	v, err := r.decode(index, depth)
	if err == nil {
		r.done[index] = v
	}
	return v, err
}

func (r *plistReader) decode(index uint64, depth int) (any, error) {
	at := r.offsets[index]
	if at < 8 || at >= size(len(r.data)) {
		return nil, errPlist
	}
	marker := r.data[at]
	at++
	kind, info := marker>>4, marker&0xF
	switch kind {
	case 0x0, 0x1, 0x2, 0x3, 0x8:
		return plistIgnored{}, nil // null, bool, number, date and uid are never what a look reads
	case 0x4, 0x5, 0x6:
		n, err := r.length(&at, info)
		if err != nil {
			return nil, err
		}
		width := uint64(1)
		if kind == 0x6 {
			width = 2
		}
		if n > size(len(r.data)) || at+n*width > size(len(r.data)) {
			return nil, errPlist
		}
		body := r.data[at : at+n*width]
		switch kind {
		case 0x5:
			if !utf8.Valid(body) || !r.charge(n) {
				return nil, errPlist
			}
			return string(body), nil
		case 0x6:
			if !r.charge(3 * n) { // the text: at most 3 bytes a unit
				return nil, errPlist
			}
			return utf16Text(body), nil
		}
		return plistIgnored{}, nil
	case 0xA, 0xC, 0xD:
		n, err := r.length(&at, info)
		if err != nil {
			return nil, err
		}
		refs := n
		if kind == 0xD {
			refs = 2 * n
		}
		if n > maxPlistObjects || at+refs*size(r.refSize) > size(len(r.data)) {
			return nil, errPlist
		}
		ref := func(i uint64) uint64 { return readUint(r.data[at+i*size(r.refSize) : at+(i+1)*size(r.refSize)]) }
		if kind == 0xD {
			// Sized for a small dictionary, never for the count a hostile file claims: each level of a self-referencing
			// plist would otherwise allocate for 100,000 entries before the depth limit stops it.
			out := make(map[string]any, min(n, 64))
			for i := range n {
				key, keyErr := r.object(ref(i), depth+1)
				value, valueErr := r.object(ref(n+i), depth+1)
				name, isString := key.(string)
				if keyErr != nil || valueErr != nil || !isString {
					return nil, errPlist
				}
				out[name] = value
			}
			return out, nil
		}
		out := make([]any, 0, n)
		for i := range n {
			value, valueErr := r.object(ref(i), depth+1)
			if valueErr != nil {
				return nil, valueErr
			}
			out = append(out, value)
		}
		if kind == 0xC {
			return plistIgnored{}, nil
		}
		return out, nil
	}
	return nil, errPlist
}

// utf16Text decodes big-endian UTF-16 as utf16.Decode does (a lone surrogate is U+FFFD) into one buffer of 3 bytes a
// unit, the size charged for it, without utf16.Decode's rune slice.
func utf16Text(body []byte) string {
	var text strings.Builder
	text.Grow(3 * (len(body) / 2))
	for i := 0; i+1 < len(body); i += 2 {
		c := rune(binary.BigEndian.Uint16(body[i:]))
		if utf16.IsSurrogate(c) {
			pair := utf8.RuneError
			if i+3 < len(body) {
				pair = utf16.DecodeRune(c, rune(binary.BigEndian.Uint16(body[i+2:])))
			}
			if pair != utf8.RuneError {
				i += 2
			}
			c = pair
		}
		text.WriteRune(c)
	}
	return text.String()
}

func parseXMLPlist(data []byte) (any, error) {
	decoder := xml.NewDecoder(bytes.NewReader(data))
	decoder.Strict = true
	decoder.Entity = nil
	for {
		token, err := decoder.Token()
		if err != nil {
			return nil, errPlist
		}
		if start, ok := token.(xml.StartElement); ok {
			if start.Name.Local != "plist" {
				return nil, errPlist
			}
			break
		}
	}
	visits := 0
	return xmlValue(decoder, 0, &visits)
}

// xmlNext returns the next start element, skipping text and comments, or false at an end element.
func xmlNext(decoder *xml.Decoder) (xml.StartElement, bool, error) {
	for {
		token, err := decoder.Token()
		if err != nil {
			return xml.StartElement{}, false, errPlist
		}
		switch t := token.(type) {
		case xml.StartElement:
			return t, true, nil
		case xml.EndElement:
			return xml.StartElement{}, false, nil
		}
	}
}

func xmlText(decoder *xml.Decoder) (string, error) {
	var text strings.Builder
	for {
		token, err := decoder.Token()
		if err != nil {
			return "", errPlist
		}
		switch t := token.(type) {
		case xml.CharData:
			text.Write(t)
		case xml.Comment:
		case xml.EndElement:
			return text.String(), nil
		default:
			return "", errPlist
		}
	}
}

func xmlValue(decoder *xml.Decoder, depth int, visits *int) (any, error) {
	start, ok, err := xmlNext(decoder)
	if err != nil || !ok {
		return nil, errPlist
	}
	return xmlFrom(decoder, start.Name.Local, depth, visits)
}

// xmlFrom reads the value whose start element has been consumed.
func xmlFrom(decoder *xml.Decoder, kind string, depth int, visits *int) (any, error) {
	*visits++
	if depth > maxPlistDepth || *visits > maxPlistObjects {
		return nil, errPlist
	}
	switch kind {
	case "string":
		return xmlText(decoder)
	case "array":
		out := []any{}
		for {
			start, ok, err := xmlNext(decoder)
			if err != nil {
				return nil, err
			}
			if !ok {
				return out, nil
			}
			item, itemErr := xmlFrom(decoder, start.Name.Local, depth+1, visits)
			if itemErr != nil {
				return nil, itemErr
			}
			out = append(out, item)
		}
	case "dict":
		out := map[string]any{}
		for {
			start, ok, err := xmlNext(decoder)
			if err != nil {
				return nil, err
			}
			if !ok {
				return out, nil
			}
			if start.Name.Local != "key" {
				return nil, errPlist
			}
			key, keyErr := xmlText(decoder)
			if keyErr != nil {
				return nil, keyErr
			}
			value, valueErr := xmlValue(decoder, depth+1, visits)
			if valueErr != nil {
				return nil, valueErr
			}
			out[key] = value
		}
	case "integer", "real", "date", "data", "true", "false":
		if err := decoder.Skip(); err != nil {
			return nil, errPlist
		}
		return plistIgnored{}, nil
	}
	return nil, errPlist
}

// AppInfo is the part of an app's Info.plist `frostline app list` lists (frostline_human.read_app_plist). A field the kit
// never writes with another type refuses the whole plist.
type AppInfo struct {
	BundleID, Version, DisplayName, Name, Executable *string
	Platforms                                        []string
	HasPlatforms                                     bool
}

// ParseAppInfo reads an Info.plist (binary or XML, at most MaxPlistBytes) into its AppInfo.
func ParseAppInfo(plist []byte) (AppInfo, bool) {
	if len(plist) == 0 || len(plist) > MaxPlistBytes {
		return AppInfo{}, false
	}
	var top any
	var err error
	if bytes.HasPrefix(plist, []byte("bplist00")) {
		top, err = parseBinaryPlist(plist)
	} else {
		top, err = parseXMLPlist(plist)
	}
	root, ok := top.(map[string]any)
	if err != nil || !ok {
		return AppInfo{}, false
	}
	var info AppInfo
	for key, dst := range map[string]**string{"CFBundleIdentifier": &info.BundleID, "CFBundleShortVersionString": &info.Version,
		"CFBundleDisplayName": &info.DisplayName, "CFBundleName": &info.Name, "CFBundleExecutable": &info.Executable} {
		if v, present := root[key]; present {
			text, isText := v.(string)
			if !isText {
				return AppInfo{}, false
			}
			*dst = &text
		}
	}
	if v, present := root["CFBundleSupportedPlatforms"]; present {
		list, isList := v.([]any)
		if !isList {
			return AppInfo{}, false
		}
		info.HasPlatforms, info.Platforms = true, []string{}
		for _, x := range list {
			text, isText := x.(string)
			if !isText {
				return AppInfo{}, false
			}
			info.Platforms = append(info.Platforms, text)
		}
	}
	return info, true
}
