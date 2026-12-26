package typecheck

import (
	"slices"
	"strings"

	"frostline/codemode"
)

// keywordParens are the words before a ( that is not a call's argument list.
var keywordParens = []string{"if", "for", "while", "switch", "catch", "return", "typeof", "await", "with", "in", "of", "case", "throw"}

func opens(t token) bool {
	return t.kind == punct && (t.text == "(" || t.text == "[" || t.text == "{" || t.text == "${")
}
func closes(t token) bool {
	return t.kind == punct && (t.text == ")" || t.text == "]" || t.text == "}")
}

// matching is the index of the bracket that the closing one at end closes, or -1.
func matching(found []token, end int) int {
	depth := 0
	for i := end; i >= 0; i-- {
		switch {
		case closes(found[i]):
			depth++
		case opens(found[i]):
			if depth--; depth == 0 {
				return i
			}
		}
	}
	return -1
}

// word says whether t is the keyword or name w.
func (t token) word(w string) bool { return t.kind == identifier && t.text == w }

// caught says whether offset is inside a try block that has a catch, where the worker's throw for a missing member is the
// script's own to handle.
func caught(found []token, offset int) bool {
	var open []int // the brackets around offset, then those after it as they open and close
	around := 0    // how many of open are still around offset
	past := false
	for i, t := range found {
		if !past && t.start >= offset {
			past, around = true, len(open)
		}
		switch {
		case opens(t):
			open = append(open, i)
		case closes(t) && len(open) > 0:
			from := open[len(open)-1]
			open = open[:len(open)-1]
			if !past || len(open) >= around {
				continue
			}
			around = len(open)
			if from > 0 && found[from].is("{") && found[from-1].word("try") && i+1 < len(found) && found[i+1].word("catch") {
				return true
			}
		}
	}
	return false
}

// callee is the names of the call chain before the ( at paren: d.on("b").tap( is [d on() tap] and g.members[0].tap( is
// [g members[] tap]; nil when it is not one.
func callee(found []token, paren int) []string {
	i := paren - 1
	if i >= 0 && found[i].is(">") { // explicit type arguments: scroll_until<string>(
		for depth := 0; i >= 0; {
			switch {
			case found[i].is(">"):
				depth++
			case found[i].is("<"):
				depth--
			}
			i--
			if depth == 0 {
				break
			}
		}
	}
	var chain []string
	called, indexed := false, false
	for i >= 0 {
		t := found[i]
		switch {
		case t.is(")"):
			open := matching(found, i)
			if open < 1 {
				return nil
			}
			i, called = open-1, true
			continue
		case t.is("]"):
			open := matching(found, i)
			if open < 1 {
				return nil
			}
			i, indexed = open-1, true
			continue
		case t.is("!"):
			i--
			continue
		case t.kind != identifier:
			return nil
		}
		name := t.text
		if called {
			name += "()"
		}
		if indexed {
			name += "[]"
		}
		chain = append(chain, name)
		called, indexed = false, false
		if i > 0 && (found[i-1].is(".") || found[i-1].is("?.")) {
			i -= 2
			continue
		}
		slices.Reverse(chain)
		return chain
	}
	return nil
}

// enclosingCall is the call chain whose arguments hold the token at offset, or whose callee it names (a missing argument is
// reported there); nil when it is in no argument list, such as a statement inside a callback's body.
func enclosingCall(found []token, offset int) []string {
	at := len(found) - 1
	for at >= 0 && found[at].start > offset {
		at--
	}
	if at < 0 {
		return nil
	}
	if found[at].kind == identifier {
		head := at
		for head+2 < len(found) && (found[head+1].is(".") || found[head+1].is("?.")) {
			head += 2
		}
		if head+1 < len(found) && found[head+1].is("(") {
			return callee(found, head+1)
		}
	}
	var stack []int
	for i := range at {
		switch {
		case opens(found[i]):
			stack = append(stack, i)
		case closes(found[i]) && len(stack) > 0:
			stack = stack[:len(stack)-1]
		}
	}
	for _, open := range slices.Backward(stack) {
		if open == 0 {
			if found[open].is("{") {
				return nil
			}
			continue
		}
		before := found[open-1]
		switch {
		case found[open].is("{") && slices.Contains([]string{")", "=>", ";", "{", "}", "else", "try", "do", "finally", "catch"}, before.text):
			return nil // a block: what is inside is a statement, not an argument
		case !found[open].is("("):
		case before.kind == identifier && !slices.Contains(keywordParens, before.text) || before.is(")") || before.is("]") || before.is(">"):
			return callee(found, open)
		}
	}
	return nil
}

