// Copied from canon/go/api/wire/strict.go (resident-worker is its own module): the strict JSON rules of the control socket.
package main

import (
	"errors"
	"math"
	"strconv"
	"unicode/utf16"
	"unicode/utf8"
)

// ctrlMaxDepth bounds the nesting of any frame payload. Deeper payloads are refused before decoding allocates.
const ctrlMaxDepth = 32

// errCtrlProtocol is the class of every framing or payload refusal. A peer that sends one gets its connection closed.
var errCtrlProtocol = errors.New("wire: protocol error")

type ctrlProtocolError struct{ reason string }

func (e *ctrlProtocolError) Error() string   { return "wire: " + e.reason }
func (e *ctrlProtocolError) Is(t error) bool { return t == errCtrlProtocol }
func ctrlRefuse(reason string) error         { return &ctrlProtocolError{reason} }

// Validate checks that payload is exactly one strict JSON value: valid UTF-8, RFC 8259 grammar, no duplicate keys in any
// object, no lone surrogate escapes, nesting at most ctrlMaxDepth, and no trailing bytes other than JSON whitespace. NaN and
// Infinity are not JSON and fail the grammar. These are the retired Python decoder's rules (frostline_ctrl_sock._decode), made
// stricter on lone surrogates, which Python accepts and Go's decoder would silently replace with U+FFFD.
func ctrlValidate(payload []byte) error {
	if !utf8.Valid(payload) {
		return ctrlRefuse("invalid UTF-8")
	}
	s := ctrlScanner{b: payload}
	s.ws()
	if err := s.value(0); err != nil {
		return err
	}
	s.ws()
	if s.i != len(s.b) {
		return ctrlRefuse("trailing data after JSON value")
	}
	return nil
}

type ctrlScanner struct {
	b []byte
	i int
}

func (s *ctrlScanner) ws() {
	for s.i < len(s.b) {
		switch s.b[s.i] {
		case ' ', '\t', '\n', '\r':
			s.i++
		default:
			return
		}
	}
}

func (s *ctrlScanner) value(depth int) error {
	if s.i >= len(s.b) {
		return ctrlRefuse("invalid JSON payload")
	}
	switch c := s.b[s.i]; {
	case c == '{':
		return s.object(depth + 1)
	case c == '[':
		return s.array(depth + 1)
	case c == '"':
		_, err := s.str()
		return err
	case c == '-' || (c >= '0' && c <= '9'):
		return s.number()
	default:
		for _, lit := range [...]string{"true", "false", "null"} {
			if len(s.b)-s.i >= len(lit) && string(s.b[s.i:s.i+len(lit)]) == lit {
				s.i += len(lit)
				return nil
			}
		}
		return ctrlRefuse("invalid JSON payload")
	}
}

func (s *ctrlScanner) object(depth int) error {
	if depth > ctrlMaxDepth {
		return ctrlRefuse("JSON nesting too deep")
	}
	s.i++
	s.ws()
	if s.i < len(s.b) && s.b[s.i] == '}' {
		s.i++
		return nil
	}
	seen := map[string]struct{}{}
	for {
		s.ws()
		if s.i >= len(s.b) || s.b[s.i] != '"' {
			return ctrlRefuse("invalid JSON payload")
		}
		key, err := s.str()
		if err != nil {
			return err
		}
		if _, dup := seen[key]; dup {
			return ctrlRefuse("duplicate JSON field")
		}
		seen[key] = struct{}{}
		s.ws()
		if s.i >= len(s.b) || s.b[s.i] != ':' {
			return ctrlRefuse("invalid JSON payload")
		}
		s.i++
		s.ws()
		if err := s.value(depth); err != nil {
			return err
		}
		s.ws()
		if s.i >= len(s.b) {
			return ctrlRefuse("invalid JSON payload")
		}
		switch s.b[s.i] {
		case ',':
			s.i++
		case '}':
			s.i++
			return nil
		default:
			return ctrlRefuse("invalid JSON payload")
		}
	}
}

func (s *ctrlScanner) array(depth int) error {
	if depth > ctrlMaxDepth {
		return ctrlRefuse("JSON nesting too deep")
	}
	s.i++
	s.ws()
	if s.i < len(s.b) && s.b[s.i] == ']' {
		s.i++
		return nil
	}
	for {
		s.ws()
		if err := s.value(depth); err != nil {
			return err
		}
		s.ws()
		if s.i >= len(s.b) {
			return ctrlRefuse("invalid JSON payload")
		}
		switch s.b[s.i] {
		case ',':
			s.i++
		case ']':
			s.i++
			return nil
		default:
			return ctrlRefuse("invalid JSON payload")
		}
	}
}

