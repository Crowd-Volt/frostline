package autopsy

import (
	"bytes"
	"errors"
	"fmt"
	"math"
	"math/big"
	"strconv"
	"strings"
	"unicode"
	"unicode/utf8"
)

// value is a JSON value as Python's json module reads and writes it: nil, bool, int64, *big.Int (an integer beyond 64 bits), float64,
// string, *Obj and []value.
type value = any

// Obj is a JSON object that keeps its keys in the order they were first set, as a Python dict does.
type Obj struct {
	m    map[string]value
	keys []string
}

// NewObj makes an object from key, value pairs.
func NewObj(pairs ...value) *Obj {
	o := &Obj{m: make(map[string]value, len(pairs)/2)}
	for i := 0; i+1 < len(pairs); i += 2 {
		o.Set(pairs[i].(string), pairs[i+1]) //nolint:forcetypeassert // keys are literals
	}
	return o
}

// Set writes a key: a new key goes last, an old one keeps its place.
func (o *Obj) Set(key string, v value) *Obj {
	if _, ok := o.m[key]; !ok {
		o.keys = append(o.keys, key)
	}
	o.m[key] = v
	return o
}

// Get is dict.get(key): nil when the key is absent.
func (o *Obj) Get(key string) value {
	if o == nil {
		return nil
	}
	return o.m[key]
}

// Has says whether the key is set.
func (o *Obj) Has(key string) bool {
	if o == nil {
		return false
	}
	_, ok := o.m[key]
	return ok
}

// Len is the number of keys.
func (o *Obj) Len() int {
	if o == nil {
		return 0
	}
	return len(o.keys)
}

// Keys are the keys in order.
func (o *Obj) Keys() []string {
	if o == nil {
		return nil
	}
	return o.keys
}

// Clear removes every key.
func (o *Obj) Clear() {
	o.m = map[string]value{}
	o.keys = nil
}

// Update is dict.update: every key of other is set.
func (o *Obj) Update(other *Obj) {
	for _, k := range other.keys {
		o.Set(k, other.m[k])
	}
}

// Str is the string a key holds, "" when it holds none.
func (o *Obj) Str(key string) string {
	s, _ := o.Get(key).(string)
	return s
}

// Obj is the object a key holds, nil when it holds none.
func (o *Obj) Obj(key string) *Obj {
	v, _ := o.Get(key).(*Obj)
	return v
}

// List is the list a key holds, nil when it holds none.
func (o *Obj) List(key string) []value {
	v, _ := o.Get(key).([]value)
	return v
}

// truthy is Python's truth value of v.
func truthy(v value) bool {
	switch v := v.(type) {
	case nil:
		return false
	case bool:
		return v
	case int:
		return v != 0
	case int64:
		return v != 0
	case *big.Int:
		return v.Sign() != 0
	case float64:
		return v != 0
	case string:
		return v != ""
	case []value:
		return len(v) != 0
	case *Obj:
		return v.Len() != 0
	}
	return true
}

// firstTruthy is `a or b or ...`: the first truthy value, else the last.
func firstTruthy(vs ...value) value {
	var last value
	for _, v := range vs {
		if truthy(v) {
			return v
		}
		last = v
	}
	return last
}

// pyStr is Python's str(v).
func pyStr(v value) string {
	if s, ok := v.(string); ok {
		return s
	}
	return pyRepr(v)
}

// pyRepr is Python's repr(v).
func pyRepr(v value) string {
	switch v := v.(type) {
	case nil:
		return "None"
	case bool:
		if v {
			return "True"
		}
		return "False"
	case int:
		return strconv.Itoa(v)
	case int64:
		return strconv.FormatInt(v, 10)
	case *big.Int:
		return v.String()
	case float64:
		return floatRepr(v, false)
	case string:
		return pyQuote(v)
	case []value:
		parts := make([]string, len(v))
		for i, x := range v {
			parts[i] = pyRepr(x)
		}
		return "[" + strings.Join(parts, ", ") + "]"
	case *Obj:
		if v == nil {
			return "None"
		}
		parts := make([]string, 0, len(v.keys))
		for _, k := range v.keys {
			parts = append(parts, pyQuote(k)+": "+pyRepr(v.m[k]))
		}
		return "{" + strings.Join(parts, ", ") + "}"
	}
	return fmt.Sprint(v)
}

