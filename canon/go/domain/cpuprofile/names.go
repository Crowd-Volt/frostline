package cpuprofile

import (
	"strings"
	"unicode"

	"frostline/domain/lazyre"
)

// glue is what the compiler made itself: it belongs to whoever calls it.
const glue = "glue made by the compiler"

var (
	noise = []struct { //nolint:gochecknoglobals // a fixed table
		find *lazyre.Regexp
		with string
	}{
		{lazyre.New(`^@objc .*`), glue},
		{lazyre.New(`\bpartial apply forwarder for `), ""},
		{lazyre.New(`^merged `), ""},
		{lazyre.New(`^.*\breabstraction thunk helper.*`), glue},
		{lazyre.New(`^outlined .*`), glue},
		{lazyre.New(`^(?:generic |function signature )?specialization <.*?> of `), ""},
		{lazyre.New(`\bclosure #(\d+) .*? in `), "closure $1 in "},
		{lazyre.New(`\bimplicit closure #\d+ .*? in `), ""},
		{lazyre.New(`\((\w+) in _[0-9A-F]{32}\)`), "$1"},
		{lazyre.New(`\(extension in \w+\):`), ""},
		{lazyre.New(`\bprotocol witness for (.*?) in conformance .*`), "$1"},
		{lazyre.New(`^__swift_\w+.*`), glue},
		{lazyre.New(`\.(?:getter|read|modify) : .*$`), ""},
		{lazyre.New(`\.(setter|didset|willset) : .*$`), ".$1"},
	}
	generic = lazyre.New(`<[^()<>]*>([.(])`)
)

// Short is a demangled Swift name as one writes it, Type.function(label:): without the types, and without the names of module and of the
// system's largest modules. Any other name stays.
func Short(name, module string) string {
	name = Clip(name)
	if strings.HasPrefix(name, "-[") || strings.HasPrefix(name, "+[") || strings.Contains(name, "::") {
		return name
	}
	for _, n := range noise {
		name = n.find.ReplaceAllString(name, n.with)
	}
	for range 50 { // one pass takes the innermost of them
		next := generic.ReplaceAllString(name, "$1")
		if next == name {
			break
		}
		name = next
	}
	if head, rest, ok := strings.Cut(name, "("); ok && head != "" {
		name = head + "(" + labels(rest) + ")"
	}
	for _, m := range []string{module, "Swift", "Foundation", "SwiftUI", "UIKit"} {
		if m != "" {
			name = dropModule(name, m)
		}
	}
	return name
}

// nameMost is as much as is read of a name. The names come from the device, where an app may have written them as long as it likes, and one
// name stands in many lines of an answer.
const nameMost = 4 << 10

// Clip is a name of the device's in one plain line, cut when it is longer than any that says something to a reader. The app can name itself and
// its threads as it likes: a line break would begin a line of its own in a terminal and in the file, and an escape could paint over others.
func Clip(name string) string {
	if len(name) > nameMost {
		name = strings.ToValidUTF8(name[:nameMost], "") + "…"
	}
	return strings.Map(func(r rune) rune {
		if unicode.IsControl(r) || unicode.In(r, unicode.Cf, unicode.Zl, unicode.Zp) {
			return ' '
		}
		return r
	}, name)
}

// dropModule takes "M." from the front of every dotted name.
func dropModule(name, m string) string {
	var out strings.Builder
	for i := 0; i < len(name); {
		at := i == 0 || !part(name[i-1])
		if at && strings.HasPrefix(name[i:], m+".") && i+len(m)+1 < len(name) && part(name[i+len(m)+1]) {
			i += len(m) + 1
			continue
		}
		out.WriteByte(name[i])
		i++
	}
	return out.String()
}

func part(c byte) bool {
	return c == '_' || c == '.' || c >= '0' && c <= '9' || c >= 'a' && c <= 'z' || c >= 'A' && c <= 'Z' || c >= 0x80
}

// labels are the names of a function's arguments, from what stands after its first bracket.
func labels(rest string) string {
	var out strings.Builder
	deep, from := 0, 0
	add := func(arg string) {
		arg = strings.TrimSpace(arg)
		if arg == "" {
			return
		}
		label, _, named := strings.Cut(arg, ":")
		if !named {
			label = "_"
		}
		label, _, _ = strings.Cut(strings.TrimSpace(label), " ")
		out.WriteString(label + ":")
	}
	for i := range len(rest) {
		switch c := rest[i]; {
		case strings.IndexByte("([<{", c) >= 0:
			deep++
		case c == ')' && deep == 0:
			add(rest[from:i])
			return out.String()
		case strings.IndexByte(")]}", c) >= 0 || c == '>' && (i == 0 || rest[i-1] != '-'):
			deep--
		case c == ',' && deep == 0:
			add(rest[from:i])
			from = i + 1
		}
	}
	add(rest[from:])
	return out.String()
}

// Types is a demangled type's name without the names of module and of the system's largest modules.
func Types(name, module string) string {
	name = Clip(name)
	for _, m := range []string{module, "Swift", "SwiftUI", "Foundation", "Combine", "__C"} {
		if m != "" {
			name = dropModule(name, m)
		}
	}
	return name
}
