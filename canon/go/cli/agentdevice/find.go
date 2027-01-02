package agentdevice

import (
	"context"
	"strconv"
	"strings"
	"time"
)

var findLocators = flagSet("any", "text", "label", "value", "role", "id")

// findScore is how well a node answers a find: 2 when one of its texts is the query, 1 when one holds it, 0 when none does.
func (n *node) findScore(locator, query string) int {
	texts := []string{n.Label, n.Value, n.Identifier}
	switch locator {
	case "label":
		texts = texts[:1]
	case "value":
		texts = texts[1:2]
	case "id":
		texts = texts[2:]
	case "role":
		if n.roleNamed(query) {
			return 2
		}
		texts = []string{n.Kind}
	}
	best := 0
	for _, text := range texts {
		switch text = foldText(text); {
		case text == query:
			return 2
		case strings.Contains(text, query):
			best = 1
		}
	}
	return best
}

// findBest are the nodes that answer a find best: whole matches when there are any, else partial ones.
func findBest(nodes []node, locator, query string) []*node {
	var found [3][]*node
	query = foldText(query)
	for i := range nodes {
		score := nodes[i].findScore(locator, query)
		found[score] = append(found[score], &nodes[i])
	}
	if len(found[2]) > 0 {
		return found[2]
	}
	return found[1]
}

// finding is a parsed find: what to look for and what to do with it.
type finding struct {
	locator, query string
	action         string
	value          string
	limit          time.Duration
}

// findAction are the words an action takes after it: none, one of a few, or a text.
func (f *finding) act(p *commandParams, words []string) *rpcError {
	action := "click"
	if len(words) > 0 {
		action, words = strings.ToLower(words[0]), words[1:]
	}
	switch action {
	case "press", "tap":
		action = "click"
	case "get":
		if len(words) != 1 || words[0] != "text" && words[0] != "attrs" {
			return invalid("find ... get takes text or attrs", "invalid_args")
		}
		f.value, words = words[0], nil
	case "fill", "type":
		text, refused := typedText(words, action == "fill" && len(words) > 0)
		if refused != nil {
			return refused
		}
		f.value, words = text, nil
	case "wait":
		rest, limit, refused := waitLimit(p, append([]string{action}, words...))
		if refused != nil {
			return refused
		}
		f.limit, words = limit, rest[1:]
	case "click", "focus", "exists", "list":
	default:
		return &rpcError{Code: codeInvalidArgs, Reason: "invalid_args", Message: "find cannot " + strconv.Quote(clip(action, 40)),
			Hint: "find QUERY list shows every match with its ref; then use the command on the ref"}
	}
	if len(words) > 0 {
		return invalid("find ... "+action+" takes no "+strconv.Quote(clip(words[0], 40)), "invalid_args")
	}
	f.action = action
	return nil
}

// cmdFind finds by text, label, value, role or id and taps it, types into it, reads it, lists the matches or waits for one.
func cmdFind(ctx context.Context, a *Adapter, s *session, p *commandParams) (any, error) {
	words := p.Positionals
	f := finding{locator: "any"}
	if len(words) > 1 && findLocators[strings.ToLower(words[0])] {
		f.locator, words = strings.ToLower(words[0]), words[1:]
	}
	if len(words) == 0 || foldText(words[0]) == "" {
		return nil, invalid("find takes a text to look for", "invalid_args")
	}
	f.query = words[0]
	if refused := f.act(p, words[1:]); refused != nil {
		return nil, refused
	}
	first, last := flagBool(p, "findFirst"), flagBool(p, "findLast")
	if first && last {
		return nil, invalid("--first and --last do not go together", "invalid_args")
	}
	var got screen
	var found []*node
	look := func() (bool, error) {
		var err error
		got, err = a.read(ctx)
		found = findBest(got.nodes, f.locator, f.query)
		return len(found) > 0, err
	}
	waited, _, err := a.until(ctx, f.limit, look)
	if err != nil {
		return nil, err
	}
	what := f.locator + " " + strconv.Quote(f.query)
	if f.action == "list" { // the refs of a list are for the next command, so its frame becomes the session's, as a snapshot's does
		s.keep(&got)
		matches := make([]map[string]any, 0, len(found))
		for _, n := range found {
			matches = append(matches, map[string]any{"ref": n.Ref, "node": n})
		}
		return map[string]any{"matches": matches, "refsGeneration": got.gen}, nil
	}
	if len(found) == 0 {
		if f.action == "wait" {
			return nil, waitedOut("wait_target_absent", "nothing matched "+clip(what, 200), waited)
		}
		return nil, notFound(what)
	}
	switch f.action {
	case "exists":
		return map[string]any{"found": true}, nil
	case "wait":
		return map[string]any{"found": true, "waitedMs": waited}, nil
	}
	switch {
	case first:
		found = found[:1]
	case last:
		found = found[len(found)-1:]
	}
	n, refused := got.one(what, found, false)
	if refused != nil {
		return nil, refused
	}
	if f.action == "get" {
		return got.show(n, f.value), nil
	}
	t := got.target(n)
	t.by = what
	switch f.action {
	case "fill":
		return a.fill(ctx, s, p, &t, f.value)
	case "type":
		if _, err := a.press(ctx, s, p, &t); err != nil {
			return nil, err
		}
		if err := a.typeFocused(ctx, s, f.value, false); err != nil {
			return nil, err
		}
		return map[string]any{"message": typedWords("Typed", f.value)}, nil
	}
	return a.press(ctx, s, p, &t)
}
