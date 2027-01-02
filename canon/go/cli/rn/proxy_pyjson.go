package rn

// The Python front wrote its files and log lines with json.dumps and %-formatting. These helpers keep those bytes: an
// insertion-ordered object (a Python dict), json.dumps' default rendering (", " and ": " separators, ASCII-only strings,
// floats with a decimal point), Python's float repr, and the str/int parsing rules the front relied on.

import (
	"bytes"
	"encoding/json"
	"errors"
	"io"
	"math"
	"net"
	"os"
	"strconv"
	"strings"
	"syscall"
	"unicode"
	"unicode/utf8"

	"frostline/domain/lazyre"
)

// kv is one key and value, in the order a Python call site named them.
type kv struct {
	v any
	k string
}

// odict is a Python dict: keys keep their first insertion position, a later set replaces the value in place.
type odict struct {
	m    map[string]any
	keys []string
}

func newOdict(pairs ...kv) *odict {
	o := &odict{m: make(map[string]any, len(pairs))}
	for _, p := range pairs {
		o.set(p.k, p.v)
	}
	return o
}

func (o *odict) set(k string, v any) {
	if _, ok := o.m[k]; !ok {
		o.keys = append(o.keys, k)
	}
	o.m[k] = v
}

func (o *odict) get(k string) any {
	if o == nil {
		return nil
	}
	return o.m[k]
}

func (o *odict) str(k string) string {
	s, _ := o.get(k).(string)
	return s
}

func (o *odict) update(pairs ...kv) {
	for _, p := range pairs {
		o.set(p.k, p.v)
	}
}

func (o *odict) merge(other *odict) {
	for _, k := range other.keys {
		o.set(k, other.m[k])
	}
}

// clone is Python's dict(d): a shallow copy.
func (o *odict) clone() *odict {
	if o == nil {
		return nil
	}
	c := &odict{m: make(map[string]any, len(o.keys)), keys: append([]string(nil), o.keys...)}
	for k, v := range o.m {
		c.m[k] = v
	}
	return c
}

// toMap converts to plain Go values for callers that marshal with encoding/json.
func (o *odict) toMap() map[string]any {
	if o == nil {
		return nil
	}
	out := make(map[string]any, len(o.keys))
	for k, v := range o.m {
		out[k] = plain(v)
	}
	return out
}

func plain(v any) any {
	switch x := v.(type) {
	case *odict:
		if x == nil {
			return nil
		}
		return x.toMap()
	case []any:
		out := make([]any, len(x))
		for i, e := range x {
			out[i] = plain(e)
		}
		return out
	case pyFloat:
		return float64(x)
	default:
		return v
	}
}

// pyFloat is a Python float: it renders with a decimal point even when whole (600.0).
type pyFloat float64

// round is Python's pyRound(x, digits), as a float.
func pyRound(x float64, digits int) pyFloat {
	r, err := strconv.ParseFloat(strconv.FormatFloat(x, 'f', digits, 64), 64)
	if err != nil {
		return pyFloat(x)
	}
	return pyFloat(r)
}

// floatRepr is Python's repr(float).
func floatRepr(f float64) string {
	switch {
	case math.IsInf(f, 1):
		return "Infinity"
	case math.IsInf(f, -1):
		return "-Infinity"
	case math.IsNaN(f):
		return "NaN"
	}
	a := math.Abs(f)
	if f == 0 || (a >= 1e-4 && a < 1e16) {
		s := strconv.FormatFloat(f, 'f', -1, 64)
		if !strings.ContainsAny(s, ".") {
			s += ".0"
		}
		return s
	}
	return strconv.FormatFloat(f, 'e', -1, 64)
}

// pyG is Python's '%g' / f'{x:g}'.
func pyG(f float64) string { return strconv.FormatFloat(f, 'g', 6, 64) }

// dumps is Python's json.dumps(v) with its default arguments.
func dumps(v any) string {
	var b strings.Builder
	writeJSON(&b, v)
	return b.String()
}