// deviceVariables are the names the script binds to a device handle or a group of them: d, b = d.on("b"), g = d.all(),
// m = g.members[0], other = b.
func deviceVariables(found []token) map[string]bool {
	names := map[string]bool{"d": true}
	for added := true; added; {
		added = false
		for i := 1; i+1 < len(found); i++ {
			if !found[i].is("=") || found[i-1].kind != identifier || names[found[i-1].text] || !names[found[i+1].text] {
				continue
			}
			rest := found[i+2:]
			handle := len(rest) > 2 && rest[0].is(".") && (rest[1].text == "on" && rest[2].is("(") ||
				rest[1].text == "all" && rest[2].is("(") || rest[1].text == "members" && rest[2].is("["))
			alias := len(rest) == 0 || rest[0].is(";") || rest[0].is(",") || rest[0].kind == identifier
			if handle || alias {
				names[found[i-1].text], added = true, true
			}
		}
	}
	return names
}

// handleSteps are the links of a chain that lead from one handle to another: another device, a group, a group's member.
var handleSteps = []string{"on()", "all()", "members[]"}

// ownCall says whether chain calls d (or a device or group handle), fl, review or search.
func ownCall(chain []string, devices map[string]bool, surface *Surface) bool {
	if len(chain) == 0 {
		return false
	}
	root, rest := chain[0], chain[1:]
	switch {
	case root == "search":
		return len(rest) == 0
	case root == "review":
		return len(rest) > 0 && slices.Contains([]string{"compare", "flow"}, strings.TrimSuffix(rest[0], "()"))
	case root == "fl":
		return len(rest) > 0 && slices.Contains(surface.Helpers, strings.TrimSuffix(rest[0], "()"))
	case !devices[strings.TrimSuffix(root, "()")]:
		return false
	}
	for len(rest) > 0 && slices.Contains(handleSteps, rest[0]) {
		rest = rest[1:]
	}
	return slices.Contains(surface.Methods, strings.Join(rest, "."))
}

// createdNames are the device names the script itself creates: d.on("x", {create: true}), d.on({name: "x", create: true}) and
// d.fork({name: "x"}).
func createdNames(found []token) []string {
	var names []string
	for i := 1; i+1 < len(found); i++ {
		verb := found[i].text
		if verb != "on" && verb != "fork" || !found[i+1].is("(") || !found[i-1].is(".") && !found[i-1].is("?.") {
			continue
		}
		end, depth := i+1, 0
		for ; end < len(found); end++ {
			switch {
			case found[end].is("("):
				depth++
			case found[end].is(")"):
				depth--
			}
			if depth == 0 {
				break
			}
		}
		inside := found[i+2 : max(i+2, min(end, len(found)))]
		if verb == "on" && !slices.ContainsFunc(inside, func(t token) bool { return t.text == "create" }) {
			continue
		}
		name := ""
		if verb == "on" && len(inside) > 0 && inside[0].kind == text {
			name = inside[0].text
		}
		for at := 0; name == "" && at+2 < len(inside); at++ {
			if inside[at].text == "name" && inside[at+1].is(":") && inside[at+2].kind == text {
				name = inside[at+2].text
			}
		}
		if codemode.IsDeviceName(name) && !slices.Contains(names, name) {
			names = append(names, name)
		}
	}
	return names
}