func pyQuote(s string) string {
	q := byte('\'')
	if strings.Contains(s, "'") && !strings.Contains(s, `"`) {
		q = '"'
	}
	var b strings.Builder
	b.WriteByte(q)
	for _, r := range s {
		switch {
		case r == rune(q) || r == '\\':
			b.WriteByte('\\')
			b.WriteRune(r)
		case r == '\n':
			b.WriteString(`\n`)
		case r == '\r':
			b.WriteString(`\r`)
		case r == '\t':
			b.WriteString(`\t`)
		case r < 0x20 || r == 0x7f:
			fmt.Fprintf(&b, `\x%02x`, r)
		default:
			b.WriteRune(r)
		}
	}
	b.WriteByte(q)
	return b.String()
}

// floatRepr is repr(float) (json: Infinity and NaN spelled as JSON's Python spells them).
func floatRepr(f float64, asJSON bool) string {
	switch {
	case math.IsNaN(f):
		if asJSON {
			return "NaN"
		}
		return "nan"
	case math.IsInf(f, 1):
		if asJSON {
			return "Infinity"
		}
		return "inf"
	case math.IsInf(f, -1):
		if asJSON {
			return "-Infinity"
		}
		return "-inf"
	}
	e := strconv.FormatFloat(f, 'e', -1, 64)
	exp, _ := strconv.Atoi(e[strings.IndexByte(e, 'e')+1:])
	if exp < -4 || exp >= 16 {
		mant, ex, _ := strings.Cut(e, "e")
		sign := ex[0]
		digits := strings.TrimLeft(ex[1:], "0")
		for len(digits) < 2 {
			digits = "0" + digits
		}
		return mant + "e" + string(sign) + digits
	}
	s := strconv.FormatFloat(f, 'f', -1, 64)
	if !strings.ContainsAny(s, ".") {
		s += ".0"
	}
	return s
}

// marshal is json.dumps(v, ensure_ascii=False, separators=(",", ":")).
func marshal(v value) []byte {
	var b bytes.Buffer
	write(&b, v)
	return b.Bytes()
}

func write(b *bytes.Buffer, v value) {
	switch v := v.(type) {
	case nil:
		b.WriteString("null")
	case bool:
		b.WriteString(strconv.FormatBool(v))
	case int:
		b.WriteString(strconv.Itoa(v))
	case int64:
		b.WriteString(strconv.FormatInt(v, 10))
	case *big.Int:
		b.WriteString(v.String())
	case float64:
		b.WriteString(floatRepr(v, true))
	case string:
		writeString(b, v)
	case []value:
		b.WriteByte('[')
		for i, x := range v {
			if i > 0 {
				b.WriteByte(',')
			}
			write(b, x)
		}
		b.WriteByte(']')
	case *Obj:
		if v == nil {
			b.WriteString("null")
			return
		}
		b.WriteByte('{')
		for i, k := range v.keys {
			if i > 0 {
				b.WriteByte(',')
			}
			writeString(b, k)
			b.WriteByte(':')
			write(b, v.m[k])
		}
		b.WriteByte('}')
	default:
		b.WriteString("null") // no other kind of value is ever made
	}
}

func writeString(b *bytes.Buffer, s string) {
	b.WriteByte('"')
	for _, r := range s {
		switch {
		case r == '"':
			b.WriteString(`\"`)
		case r == '\\':
			b.WriteString(`\\`)
		case r == '\n':
			b.WriteString(`\n`)
		case r == '\r':
			b.WriteString(`\r`)
		case r == '\t':
			b.WriteString(`\t`)
		case r == '\b':
			b.WriteString(`\b`)
		case r == '\f':
			b.WriteString(`\f`)
		case r < 0x20:
			fmt.Fprintf(b, `\u%04x`, r)
		default:
			b.WriteRune(r)
		}
	}
	b.WriteByte('"')
}

// pySpace is str.isspace for one character.
func pySpace(r rune) bool { return unicode.IsSpace(r) || r >= 0x1c && r <= 0x1f }

// pyStrip is str.strip().
func pyStrip(s string) string { return strings.TrimFunc(s, pySpace) }