func writeJSON(b *strings.Builder, v any) {
	switch x := v.(type) {
	case nil:
		b.WriteString("null")
	case bool:
		if x {
			b.WriteString("true")
		} else {
			b.WriteString("false")
		}
	case int:
		b.WriteString(strconv.Itoa(x))
	case int64:
		b.WriteString(strconv.FormatInt(x, 10))
	case uint64:
		b.WriteString(strconv.FormatUint(x, 10))
	case pyFloat:
		b.WriteString(floatRepr(float64(x)))
	case float64:
		b.WriteString(floatRepr(x))
	case json.Number:
		b.WriteString(numberText(x))
	case string:
		writePyString(b, x)
	case *odict:
		if x == nil {
			b.WriteString("null")
			return
		}
		b.WriteByte('{')
		for i, k := range x.keys {
			if i > 0 {
				b.WriteString(", ")
			}
			writePyString(b, k)
			b.WriteString(": ")
			writeJSON(b, x.m[k])
		}
		b.WriteByte('}')
	case []any:
		b.WriteByte('[')
		for i, e := range x {
			if i > 0 {
				b.WriteString(", ")
			}
			writeJSON(b, e)
		}
		b.WriteByte(']')
	default:
		writePyString(b, pyFormat(v))
	}
}

// numberText is how Python re-renders a parsed JSON number: ints as ints, anything with a fraction or exponent as a float.
func numberText(n json.Number) string {
	s := string(n)
	if strings.ContainsAny(s, ".eE") {
		f, err := n.Float64()
		if err != nil {
			return s
		}
		return floatRepr(f)
	}
	if s == "-0" {
		return "0"
	}
	return s
}

// writePyString is json.dumps' ensure_ascii string: everything outside space..tilde is escaped.
func writePyString(b *strings.Builder, s string) {
	const hexDigits = "0123456789abcdef"
	b.WriteByte('"')
	for _, r := range s {
		switch r {
		case '"':
			b.WriteString(`\"`)
		case '\\':
			b.WriteString(`\\`)
		case '\n':
			b.WriteString(`\n`)
		case '\r':
			b.WriteString(`\r`)
		case '\t':
			b.WriteString(`\t`)
		case '\b':
			b.WriteString(`\b`)
		case '\f':
			b.WriteString(`\f`)
		default:
			if r >= 0x20 && r <= 0x7e {
				b.WriteRune(r)
				continue
			}
			units := []rune{r}
			if r > 0xffff {
				r -= 0x10000
				units = []rune{0xd800 + (r>>10)&0x3ff, 0xdc00 + r&0x3ff}
			}
			for _, u := range units {
				b.WriteString(`\u`)
				for shift := 12; shift >= 0; shift -= 4 {
					b.WriteByte(hexDigits[(u>>shift)&0xf])
				}
			}
		}
	}
	b.WriteByte('"')
}

// pyFormat is Python's '%s' % v for the values the front formats.
func pyFormat(v any) string {
	switch x := v.(type) {
	case nil:
		return "None"
	case bool:
		if x {
			return "True"
		}
		return "False"
	case string:
		return x
	case int:
		return strconv.Itoa(x)
	case pyFloat:
		return floatRepr(float64(x))
	case float64:
		return floatRepr(x)
	case json.Number:
		return numberText(x)
	case *odict, []any:
		return dumps(x)
	default:
		return ""
	}
}

// statusText is '%s' % an HTTP status that may be None (0 here).
func statusText(code int) string {
	if code == 0 {
		return "None"
	}
	return strconv.Itoa(code)
}

// statusValue is the same status as a JSON value (null for None).
func statusValue(code int) any {
	if code == 0 {
		return nil
	}
	return code
}

// truthy is Python's bool(v) for parsed JSON values.
func truthy(v any) bool {
	switch x := v.(type) {
	case nil:
		return false
	case bool:
		return x
	case string:
		return x != ""
	case json.Number:
		f, err := x.Float64()
		return err != nil || f != 0
	case *odict:
		return x != nil && len(x.keys) > 0
	case []any:
		return len(x) > 0
	default:
		return true
	}
}

