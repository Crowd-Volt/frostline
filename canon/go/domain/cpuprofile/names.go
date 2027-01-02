package cpuprofile

import (
	"regexp"
	"strings"
)

// glue is what the compiler made itself: it belongs to whoever calls it.
const glue = "glue made by the compiler"

var (
	noise = []struct { //nolint:gochecknoglobals // a fixed table
		find *regexp.Regexp
		with string
	}{
		{regexp.MustCompile(`^@objc .*`), glue},
		{regexp.MustCompile(`\bpartial apply forwarder for `), ""},
		{regexp.MustCompile(`^merged `), ""},
		{regexp.MustCompile(`^.*\breabstraction thunk helper.*`), glue},
		{regexp.MustCompile(`^outlined .*`), glue},
		{regexp.MustCompile(`^(?:generic |function signature )?specialization <.*?> of `), ""},
		{regexp.MustCompile(`\bclosure #(\d+) .*? in `), "closure $1 in "},
		{regexp.MustCompile(`\bimplicit closure #\d+ .*? in `), ""},
		{regexp.MustCompile(`\((\w+) in _[0-9A-F]{32}\)`), "$1"},
		{regexp.MustCompile(`\(extension in \w+\):`), ""},
		{regexp.MustCompile(`\bprotocol witness for (.*?) in conformance .*`), "$1"},
		{regexp.MustCompile(`^__swift_\w+.*`), glue},
		{regexp.MustCompile(`\.(?:getter|read|modify) : .*$`), ""},
		{regexp.MustCompile(`\.(setter|didset|willset) : .*$`), ".$1"},
	}
	generic = regexp.MustCompile(`<[^()<>]*>([.(])`)
)

// Short is a demangled Swift name as one writes it, Type.function(label:): without the types, and without the names of module and of the
// system's largest modules. Any other name stays.
func Short(name, module string) string {
	if strings.HasPrefix(name, "-[") || strings.HasPrefix(name, "+[") || strings.Contains(name, "::") {
		return name
	}
	for _, n := range noise {
		name = n.find.ReplaceAllString(name, n.with)
	}
	for {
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