// pyRstrip is str.rstrip().
func pyRstrip(s string) string { return strings.TrimRightFunc(s, pySpace) }

// chars is len(s) in Python characters.
func chars(s string) int { return utf8.RuneCountInString(s) }

// head is s[:n] in Python characters.
func head(s string, n int) string {
	if n <= 0 {
		return ""
	}
	i := 0
	for j := range s {
		if i == n {
			return s[:j]
		}
		i++
	}
	return s
}

// -------------------------------------------------------------------------------------------------------------- reading JSON

// errJSON is what Python's json raises (ValueError).
var errJSON = errors.New("invalid JSON")

// parseJSON is json.loads: one value, whitespace around it, Python's own NaN and Infinity.
func parseJSON(text string) (value, error) {
	v, end, err := rawDecode(text, skipJSONSpace(text, 0))
	if err != nil {
		return nil, err
	}
	end = skipJSONSpace(text, end)
	if end != len(text) {
		return nil, errJSON
	}
	return v, nil
}

// rawDecode is JSONDecoder.raw_decode: the value that starts at idx and where it ends. It does not skip leading whitespace.
func rawDecode(text string, idx int) (value, int, error) {
	p := &jsonReader{s: text, i: idx}
	v, err := p.value(0)
	if err != nil {
		return nil, 0, err
	}
	return v, p.i, nil
}

// maxIntDigits is the most digits of an integer Python's json reads (int_max_str_digits).
const maxIntDigits = 4300

const jsonMaxDepth = 900 // Python raises RecursionError beyond its own limit; the caller checks the nesting well before this

type jsonReader struct {
	s string
	i int
}

func skipJSONSpace(s string, i int) int {
	for i < len(s) && (s[i] == ' ' || s[i] == '\t' || s[i] == '\n' || s[i] == '\r') {
		i++
	}
	return i
}

func (p *jsonReader) value(depth int) (value, error) {
	if depth > jsonMaxDepth || p.i >= len(p.s) {
		return nil, errJSON
	}
	switch c := p.s[p.i]; {
	case c == '"':
		return p.str()
	case c == '{':
		return p.object(depth)
	case c == '[':
		return p.array(depth)
	case c == 'n' && strings.HasPrefix(p.s[p.i:], "null"):
		p.i += 4
		return nil, nil //nolint:nilnil // JSON null is the value nil
	case c == 't' && strings.HasPrefix(p.s[p.i:], "true"):
		p.i += 4
		return true, nil
	case c == 'f' && strings.HasPrefix(p.s[p.i:], "false"):
		p.i += 5
		return false, nil
	case c == 'N' && strings.HasPrefix(p.s[p.i:], "NaN"):
		p.i += 3
		return math.NaN(), nil
	case c == 'I' && strings.HasPrefix(p.s[p.i:], "Infinity"):
		p.i += 8
		return math.Inf(1), nil
	case c == '-' && strings.HasPrefix(p.s[p.i:], "-Infinity"):
		p.i += 9
		return math.Inf(-1), nil
	case c == '-' || c >= '0' && c <= '9':
		return p.number()
	}
	return nil, errJSON
}

func (p *jsonReader) number() (value, error) {
	start := p.i
	i := p.i
	if i < len(p.s) && p.s[i] == '-' {
		i++
	}
	switch {
	case i < len(p.s) && p.s[i] == '0':
		i++
	case i < len(p.s) && p.s[i] >= '1' && p.s[i] <= '9':
		for i < len(p.s) && p.s[i] >= '0' && p.s[i] <= '9' {
			i++
		}
	default:
		return nil, errJSON
	}
	isFloat := false
	if i+1 < len(p.s) && p.s[i] == '.' && p.s[i+1] >= '0' && p.s[i+1] <= '9' {
		isFloat = true
		i++
		for i < len(p.s) && p.s[i] >= '0' && p.s[i] <= '9' {
			i++
		}
	}
	if i < len(p.s) && (p.s[i] == 'e' || p.s[i] == 'E') {
		j := i + 1
		if j < len(p.s) && (p.s[j] == '+' || p.s[j] == '-') {
			j++
		}
		if j < len(p.s) && p.s[j] >= '0' && p.s[j] <= '9' {
			for j < len(p.s) && p.s[j] >= '0' && p.s[j] <= '9' {
				j++
			}
			isFloat = true
			i = j
		}
	}
	text := p.s[start:i]
	p.i = i
	if isFloat {
		f, err := strconv.ParseFloat(text, 64)
		if err != nil && !errors.Is(err, strconv.ErrRange) {
			return nil, errJSON
		}
		return f, nil
	}
	if n, err := strconv.ParseInt(text, 10, 64); err == nil {
		return n, nil
	}
	if len(strings.TrimPrefix(text, "-")) > maxIntDigits {
		return nil, errJSON // Python 3.12 refuses an integer of more than 4300 digits, and converting one is quadratic
	}
	b, ok := new(big.Int).SetString(text, 10)
	if !ok {
		return nil, errJSON
	}
	return b, nil
}

