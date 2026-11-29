package typing

import (
	"slices"
	"strings"

	"frostline/domain/observe"
)

// fieldClasses name an editable node beside its flags (frostline_look.FIELD_CLASSES).
func fieldClasses() []string { return []string{"TextField", "TextView", "SearchField", "SecureText"} }

func editable(n *observe.Node) bool {
	return n.Visible != nil && *n.Visible && len(n.Center) != 0 && len(n.Frame) == 4 &&
		(n.Field || n.Secure || n.IsSecure ||
			slices.ContainsFunc(fieldClasses(), func(part string) bool { return strings.Contains(n.Class, part) }))
}

type surface struct {
	frame [4]float64
	pid   int32
}

func surfaceOf(n *observe.Node) surface {
	return surface{pid: n.PID, frame: [4]float64(n.Frame)}
}

func shownValue(n *observe.Node) string {
	for _, text := range [...]string{n.Value, n.Text, n.Label} {
		if text != "" {
			return text
		}
	}
	return ""
}

// EchoScope identifies the one editable surface the text went into, without storing its text or accessibility identifier
// (frostline_core.typed_echo_scope), so that `wait-for` does not read the typed text as the app's answer. before and after
// are the screens in interface points; into is the centre of --into's field; typed is empty for a secret, whose surface must
// be a secure one. nil when no one surface stands out.
func EchoScope(before, after []observe.Node, into []float64, typed string, secret bool, salt string) *observe.TypedScope {
	old := map[surface]string{}
	for i := range before {
		if editable(&before[i]) {
			old[surfaceOf(&before[i])] = shownValue(&before[i])
		}
	}
	wanted := ""
	if typed != "" {
		wanted = observe.FoldLabel(typed)
	}
	found := map[surface]*observe.TypedScope{}
	for i := range after {
		n := &after[i]
		if !editable(n) {
			continue
		}
		secure := n.Secure || n.IsSecure
		if secret && !secure || !secret && (wanted == "" || !strings.Contains(observe.FoldLabel(shownValue(n)), wanted)) {
			continue
		}
		at, f := surfaceOf(n), n.Frame
		if len(into) == 2 {
			if into[0] < f[0] || into[0] > f[0]+f[2] || into[1] < f[1] || into[1] > f[1]+f[3] {
				continue
			}
		} else if was, seen := old[at]; !seen || was == shownValue(n) {
			continue
		}
		scope := &observe.TypedScope{Frame: slices.Clone(f), Secure: secure}
		if n.PID != 0 {
			pid := int(n.PID)
			scope.PID = &pid
		}
		if secure && salt != "" {
			id := observe.EvidenceDigest(salt, observe.FoldLabel(n.Identifier))
			label := observe.EvidenceDigest(salt, observe.FoldLabel(n.Label))
			scope.IDHash, scope.LabelHash = &id, &label
		}
		found[at] = scope
	}
	if len(found) != 1 {
		return nil
	}
	for _, scope := range found {
		return scope
	}
	return nil
}
