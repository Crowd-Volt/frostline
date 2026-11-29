package gesture

import "strings"

// The keys `type` types text with, on a US keyboard (frostline_core's USAGES and HID_EXTRA).

// TextKey is one character's key, and whether it is typed with shift.
type TextKey struct {
	Usage uint32
	Shift bool
}

const shiftUsage = 225 // keyboard left shift

// plainUsages are the characters that choose the HID route by themselves: lower-case letters, digits, space and '-'.
func plainUsage(r rune) (uint32, bool) {
	switch {
	case r >= 'a' && r <= 'z':
		return 4 + uint32(r-'a'), true
	case r >= '1' && r <= '9':
		return 30 + uint32(r-'1'), true
	case r == '0':
		return 39, true
	case r == ' ':
		return 44, true
	case r == '-':
		return 45, true
	}
	return 0, false
}

func textKey(r rune) (TextKey, bool) {
	if usage, ok := plainUsage(r); ok {
		return TextKey{Usage: usage}, true
	}
	if r >= 'A' && r <= 'Z' {
		usage, _ := plainUsage(r - 'A' + 'a')
		return TextKey{Usage: usage, Shift: true}, true
	}
	unshifted := []uint32{46, 47, 48, 49, 51, 52, 53, 54, 55, 56}
	if i := strings.IndexRune("=[]\\;'`,./", r); i >= 0 {
		return TextKey{Usage: unshifted[i]}, true
	}
	shifted := []uint32{30, 31, 32, 33, 34, 35, 36, 37, 38, 39, 45, 46, 47, 48, 49, 51, 52, 53, 54, 55, 56}
	if i := strings.IndexRune(`!@#$%^&*()_+{}|:"~<>?`, r); i >= 0 {
		return TextKey{Usage: shifted[i], Shift: true}, true
	}
	return TextKey{}, false
}

// PlainText reports whether `type` takes the HID route for text on its own.
func PlainText(text string) bool {
	return strings.IndexFunc(text, func(r rune) bool { _, ok := plainUsage(r); return !ok }) < 0
}

// TextKeys are the keys that type text. ok is false when a character has no US-keyboard key; missing are those characters.
func TextKeys(text string) (keys []TextKey, missing string, ok bool) {
	var none []rune
	for _, r := range text {
		key, found := textKey(r)
		if !found {
			none = append(none, r)
			continue
		}
		keys = append(keys, key)
	}
	if len(none) != 0 {
		return nil, string(none), false
	}
	return keys, "", true
}

// PlanText presses each key in turn, shift around the ones that need it, with gapMS after each.
func PlanText(keys []TextKey, gapMS int64) []Step {
	out := make([]Step, 0, 2*len(keys))
	for _, key := range keys {
		after := gapMS
		if key.Shift {
			out = append(out, Step{Kind: KeyDown, Delay: ms(10), Arg: keyboardPage, Reserved: shiftUsage})
			after = 10
		}
		out = append(out, Taps([]uint32{key.Usage}, 0, after)...)
		if key.Shift {
			out = append(out, Step{Kind: KeyUp, Delay: ms(gapMS), Arg: keyboardPage, Reserved: shiftUsage})
		}
	}
	return out
}
