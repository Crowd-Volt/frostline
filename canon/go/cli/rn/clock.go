package rn

import (
	"regexp"
	"slices"
	"strings"
	"unicode"
)

// The status bar changes by itself: its clock each minute, its battery now and then. Neither is a change of the screen, and neither is a word
// that the app shows.

// halfDay is how a clock says which half of the day it is, in the languages of iOS that do, and what some write after every time.
const halfDay = `(?:[ap][\s\p{Z}]?\.?[\s\p{Z}]?m\.?|上午|下午|午前|午後|凌晨|清晨|早上|中午|晚上|오전|오후|ص|م|ق\.ظ\.?|ب\.ظ\.?|לפנה״צ|אחה״צ` +
	`|[πμ]\.[\s\p{Z}]?μ\.?|sa|ch|öö|ös|fm|em|ap\.?|ip\.?|de\.?|du\.?|dop\.?|odp\.?|дп|пп|пр\.об\.?|сл\.об\.?|ptg?|pg|ก่อนเที่ยง|หลังเที่ยง|ч\.?|น\.?|uhr)`

// clockRx is a time of day as a status bar writes it: "10:27", "10:27 PM", "PM 10:27", "6 h 13", and in the digits of any language. clockDotRx is
// one with a dot, as in Finnish and Danish, which may be another number too.
var (
	clockRx = regexp.MustCompile(`(?i)(?:^(?:` + halfDay + `[\s\p{Z}]?)?\p{Nd}{1,2}(?:[:：∶]|[\s\p{Z}]?h[\s\p{Z}]?)\p{Nd}{2}(?:[\s\p{Z}]?` + halfDay + `)?$` +
		`|^` + halfDay + `[\s\p{Z}]?\p{Nd}{1,2}\.\p{Nd}{2}$|^\p{Nd}{1,2}\.\p{Nd}{2}[\s\p{Z}]?` + halfDay + `$)`)
	clockDotRx = regexp.MustCompile(`^\p{Nd}{1,2}\.\p{Nd}{2}$`)
	batteryRx  = regexp.MustCompile(`(?i)^battery\b.{0,4}\p{Nd}{1,3}[\s\p{Z}]?[%٪].{0,20}$|^\p{Nd}{1,3}[\s\p{Z}]?[%٪] battery\b.{0,20}$`)
)

// bare is label without the marks that only say which way it is written, as a clock in Arabic or Hebrew has them.
func bare(label string) string {
	return strings.TrimSpace(strings.Map(func(r rune) rune {
		if unicode.Is(unicode.Cf, r) {
			return -1
		}
		return r
	}, label))
}

// isClock says whether label is a time of day and nothing else.
func isClock(label string) bool { return clockRx.MatchString(bare(label)) }

// sameScreen says whether two looks show the same words, the clock and the battery left out.
func sameScreen(a, b []string) bool {
	words := func(labels []string) []string {
		return slices.DeleteFunc(slices.Clone(labels), func(label string) bool {
			label = bare(label)
			return isClock(label) || clockDotRx.MatchString(label) || batteryRx.MatchString(label)
		})
	}
	return slices.Equal(words(a), words(b))
}

// statusBarBelow is where every phone's status bar has ended, in points from the top: its items stand in the middle of it, above this line,
// and an app's title below.
const statusBarBelow = 40

// ofStatusBar says whether a row of `look` is the status bar's clock or battery, in whatever language: it stands at the top, with a number.
func ofStatusBar(row map[string]any) bool {
	y, placed := row["y"].(float64)
	return placed && y < statusBarBelow && strings.ContainsFunc(text(row, "label"), unicode.IsNumber)
}
