package agentdevice

import (
	"context"
	"encoding/json"
	"math"
	"strconv"
	"strings"
	"time"

	"frostline/domain/observe"
)

// screen is one read of the device's screen.
type screen struct {
	alert    *observe.SystemAlert
	nodes    []node
	tree     []treeNode // every node with its class and state, which the rows leave out
	size     [2]float64
	gen      uint64
	keyboard bool // the software keyboard is up
	whole    bool // every row of the screen is in nodes; without it nothing is said to be gone
}

// rows reads what the screen shows, with refs. It leaves the session's frame alone: a bare ref goes on naming the node of
// the last snapshot the client was shown, and the core refuses it when that node is no longer there.
func (a *Adapter) rows(ctx context.Context) (screen, error) {
	out, err := a.call(ctx, "look", map[string]any{"only": "all", "all_labels": true})
	if err != nil {
		return screen{}, err
	}
	var reply lookReply
	if json.Unmarshal(out, &reply) != nil {
		return screen{}, errUnread
	}
	nodes, gen := mapRows(reply.Rows, false)
	keyboard := false
	for i := range reply.Rows {
		keyboard = keyboard || reply.Rows[i].Keyboard
	}
	frameNodes(nodes, reply.Labels)
	if gen == 0 {
		gen = reply.Gen
	}
	return screen{nodes: nodes, gen: gen, keyboard: keyboard, alert: reply.Alert, size: [2]float64{reply.Width, reply.Height},
		whole: reply.Total <= len(reply.Rows) && !reply.Truncated && reply.Skipped == 0}, nil
}

var errUnread = &rpcError{Code: codeFailed, Message: "the device's screen could not be read"}

// read is rows with the state of each node: the tree says which control is disabled, which field has the focus, which
// button is a switch, and how a password field is called.
func (a *Adapter) read(ctx context.Context) (screen, error) {
	got, err := a.rows(ctx)
	if err != nil {
		return got, err
	}
	out, err := a.call(ctx, "look", map[string]any{"raw": true})
	if err != nil {
		return got, err
	}
	var reply struct {
		Nodes []treeNode `json:"nodes"`
	}
	if json.Unmarshal(out, &reply) != nil {
		return got, errUnread
	}
	got.tree = reply.Nodes
	stateNodes(got.nodes, got.tree)
	return got, nil
}

// pollEvery is the pause between two looks of a wait.
const pollEvery = 250 * time.Millisecond

// maxWaitMs is the longest wait served: a request ends after ten minutes, and a wait must end well before it.
const maxWaitMs = 300_000

// defaultWaitMs is a wait with no time named.
const defaultWaitMs = 10_000

// rest pauses a wait and lets other commands run meanwhile.
func (a *Adapter) rest(ctx context.Context, d time.Duration) error {
	a.mu.Unlock()
	defer a.mu.Lock()
	timer := time.NewTimer(d)
	defer timer.Stop()
	select {
	case <-ctx.Done():
		return ctx.Err()
	case <-timer.C:
		return nil
	}
}

// until asks probe at once and then every pollEvery until it says yes, fails, or the time is over.
func (a *Adapter) until(ctx context.Context, limit time.Duration, probe func() (bool, error)) (waitedMs int64, held bool, err error) {
	started := a.now()
	for {
		held, err = probe()
		waited := a.now().Sub(started)
		if err != nil || held || waited >= limit {
			return waited.Milliseconds(), held, err
		}
		if err := a.rest(ctx, min(pollEvery, limit-waited)); err != nil {
			return 0, false, err
		}
	}
}

// milliseconds reads a time a client writes; ok is false when it is not a whole number in bounds.
func milliseconds(word string) (time.Duration, bool) {
	v, err := strconv.ParseUint(word, 10, 32)
	return time.Duration(v) * time.Millisecond, err == nil && v <= maxWaitMs //nolint:gosec // bounded by maxWaitMs
}

func numeric(word string) bool { _, err := strconv.ParseFloat(word, 64); return err == nil }

var errTime = invalid("the time is a whole number of milliseconds, 0 to "+strconv.Itoa(maxWaitMs), "invalid_args")