func ctrlHex4(b []byte) (rune, bool) {
	if len(b) < 4 {
		return 0, false
	}
	var r rune
	for _, c := range b[:4] {
		r <<= 4
		switch {
		case c >= '0' && c <= '9':
			r |= rune(c - '0')
		case c >= 'a' && c <= 'f':
			r |= rune(c-'a') + 10
		case c >= 'A' && c <= 'F':
			r |= rune(c-'A') + 10
		default:
			return 0, false
		}
	}
	return r, true
}

// str scans a string starting at the opening quote and returns its decoded value (used for duplicate-key comparison, so two
// spellings of one key, such as "a" and "a", count as the same key).
func (s *ctrlScanner) str() (string, error) {
	s.i++
	var out []byte
	start := s.i
	for s.i < len(s.b) {
		c := s.b[s.i]
		switch {
		case c == '"':
			out = append(out, s.b[start:s.i]...)
			s.i++
			return string(out), nil
		case c < 0x20:
			return "", ctrlRefuse("invalid JSON payload")
		case c == '\\':
			out = append(out, s.b[start:s.i]...)
			s.i++
			if s.i >= len(s.b) {
				return "", ctrlRefuse("invalid JSON payload")
			}
			switch e := s.b[s.i]; e {
			case '"', '\\', '/':
				out = append(out, e)
				s.i++
			case 'b':
				out = append(out, '\b')
				s.i++
			case 'f':
				out = append(out, '\f')
				s.i++
			case 'n':
				out = append(out, '\n')
				s.i++
			case 'r':
				out = append(out, '\r')
				s.i++
			case 't':
				out = append(out, '\t')
				s.i++
			case 'u':
				r, ok := ctrlHex4(s.b[s.i+1:])
				if !ok {
					return "", ctrlRefuse("invalid JSON payload")
				}
				s.i += 5
				if utf16.IsSurrogate(r) {
					if r >= 0xDC00 || len(s.b)-s.i < 6 || s.b[s.i] != '\\' || s.b[s.i+1] != 'u' {
						return "", ctrlRefuse("lone surrogate in JSON string")
					}
					lo, ok := ctrlHex4(s.b[s.i+2:])
					if !ok || lo < 0xDC00 || lo > 0xDFFF {
						return "", ctrlRefuse("lone surrogate in JSON string")
					}
					s.i += 6
					r = utf16.DecodeRune(r, lo)
				}
				out = utf8.AppendRune(out, r)
			default:
				return "", ctrlRefuse("invalid JSON payload")
			}
			start = s.i
		default:
			s.i++
		}
	}
	return "", ctrlRefuse("invalid JSON payload")
}

func ctrlDigits(s *ctrlScanner) int {
	n := 0
	for s.i < len(s.b) && s.b[s.i] >= '0' && s.b[s.i] <= '9' {
		s.i++
		n++
	}
	return n
}

func (s *ctrlScanner) number() error {
	start, float := s.i, false
	if s.b[s.i] == '-' {
		s.i++
	}
	if s.i >= len(s.b) {
		return ctrlRefuse("invalid JSON payload")
	}
	if s.b[s.i] == '0' {
		s.i++
	} else if ctrlDigits(s) == 0 {
		return ctrlRefuse("invalid JSON payload")
	}
	if s.i < len(s.b) && s.b[s.i] == '.' {
		float = true
		s.i++
		if ctrlDigits(s) == 0 {
			return ctrlRefuse("invalid JSON payload")
		}
	}
	if s.i < len(s.b) && (s.b[s.i] == 'e' || s.b[s.i] == 'E') {
		float = true
		s.i++
		if s.i < len(s.b) && (s.b[s.i] == '+' || s.b[s.i] == '-') {
			s.i++
		}
		if ctrlDigits(s) == 0 {
			return ctrlRefuse("invalid JSON payload")
		}
	}
	// Python's parse_float turns 1e400 into inf and the ctrl_sock decoder refuses it; integers are unbounded there.
	if float {
		if v, err := strconv.ParseFloat(string(s.b[start:s.i]), 64); err != nil || math.IsInf(v, 0) {
			return ctrlRefuse("non-finite JSON value")
		}
	}
	return nil
}