func (p *jsonReader) str() (string, error) {
	p.i++ // the opening quote
	var b strings.Builder
	for {
		if p.i >= len(p.s) {
			return "", errJSON
		}
		c := p.s[p.i]
		switch {
		case c == '"':
			p.i++
			return b.String(), nil
		case c < 0x20:
			return "", errJSON
		case c != '\\':
			b.WriteByte(c)
			p.i++
			continue
		}
		p.i++
		if p.i >= len(p.s) {
			return "", errJSON
		}
		esc := p.s[p.i]
		p.i++
		switch esc {
		case '"', '\\', '/':
			b.WriteByte(esc)
		case 'b':
			b.WriteByte('\b')
		case 'f':
			b.WriteByte('\f')
		case 'n':
			b.WriteByte('\n')
		case 'r':
			b.WriteByte('\r')
		case 't':
			b.WriteByte('\t')
		case 'u':
			r, ok := p.hex4()
			if !ok {
				return "", errJSON
			}
			if r >= 0xd800 && r < 0xdc00 && strings.HasPrefix(p.s[p.i:], `\u`) {
				save := p.i
				p.i += 2
				if lo, ok := p.hex4(); ok && lo >= 0xdc00 && lo < 0xe000 {
					r = 0x10000 + (r-0xd800)<<10 + (lo - 0xdc00)
				} else {
					p.i = save
				}
			}
			if r >= 0xd800 && r < 0xe000 {
				r = utf8.RuneError // a lone surrogate: Python keeps it, a Go string cannot
			}
			b.WriteRune(r)
		default:
			return "", errJSON
		}
	}
}

func (p *jsonReader) hex4() (rune, bool) {
	if p.i+4 > len(p.s) {
		return 0, false
	}
	n, err := strconv.ParseUint(p.s[p.i:p.i+4], 16, 32)
	if err != nil || strings.ContainsAny(p.s[p.i:p.i+4], "+-_") {
		return 0, false
	}
	p.i += 4
	return rune(n), true
}

func (p *jsonReader) array(depth int) (value, error) {
	p.i++
	out := []value{}
	p.i = skipJSONSpace(p.s, p.i)
	if p.i < len(p.s) && p.s[p.i] == ']' {
		p.i++
		return out, nil
	}
	for {
		p.i = skipJSONSpace(p.s, p.i)
		v, err := p.value(depth + 1)
		if err != nil {
			return nil, err
		}
		out = append(out, v)
		p.i = skipJSONSpace(p.s, p.i)
		if p.i >= len(p.s) {
			return nil, errJSON
		}
		switch p.s[p.i] {
		case ',':
			p.i++
		case ']':
			p.i++
			return out, nil
		default:
			return nil, errJSON
		}
	}
}

func (p *jsonReader) object(depth int) (value, error) {
	p.i++
	out := NewObj()
	p.i = skipJSONSpace(p.s, p.i)
	if p.i < len(p.s) && p.s[p.i] == '}' {
		p.i++
		return out, nil
	}
	for {
		p.i = skipJSONSpace(p.s, p.i)
		if p.i >= len(p.s) || p.s[p.i] != '"' {
			return nil, errJSON
		}
		key, err := p.str()
		if err != nil {
			return nil, err
		}
		p.i = skipJSONSpace(p.s, p.i)
		if p.i >= len(p.s) || p.s[p.i] != ':' {
			return nil, errJSON
		}
		p.i++
		p.i = skipJSONSpace(p.s, p.i)
		v, err := p.value(depth + 1)
		if err != nil {
			return nil, err
		}
		out.Set(key, v)
		p.i = skipJSONSpace(p.s, p.i)
		if p.i >= len(p.s) {
			return nil, errJSON
		}
		switch p.s[p.i] {
		case ',':
			p.i++
		case '}':
			p.i++
			return out, nil
		default:
			return nil, errJSON
		}
	}
}