// waitLimit takes the time off the end of words: the last one when it is a number, else --timeout, else the default.
func waitLimit(p *commandParams, words []string) ([]string, time.Duration, *rpcError) {
	if n := len(words); n > 1 && numeric(words[n-1]) {
		limit, ok := milliseconds(words[n-1])
		if !ok {
			return nil, 0, errTime
		}
		return words[:n-1], limit, nil
	}
	v, given, ok := flagNumber(p, "timeoutMs")
	switch {
	case !ok || given && (v < 0 || v > maxWaitMs || v != math.Trunc(v)):
		return nil, 0, errTime
	case given:
		return words, time.Duration(v) * time.Millisecond, nil
	}
	return words, defaultWaitMs * time.Millisecond, nil
}

// cmdWait serves every form of wait: a time, text, a ref, a selector, absent SELECTOR, stable.
func cmdWait(ctx context.Context, a *Adapter, s *session, p *commandParams) (any, error) {
	words := p.Positionals
	if len(words) == 0 {
		return nil, invalid("wait takes a time in ms, text, @ref, a selector, absent SELECTOR, or stable", "invalid_args")
	}
	if len(words) == 1 && numeric(words[0]) {
		pause, ok := milliseconds(words[0])
		if !ok {
			return nil, errTime
		}
		if err := a.rest(ctx, pause); err != nil {
			return nil, err
		}
		return map[string]any{"waitedMs": pause.Milliseconds(), "message": "Waited " + words[0] + " ms"}, nil
	}
	if words[0] == "stable" {
		return a.waitStable(ctx, p, words[1:])
	}
	words, limit, refused := waitLimit(p, words)
	if refused != nil {
		return nil, refused
	}
	if words[0] == "absent" {
		return a.waitAbsent(ctx, words[1:], limit)
	}
	if ref, ok := parseRef(words[0]); ok && strings.HasPrefix(words[0], "@") {
		n := s.nodeOf(ref)
		if n == nil {
			return nil, staleRef()
		}
		text := n.ownText()
		if text == "" {
			return nil, &rpcError{Code: codeInvalidArgs, Reason: "ref_unlabeled", Message: words[0] + " shows no text to wait for"}
		}
		return a.waitText(ctx, text, limit)
	}
	if words[0] != "text" {
		sel, rest, ok, bad := splitSelector(words, 0)
		if ok && len(rest) == 0 {
			return a.waitSelector(ctx, sel, limit)
		}
		if bad != nil {
			return nil, bad
		}
	} else {
		words = words[1:]
	}
	text := strings.TrimSpace(strings.Join(words, " "))
	if text == "" {
		return nil, invalid("wait text takes the text to wait for", "invalid_args")
	}
	return a.waitText(ctx, text, limit)
}

// shows reports whether a node shows the text, as a part of its label, value or identifier. What a field holds does not
// count: it is what was typed, not what the app says.
func (n *node) shows(text string) bool {
	want := foldText(text)
	has := func(s string) bool { return strings.Contains(foldText(s), want) }
	return has(n.Label) || has(n.Identifier) || n.Editable == nil && has(n.Value)
}

func (a *Adapter) waitText(ctx context.Context, text string, limit time.Duration) (any, error) {
	waited, found, err := a.until(ctx, limit, func() (bool, error) {
		got, err := a.rows(ctx)
		if err != nil {
			return false, err
		}
		for i := range got.nodes {
			if got.nodes[i].shows(text) {
				return true, nil
			}
		}
		return false, nil
	})
	if err != nil {
		return nil, err
	}
	if !found {
		return nil, waitedOut("wait_target_absent", strconv.Quote(clip(text, 200))+" did not show", waited)
	}
	return map[string]any{"text": text, "waitedMs": waited, "message": "Found text: " + text}, nil
}

func (a *Adapter) waitSelector(ctx context.Context, sel selector, limit time.Duration) (any, error) {
	waited, found, err := a.until(ctx, limit, func() (bool, error) {
		got, err := a.read(ctx)
		return err == nil && len(sel.matches(got.nodes)) > 0, err
	})
	if err != nil {
		return nil, err
	}
	if !found {
		return nil, waitedOut("wait_target_absent", "nothing matched "+clip(sel.raw, 200), waited)
	}
	return map[string]any{"kind": "selector", "selector": sel.raw, "waitedMs": waited, "message": "Found: " + sel.raw}, nil
}