// pyEqual is Python's == for parsed JSON values (dicts compare without order, 1 == 1.0).
func pyEqual(a, b any) bool {
	switch x := a.(type) {
	case *odict:
		y, ok := b.(*odict)
		if !ok || (x == nil) != (y == nil) {
			return false
		}
		if x == nil {
			return true
		}
		if len(x.m) != len(y.m) {
			return false
		}
		for k, v := range x.m {
			w, ok := y.m[k]
			if !ok || !pyEqual(v, w) {
				return false
			}
		}
		return true
	case []any:
		y, ok := b.([]any)
		if !ok || len(x) != len(y) {
			return false
		}
		for i := range x {
			if !pyEqual(x[i], y[i]) {
				return false
			}
		}
		return true
	case json.Number:
		y, ok := b.(json.Number)
		if !ok {
			return false
		}
		if x == y {
			return true
		}
		fx, ex := x.Float64()
		fy, ey := y.Float64()
		return ex == nil && ey == nil && fx == fy
	default:
		return a == b
	}
}

// errBadJSON reports text that json.loads refuses.
var errBadJSON = errors.New("rn: not JSON")

// loads is json.loads(text): one value, objects as ordered dicts, numbers kept as written, nothing after it.
func loads(text string) (any, error) {
	dec := json.NewDecoder(strings.NewReader(text))
	dec.UseNumber()
	v, err := decodeValue(dec)
	if err != nil {
		return nil, err
	}
	if _, err := dec.Token(); !errors.Is(err, io.EOF) {
		return nil, errBadJSON
	}
	return v, nil
}

func decodeValue(dec *json.Decoder) (any, error) {
	tok, err := dec.Token()
	if err != nil {
		return nil, errBadJSON
	}
	switch t := tok.(type) {
	case json.Delim:
		switch t {
		case '{':
			o := newOdict()
			for dec.More() {
				kt, kerr := dec.Token()
				if kerr != nil {
					return nil, errBadJSON
				}
				key, ok := kt.(string)
				if !ok {
					return nil, errBadJSON
				}
				val, verr := decodeValue(dec)
				if verr != nil {
					return nil, verr
				}
				o.set(key, val)
			}
			if _, cerr := dec.Token(); cerr != nil {
				return nil, errBadJSON
			}
			return o, nil
		case '[':
			list := []any{}
			for dec.More() {
				val, verr := decodeValue(dec)
				if verr != nil {
					return nil, verr
				}
				list = append(list, val)
			}
			if _, cerr := dec.Token(); cerr != nil {
				return nil, errBadJSON
			}
			return list, nil
		default:
			return nil, errBadJSON
		}
	default:
		return tok, nil
	}
}

// latin1 is bytes.decode('latin-1'), cut to at most n characters (n < 0: all).
func latin1(b []byte, n int) string {
	if n >= 0 && len(b) > n {
		b = b[:n]
	}
	r := make([]rune, len(b))
	for i, c := range b {
		r[i] = rune(c)
	}
	return string(r)
}

// encodeLatin1 is str.encode('latin-1').
func encodeLatin1(s string) ([]byte, bool) {
	out := make([]byte, 0, len(s))
	for _, r := range s {
		if r > 0xff {
			return nil, false
		}
		out = append(out, byte(r))
	}
	return out, true
}

// decodeUTF8 is bytes.decode('utf-8', 'replace').
func decodeUTF8(b []byte) string {
	if utf8.Valid(b) {
		return string(b)
	}
	var sb strings.Builder
	for len(b) > 0 {
		r, size := utf8.DecodeRune(b)
		sb.WriteRune(r)
		b = b[size:]
	}
	return sb.String()
}

// cut is s[:n] on a Python str (characters, not bytes).
func cut(s string, n int) string {
	if len(s) <= n {
		return s
	}
	i := 0
	for pos := range s {
		if i == n {
			return s[:pos]
		}
		i++
	}
	return s
}