// isInt is isinstance(v, int) for a JSON value; Python's bool is an int too, and so it is here.
func isInt(v value) bool {
	switch v.(type) {
	case int, int64, *big.Int, bool:
		return true
	}
	return false
}

// bigOf is an integer value as a big.Int.
func bigOf(v value) *big.Int {
	switch v := v.(type) {
	case int:
		return big.NewInt(int64(v))
	case int64:
		return big.NewInt(v)
	case *big.Int:
		return v
	case bool:
		if v {
			return big.NewInt(1)
		}
		return big.NewInt(0)
	}
	return nil
}

// intIn reports v as an int in [0, n) when it is one, as `isinstance(i, int) and 0 <= i < n`.
func intIn(v value, n int) (int, bool) {
	b := bigOf(v)
	if b == nil || !b.IsInt64() {
		return 0, false
	}
	i := b.Int64()
	if i < 0 || i >= int64(n) {
		return 0, false
	}
	return int(i), true
}

// decodeRune is the first rune of s and its size.
func decodeRune(s string) (rune, int) {
	for _, r := range s {
		return r, len(string(r))
	}
	return 0, 0
}

// isNd says whether r is a decimal digit of any script (str.isdecimal for one character).
func isNd(r rune) bool { return unicode.Is(unicode.Nd, r) }

// marshalPy is json.dumps(v) with its defaults: ASCII only, a space after each comma and colon.
func marshalPy(v value) string {
	var b bytes.Buffer
	writePy(&b, v)
	return b.String()
}

func writePy(b *bytes.Buffer, v value) {
	switch v := v.(type) {
	case []value:
		b.WriteByte('[')
		for i, x := range v {
			if i > 0 {
				b.WriteString(", ")
			}
			writePy(b, x)
		}
		b.WriteByte(']')
	case *Obj:
		if v == nil {
			b.WriteString("null")
			return
		}
		b.WriteByte('{')
		for i, k := range v.keys {
			if i > 0 {
				b.WriteString(", ")
			}
			writePyString(b, k)
			b.WriteString(": ")
			writePy(b, v.m[k])
		}
		b.WriteByte('}')
	case string:
		writePyString(b, v)
	default:
		write(b, v)
	}
}

func writePyString(b *bytes.Buffer, s string) {
	b.WriteByte('"')
	for _, r := range s {
		switch {
		case r == '"':
			b.WriteString(`\"`)
		case r == '\\':
			b.WriteString(`\\`)
		case r == '\n':
			b.WriteString(`\n`)
		case r == '\r':
			b.WriteString(`\r`)
		case r == '\t':
			b.WriteString(`\t`)
		case r == '\b':
			b.WriteString(`\b`)
		case r == '\f':
			b.WriteString(`\f`)
		case r < 0x20 || r >= 0x7f && r < 0x10000 && r != 0x7f:
			fmt.Fprintf(b, `\u%04x`, r)
		case r >= 0x10000:
			r -= 0x10000
			fmt.Fprintf(b, `\u%04x\u%04x`, 0xd800+r>>10, 0xdc00+r&0x3ff)
		default:
			b.WriteRune(r)
		}
	}
	b.WriteByte('"')
}

// Marshal is json.dumps(o, ensure_ascii=False, separators=(",", ":")) of an answer.
func Marshal(o *Obj) []byte { return marshal(o) }

// ParseObject is json.loads of a text that holds one object.
func ParseObject(text string) (*Obj, error) {
	v, err := parseJSON(text)
	if err != nil {
		return nil, err
	}
	o, ok := v.(*Obj)
	if !ok {
		return nil, errJSON
	}
	return o, nil
}

// first is s[:n], or all of s when it is shorter.
func first[T any](s []T, n int) []T {
	if len(s) > n {
		return s[:n]
	}
	return s
}