// waitAbsent waits until nothing matches. A screen that was not read whole proves nothing absent.
func (a *Adapter) waitAbsent(ctx context.Context, words []string, limit time.Duration) (any, error) {
	sel, refused := onlySelector(words, "wait absent")
	if refused != nil {
		return nil, refused
	}
	whole := true
	waited, gone, err := a.until(ctx, limit, func() (bool, error) {
		got, err := a.read(ctx)
		whole = got.whole
		return err == nil && whole && len(sel.matches(got.nodes)) == 0, err
	})
	if err != nil {
		return nil, err
	}
	if !gone {
		why := clip(sel.raw, 200) + " is still on the screen"
		if !whole {
			why = "the screen has more than one read keeps, so " + clip(sel.raw, 200) + " cannot be called gone"
		}
		return nil, waitedOut("wait_target_present", why, waited)
	}
	return map[string]any{"selector": sel.raw, "waitedMs": waited, "message": "Gone: " + sel.raw}, nil
}

// waitStable waits until the picture holds still, which the core watches in the pixels themselves.
func (a *Adapter) waitStable(ctx context.Context, p *commandParams, words []string) (any, error) {
	quiet, limit := 500*time.Millisecond, defaultWaitMs*time.Millisecond
	if v, given, ok := flagNumber(p, "timeoutMs"); !ok || given && (v < 0 || v > maxWaitMs) {
		return nil, errTime
	} else if given {
		limit = time.Duration(v) * time.Millisecond
	}
	if len(words) > 2 {
		return nil, invalid("wait stable takes a quiet time and a timeout", "invalid_args")
	}
	for i, at := range []*time.Duration{&quiet, &limit}[:len(words)] {
		v, ok := milliseconds(words[i])
		if !ok {
			return nil, errTime
		}
		*at = v
	}
	started := a.now()
	a.mu.Unlock()
	_, err := a.call(ctx, "wait", map[string]any{"still": true, "ms": quiet.Milliseconds(), "timeout": limit.Seconds()})
	a.mu.Lock()
	waited := a.now().Sub(started)
	if err != nil {
		if waited >= limit {
			return nil, waitedOut("wait_stable_timeout", "the screen did not hold still for "+quiet.String(), waited.Milliseconds())
		}
		return nil, err
	}
	return map[string]any{"waitedMs": waited.Milliseconds(), "message": "The screen held still for " + quiet.String()}, nil
}

func waitedOut(reason, what string, waitedMs int64) *rpcError {
	return &rpcError{Code: codeFailed, Reason: reason, Message: what + " in " + strconv.FormatInt(waitedMs, 10) + " ms",
		Hint: "agent-device snapshot shows the screen as it is", Details: map[string]any{"waitedMs": waitedMs}}
}

func staleRef() *rpcError {
	return &rpcError{Code: codeInvalidArgs, Message: "the ref belongs to no snapshot of this session", Reason: "ref_frame_expired",
		Hint: "take a new snapshot and use its refs"}
}

// nodeOf is the node a ref names in the session's own frame.
func (s *session) nodeOf(ref clientRef) *node {
	if ref.generation != 0 && ref.generation != s.generation {
		return nil
	}
	for i := range s.nodes {
		if s.nodes[i].Ref == "e"+strconv.Itoa(ref.index) {
			return &s.nodes[i]
		}
	}
	return nil
}

// onlySelector reads positionals that are a selector and nothing else.
func onlySelector(words []string, command string) (selector, *rpcError) {
	sel, rest, ok, bad := splitSelector(words, 0)
	switch {
	case bad != nil && !ok:
		return sel, bad
	case !ok:
		return sel, badSelector(command + " takes a selector")
	case len(rest) > 0:
		return sel, badSelector(strconv.Quote(clip(rest[0], 40)) + " does not belong to the selector (quote text that has spaces)")
	}
	return sel, nil
}

// cmdGet reads one node's text or all that is known of it, as it is now.
func cmdGet(ctx context.Context, a *Adapter, s *session, p *commandParams) (any, error) {
	if len(p.Positionals) < 2 || p.Positionals[0] != "text" && p.Positionals[0] != "attrs" {
		return nil, invalid("get takes text or attrs, then a ref or a selector", "invalid_args")
	}
	format, words := p.Positionals[0], p.Positionals[1:]
	if ref, ok := parseRef(words[0]); ok && strings.HasPrefix(words[0], "@") {
		was := s.nodeOf(ref)
		if was == nil {
			return nil, staleRef()
		}
		got, err := a.read(ctx)
		if err != nil {
			return nil, err
		}
		for i := range got.nodes {
			if n := &got.nodes[i]; n.Role == was.Role && n.center == was.center && (n.Ref == was.Ref || n.Label == was.Label) {
				data := got.show(n, format)
				data["ref"] = was.Ref
				return data, nil
			}
		}
		return nil, staleRef()
	}
	sel, refused := onlySelector(words, "get")
	if refused != nil {
		return nil, refused
	}
	got, err := a.read(ctx)
	if err != nil {
		return nil, err
	}
	n, refused := got.one(sel.raw, sel.matches(got.nodes), format == "text")
	if refused != nil {
		return nil, refused
	}
	return got.show(n, format), nil
}

