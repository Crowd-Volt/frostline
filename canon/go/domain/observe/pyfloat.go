package observe

import (
	"errors"
	"math"
	"strconv"
	"strings"
)

// PyFloat is a number that Python's json module writes as a float: whole values keep their ".0" (55.0, not 55), so a
// caller that distinguishes int from float after json.loads sees the same type from the native and the Python verb.
// The text is Python's float repr: the shortest digits that read back exactly, with an exponent below 1e-4 and from 1e16.
type PyFloat float64

// MarshalJSON writes the value as Python's json.dumps writes a float. Not-a-number and infinity have no JSON form.
func (f PyFloat) MarshalJSON() ([]byte, error) {
	v := float64(f)
	if math.IsNaN(v) || math.IsInf(v, 0) {
		return nil, errors.New("a float with no JSON form")
	}
	if v == 0 {
		if math.Signbit(v) {
			return []byte("-0.0"), nil
		}
		return []byte("0.0"), nil
	}
	if abs := math.Abs(v); abs < 1e-4 || abs >= 1e16 {
		text := strconv.FormatFloat(v, 'e', -1, 64) // 1e-05, 1.5e+16: the same shape Python prints
		return []byte(text), nil
	}
	text := strconv.FormatFloat(v, 'f', -1, 64)
	if !strings.Contains(text, ".") {
		text += ".0"
	}
	return []byte(text), nil
}