func isPySpace(r rune) bool {
	return unicode.IsSpace(r) || (r >= 0x1c && r <= 0x1f)
}

// pyJoinFields is ' '.join(s.split()).
func pyJoinFields(s string) string { return strings.Join(strings.FieldsFunc(s, isPySpace), " ") }

const asciiSpace = " \t\n\r\x0b\x0c"

// strip is bytes.strip().
func strip(b []byte) []byte { return bytes.Trim(b, asciiSpace) }

// asciiLower is bytes.lower().
func asciiLower(b []byte) []byte {
	out := make([]byte, len(b))
	for i, c := range b {
		if c >= 'A' && c <= 'Z' {
			c += 'a' - 'A'
		}
		out[i] = c
	}
	return out
}

// pyInt is int(b, base) for bytes: optional sign, a 0x prefix for base 16, single underscores between digits, and
// surrounding whitespace. ok is false where Python raises ValueError (or the value does not fit an int64).
func pyInt(b []byte, base int) (int64, bool) {
	s := string(strip(b))
	neg := false
	if s != "" && (s[0] == '+' || s[0] == '-') {
		neg = s[0] == '-'
		s = s[1:]
	}
	prefixed := false
	if base == 16 && len(s) >= 2 && s[0] == '0' && (s[1] == 'x' || s[1] == 'X') {
		s, prefixed = s[2:], true
	}
	if s == "" || s[len(s)-1] == '_' || (s[0] == '_' && !prefixed) || strings.Contains(s, "__") {
		return 0, false
	}
	s = strings.ReplaceAll(s, "_", "")
	if s == "" {
		return 0, false
	}
	n, err := strconv.ParseUint(s, base, 63)
	if err != nil {
		return 0, false
	}
	v := int64(n) // #nosec G115 -- ParseUint bounded it to 63 bits
	if neg {
		v = -v
	}
	return v, true
}

// osError is a Python OSError raised with an errno and a message of the front's own.
type osError struct {
	msg   string
	errno syscall.Errno
}

func (e *osError) Error() string { return e.msg }

// errPackagerOwner refuses a packager that another account runs.
var errPackagerOwner = &osError{msg: "the local packager must belong to your Unix account", errno: syscall.EACCES}

// errPrivateFile refuses a front file that is not the caller's own regular file.
var errPrivateFile = &osError{msg: "front files must be caller-owned regular files", errno: syscall.EACCES}

// errTimedOut is the front's own deadline (Python raised socket.timeout).
var errTimedOut = errors.New("timed out")

// isTimeout is Python's isinstance(e, socket.timeout).
func isTimeout(err error) bool {
	if errors.Is(err, errTimedOut) || errors.Is(err, os.ErrDeadlineExceeded) || errors.Is(err, syscall.ETIMEDOUT) {
		return true
	}
	var ne net.Error
	return errors.As(err, &ne) && ne != nil && ne.Timeout()
}

func strerrorOf(n syscall.Errno) string {
	s := n.Error()
	if s == "" {
		return s
	}
	return strings.ToUpper(s[:1]) + s[1:]
}

// strerror is Python's `e.strerror or e`.
func strerror(err error) string {
	var oe *osError
	if errors.As(err, &oe) {
		return oe.msg
	}
	var n syscall.Errno
	if errors.As(err, &n) {
		return strerrorOf(n)
	}
	if isTimeout(err) {
		return "timed out"
	}
	return err.Error()
}

// errString is Python's str(e) for an OSError.
func errString(err error) string {
	var oe *osError
	if errors.As(err, &oe) {
		return "[Errno " + strconv.Itoa(int(oe.errno)) + "] " + oe.msg
	}
	var n syscall.Errno
	if errors.As(err, &n) {
		return "[Errno " + strconv.Itoa(int(n)) + "] " + strerrorOf(n)
	}
	if isTimeout(err) {
		return "timed out"
	}
	return err.Error()
}

// ansiRE is Metro's colour codes.
var ansiRE = lazyre.New(`\x1b\[[0-9;]*[A-Za-z]`)