// show is a node in an answer: its ref is pinned to the frame it was read in, which is not the session's.
func (got *screen) show(n *node, format string) map[string]any {
	shown := *n
	shown.Ref += "-s" + strconv.FormatUint(got.gen, 10)
	data := map[string]any{"node": shown}
	if format == "text" {
		data["text"] = n.displayText()
	}
	return data
}

// one is the single node among matches. Several that show one and the same text answer a question about the text.
func (got *screen) one(what string, found []*node, sameText bool) (*node, *rpcError) {
	if len(found) == 0 {
		return nil, notFound(what)
	}
	if n := oneControl(found); n != nil {
		return n, nil
	}
	if sameText {
		text := found[0].displayText()
		for _, n := range found {
			if n.displayText() != text {
				text = ""
			}
		}
		if text != "" {
			return found[0], nil
		}
	}
	return nil, ambiguous(what, found, got.gen)
}

var predicates = flagSet("visible", "hidden", "exists", "absent", "editable", "selected", "checked", "focused", "text")

// predicateFirst puts the predicate in front: clients may also write it after the selector.
func predicateFirst(words []string) []string {
	if len(words) == 0 || predicates[strings.ToLower(words[0])] {
		return words
	}
	for i := 1; i < len(words); i++ {
		if predicates[strings.ToLower(words[i])] {
			return append(append([]string{words[i]}, words[:i]...), words[i+1:]...)
		}
	}
	return words
}

// cmdIs answers a yes-or-no question about one element: a yes is the answer, a no fails the command, as a check should.
func cmdIs(ctx context.Context, a *Adapter, _ *session, p *commandParams) (any, error) {
	words := predicateFirst(p.Positionals)
	if len(words) < 2 || !predicates[strings.ToLower(words[0])] {
		return nil, invalid("is takes visible, hidden, exists, absent, editable, selected, checked, focused or text, then a selector", "invalid_args")
	}
	predicate := strings.ToLower(words[0])
	var want string
	words = words[1:]
	if predicate == "text" {
		_, rest, ok, _ := splitSelector(words, 1)
		if !ok || len(rest) == 0 {
			return nil, invalid("is text takes a selector and the text it must show", "invalid_args")
		}
		want, words = strings.Join(rest, " "), words[:len(words)-len(rest)]
	}
	sel, refused := onlySelector(words, "is")
	if refused != nil {
		return nil, refused
	}
	got, err := a.read(ctx)
	if err != nil {
		return nil, err
	}
	found := sel.matches(got.nodes)
	data := map[string]any{"predicate": predicate, "pass": true, "selector": sel.raw}
	fail := func(why string) error {
		return &rpcError{Code: codeFailed, Reason: "predicate_failed", Message: "is " + predicate + " failed for " + clip(sel.raw, 200) + ": " + why,
			Details: map[string]any{"predicate": predicate, "selector": sel.raw}}
	}
	switch predicate {
	case "exists", "visible":
		if len(found) == 0 {
			return nil, notFound(sel.raw)
		}
		data["matches"] = len(found)
		return data, nil
	case "absent", "hidden":
		if len(found) > 0 {
			return nil, fail(strconv.Itoa(len(found)) + " on the screen")
		}
		if !got.whole {
			return nil, fail("the screen has more than one read keeps, so nothing can be called " + predicate)
		}
		return data, nil
	}
	n, refused := got.one(sel.raw, found, predicate == "text")
	if refused != nil {
		return nil, refused
	}
	if predicate == "text" {
		text := n.displayText()
		if text != want {
			return nil, fail("it shows " + strconv.Quote(clip(text, 200)) + ", not " + strconv.Quote(clip(want, 200)))
		}
		data["text"] = text
		return data, nil
	}
	held := term{key: predicate, yes: true}
	if !held.holds(n) {
		return nil, fail("it is " + n.line(false))
	}
	return data, nil
}
