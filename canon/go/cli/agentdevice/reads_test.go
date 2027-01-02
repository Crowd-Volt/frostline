package agentdevice

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"sync"
	"testing"

	"frostline/domain/observe"
	"frostline/service"
)

// screenCore shows a list of screens, one after the other: each look of the rows moves to the next one, and the last one
// stays. Its replies are built by the core's own functions. A tap on a button named in leads jumps to that screen.
type screenCore struct {
	leads   map[string]int
	refuse  map[string]string // verb: the failure's message
	screens []shownScreen
	calls   []string
	gen     uint64
	at      int
	looked  bool
	mu      sync.Mutex
}

type shownScreen struct {
	alert *observe.SystemAlert
	nodes []observe.Node
	focus observe.NodeID // the field with the focus; 0: none
	cut   bool           // the tree was not read whole
}

func (c *screenCore) Call(_ context.Context, verb string, args json.RawMessage, _ []byte) (Reply, error) {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.calls = append(c.calls, verb+" "+string(args))
	if _, err := service.SchemaDecoder(fakeCatalog, verb)(args); err != nil {
		return refusedReply("usage", "decode: "+err.Error()), nil
	}
	if message, refused := c.refuse[verb]; refused {
		return refusedReply("device-failure", message), nil
	}
	var a map[string]any
	_ = json.Unmarshal(args, &a)
	switch verb {
	case "look":
		if a["raw"] == true {
			type focused struct {
				observe.Node
				Focus bool `json:"focus,omitempty"`
			}
			var nodes []focused
			shown := &c.screens[c.at]
			for i := range shown.nodes {
				nodes = append(nodes, focused{shown.nodes[i], shown.focus != 0 && shown.nodes[i].ID == shown.focus})
			}
			return reply(map[string]any{"ok": true, "nodes": nodes}), nil
		}
		if c.looked && c.at < len(c.screens)-1 && len(c.leads) == 0 {
			c.at++
		}
		c.looked = true
		c.gen++
		shown, opts := c.screens[c.at], observe.LabelOptions{Width: 393, Height: 852}
		rows, err := observe.BuildRefRows(shown.nodes, opts, "all", c.gen)
		if err != nil {
			return Reply{}, err
		}
		labels := observe.SummarizeLabels(shown.nodes, opts)
		out := map[string]any{"ok": true, "rows": observe.ProjectRefRows(rows), "rows_total": len(rows), "labels": labels.Labels,
			"gen": c.gen, "w": 393, "h": 852}
		if shown.alert != nil {
			out["system_alert"] = shown.alert
		}
		if shown.cut {
			out["tree_truncated"] = true
		}
		return reply(out), nil
	case "status":
		return reply(map[string]any{"ok": true, "state": "ready", "app": map[string]any{"display": "Shop", "bundle_id": "com.example.shop"}}), nil
	case "tap":
		for name, to := range c.leads {
			if ref := c.refOf(name); ref != "" && a["x"] == ref {
				c.at = to
				return reply(map[string]any{"ok": true}), nil
			}
		}
	}
	return reply(map[string]any{"ok": true}), nil
}

// refOf is the ref the current frame gives the row of a label.
func (c *screenCore) refOf(label string) string {
	rows, err := observe.BuildRefRows(c.screens[c.at].nodes, observe.LabelOptions{Width: 393, Height: 852}, "all", c.gen)
	if err != nil {
		return ""
	}
	for _, row := range observe.ProjectRefRows(rows) {
		if row.Label != nil && *row.Label == label && row.Role == "button" {
			return row.Ref
		}
	}
	return ""
}

func (c *screenCore) called(verb string) []string {
	calls := []string{}
	c.mu.Lock()
	defer c.mu.Unlock()
	for _, call := range c.calls {
		if strings.HasPrefix(call, verb+" ") && !strings.Contains(call, `"raw"`) {
			calls = append(calls, call)
		}
	}
	return calls
}

func shownNode(id int32, class, label string, x, y, w, h float64) observe.Node {
	visible := true
	return observe.Node{ID: observe.NodeID(id), Parent: -1, Class: class, Label: label, Visible: &visible,
		Center: []float64{x + w/2, y + h/2}, Frame: []float64{x, y, w, h}}
}

func shownButton(id int32, label, identifier string, x, y, w, h float64) observe.Node {
	n := shownNode(id, "UIButton", label, x, y, w, h)
	n.Button, n.Identifier = true, identifier
	return n
}

// shopScreen has two buttons of one name, a button under its own text, a field, a disabled button and a switch.
func shopScreen() []observe.Node {
	field := shownNode(6, "UITextField", "Coupon", 20, 400, 350, 40)
	field.Field, field.Value = true, "SAVE10"
	off := shownButton(7, "Pay", "pay", 20, 500, 350, 44)
	off.Disabled = true
	on := true
	gift := shownNode(8, "UISwitch", "Gift wrap", 300, 560, 51, 31)
	gift.Checked = &on
	express := shownButton(10, "Express", "express", 16, 620, 370, 28) // SwiftUI's toggle: a button, with the switch at its point
	express.Center = []float64{356, 634}
	knob := shownNode(11, "UISwitch", "", 325, 620, 62, 28)
	knob.Button, knob.Value, express.Value = true, "1", "1"
	code := shownNode(12, "UITextField", "Card code", 20, 680, 350, 40)
	code.Field, code.Secure, code.Identifier = true, true, "card-code"
	return []observe.Node{express, knob, code, shownNode(1, "UILabel", "Your cart", 20, 80, 200, 30), shownButton(2, "Remove", "remove-1", 280, 150, 90, 40),
		shownButton(3, "Remove", "remove-2", 280, 220, 90, 40), shownButton(4, "Check out", "checkout", 20, 300, 350, 50),
		shownNode(5, "UILabel", "Total $24.00", 20, 360, 200, 20), field, off, gift}
}

func screenRig(screens ...shownScreen) (*screenCore, func(t *testing.T, flags map[string]any, command string, words ...string) (map[string]any, *rpcError)) {
	core := &screenCore{screens: screens}
	a := NewAdapter(core, "d1", nil, nil)
	return core, func(t *testing.T, flags map[string]any, command string, words ...string) (map[string]any, *rpcError) {
		t.Helper()
		raw := map[string]json.RawMessage{}
		for name, v := range flags {
			raw[name], _ = json.Marshal(v)
		}
		out, err := a.command(t.Context(), &commandParams{Session: "s", Command: command, Positionals: words, Flags: raw}, "")
		var refused *rpcError
		if err != nil && !errors.As(err, &refused) {
			t.Fatalf("%s %v: %v", command, words, err)
		}
		b, _ := json.Marshal(out)
		var data map[string]any
		_ = json.Unmarshal(b, &data)
		return data, refused
	}
}

func TestSelectorGrammar(t *testing.T) {
	for raw, want := range map[string]string{
		`id=submit`:                              `[[id="submit"]]`,
		`role=button label="Log in"`:             `[[role="button" label="Log in"]]`,
		`label='Its' visible`:                    `[[label="Its" visible]]`,
		`label="a || b" || ID=x enabled=false`:   `[[label="a || b"] [id="x" enabled=false]]`,
		`text="say \"hi\" \u00e9\ud83d\ude00\q"`: `[[text="say "hi" é😀\q"]]`,
		`label="a=b"`:                            `[[label="a=b"]]`,
		`selected=TRUE`:                          `[[selected]]`,
	} {
		s, refused := parseSelector(raw)
		if refused != nil {
			t.Fatalf("%s: %v", raw, refused)
		}
		var alts []string
		for _, terms := range s.alts {
			var said []string
			for _, x := range terms {
				switch {
				case !selectorKeys[x.key]:
					said = append(said, x.key+`="`+x.text+`"`)
				case x.yes:
					said = append(said, x.key)
				default:
					said = append(said, x.key+"=false")
				}
			}
			alts = append(alts, "["+strings.Join(said, " ")+"]")
		}
		got := "[" + strings.Join(alts, " ") + "]"
		if got != want {
			t.Errorf("%s: %s, want %s", raw, got, want)
		}
	}
	for _, raw := range []string{"", `label="open`, "|| id=x", "id=x ||", "button=Save", "label", "id=", "visible=maybe", "id=x foo"} {
		if _, refused := parseSelector(raw); refused == nil || refused.Code != codeInvalidArgs {
			t.Errorf("%q was read: %v", raw, refused)
		}
	}
	if _, refused := parseSelector("windowtitle=Main"); refused == nil || refused.Code != codeUnsupported {
		t.Errorf("windowtitle: %v, want it refused: no row has one", refused)
	}
}

func TestPressAndFillTakeASelector(t *testing.T) {
	core, run := screenRig(shownScreen{nodes: shopScreen()})
	for _, c := range []struct {
		name  string
		ref   string
		words []string
	}{
		{"one positional", "@e4~s1", []string{`role=button id="checkout"`}},
		{"a word each", "@e4~s2", []string{"role=button", `label="Check out"`}},
		{"the second alternative", "@e3~s3", []string{"id=gone || id=remove-2"}},
		{"plain text", "@e4~s4", []string{"check  OUT"}},
	} {
		if _, refused := run(t, nil, "press", c.words...); refused != nil {
			t.Fatalf("%s: %v", c.name, refused)
		}
		taps := core.called("tap")
		if got := taps[len(taps)-1]; got != `tap {"x":"`+c.ref+`"}` {
			t.Errorf("%s: %s, want a tap on %s", c.name, got, c.ref)
		}
	}
	if _, refused := run(t, nil, "fill", "label=Coupon", "text=5"); refused != nil {
		t.Fatalf("fill: %v", refused)
	}
	if typed := core.called("type"); len(typed) != 1 || typed[0] != `type {"clear":true,"text":"text=5"}` {
		t.Errorf("fill typed %v", typed)
	}
	taps := len(core.called("tap"))
	_, refused := run(t, nil, "press", "label=Remove")
	if refused == nil || refused.Code != codeAmbiguous || len(list(refused.Details["candidates"])) != 0 ||
		!strings.Contains(refused.Hint, `@e2-s6 [button] "Remove"`) || !strings.Contains(refused.Hint, "@e3-s6") {
		t.Errorf("two buttons of one name: %+v", refused)
	}
	if _, refused = run(t, nil, "press", "label=Nowhere"); refused == nil || refused.Reason != "selector_not_found" {
		t.Errorf("nothing there: %+v", refused)
	}
	if _, refused = run(t, nil, "press", `button="Remove"`); refused == nil || refused.Code != codeInvalidArgs {
		t.Errorf("an unknown key: %+v", refused)
	}
	if got := len(core.called("tap")); got != taps {
		t.Errorf("a refused press tapped %d times", got-taps)
	}
}

// A selector read must not move what the client's bare refs name.
func TestReadsLeaveTheClientsRefsAlone(t *testing.T) {
	changed := append([]observe.Node{shownButton(9, "Back", "back", 10, 20, 40, 40)}, shopScreen()...)
	core, run := screenRig(shownScreen{nodes: shopScreen()}, shownScreen{nodes: changed})
	if _, refused := run(t, nil, "snapshot"); refused != nil {
		t.Fatal(refused)
	}
	if _, refused := run(t, nil, "is", "exists", "id=back"); refused != nil {
		t.Fatal(refused)
	}
	if _, refused := run(t, nil, "press", "@e4"); refused != nil {
		t.Fatal(refused)
	}
	if taps := core.called("tap"); taps[0] != `tap {"x":"@e4~s1"}` {
		t.Errorf("@e4 of the first snapshot was sent as %s", taps[0])
	}
}

func TestNodesCarryTheirFrameAndIdentifier(t *testing.T) {
	_, run := screenRig(shownScreen{nodes: shopScreen()})
	data, _ := run(t, nil, "snapshot")
	node, _ := list(data["nodes"])[3].(map[string]any)
	if node["identifier"] != "checkout" || fmt.Sprint(node["rect"]) != "map[height:50 width:350 x:20 y:300]" {
		t.Errorf("the checkout button: %v", node)
	}
}

func TestIsAndGet(t *testing.T) {
	_, run := screenRig(shownScreen{nodes: shopScreen(), focus: 6})
	for _, c := range []struct {
		reason string // "" when it holds
		words  []string
	}{
		{"", []string{"visible", "id=checkout"}},
		{"", []string{"id=checkout", "visible"}},
		{"selector_not_found", []string{"visible", "id=gone"}},
		{"", []string{"exists", "label=Remove"}},
		{"", []string{"absent", "id=gone"}},
		{"predicate_failed", []string{"absent", "label=Remove"}},
		{"", []string{"hidden", "id=gone"}},
		{"", []string{"editable", "label=Coupon"}},
		{"predicate_failed", []string{"editable", "id=checkout"}},
		{"", []string{"checked", "role=switch label=\"Gift wrap\""}},
		{"predicate_failed", []string{"selected", "id=checkout"}},
		{"", []string{"exists", "id=pay enabled=false"}},
		{"selector_not_found", []string{"exists", "id=pay enabled"}},
		{"", []string{"text", "label=Coupon", "SAVE10"}},
		{"predicate_failed", []string{"text", "label=Coupon", "SAVE20"}},
		{"", []string{"focused", "label=Coupon"}},
		{"predicate_failed", []string{"focused", "id=checkout"}},
		{"", []string{"checked", "id=express"}},
		{"", []string{"exists", "role=button id=pay hittable=false"}},
		{"", []string{"exists", "id=card-code editable"}},
		{"selector_key_unsupported", []string{"exists", "windowtitle=Main"}},
		{"invalid_args", []string{"text", "label=Coupon"}},
		{"invalid_args", []string{"sideways", "label=Coupon"}},
	} {
		data, refused := run(t, nil, "is", c.words...)
		if c.reason == "" && (refused != nil || data["pass"] != true) || c.reason != "" && (refused == nil || refused.Reason != c.reason) {
			t.Errorf("is %v: %v %+v, want %q", c.words, data, refused, c.reason)
		}
	}
	if data, refused := run(t, nil, "get", "text", "label=Coupon"); refused != nil || data["text"] != "SAVE10" {
		t.Errorf("get text: %v %v", data, refused)
	}
	if data, refused := run(t, nil, "get", "text", "label=Remove"); refused != nil || data["text"] != "Remove" {
		t.Errorf("two of one text still answer a question about it: %v %v", data, refused)
	}
	if _, refused := run(t, nil, "get", "attrs", "label=Remove"); refused == nil || refused.Code != codeAmbiguous {
		t.Errorf("get attrs of two: %v", refused)
	}
	if data, refused := run(t, nil, "get", "attrs", "id=checkout"); refused != nil || at(data, "node", "identifier") != "checkout" {
		t.Errorf("get attrs: %v %v", data, refused)
	}
	if _, refused := run(t, nil, "get", "text", "@e6"); refused == nil || refused.Reason != "ref_frame_expired" {
		t.Errorf("a ref before any snapshot: %v", refused)
	}
	if _, refused := run(t, nil, "snapshot"); refused != nil {
		t.Fatal(refused)
	}
	if data, refused := run(t, nil, "get", "text", "@e6"); refused != nil || data["text"] != "SAVE10" || data["ref"] != "e6" {
		t.Errorf("get text @e6: %v %v", data, refused)
	}
}

func TestNothingIsGoneFromAScreenThatWasNotReadWhole(t *testing.T) {
	_, run := screenRig(shownScreen{nodes: shopScreen(), cut: true})
	if _, refused := run(t, nil, "is", "absent", "id=gone"); refused == nil || refused.Reason != "predicate_failed" {
		t.Errorf("is absent: %+v", refused)
	}
	if _, refused := run(t, nil, "wait", "absent", "id=gone", "0"); refused == nil || refused.Reason != "wait_target_present" {
		t.Errorf("wait absent: %+v", refused)
	}
}

func TestWait(t *testing.T) {
	loading := shownScreen{nodes: []observe.Node{shownNode(1, "UILabel", "Loading your cart", 20, 80, 200, 30)}}
	shop := shownScreen{nodes: shopScreen()}
	for _, c := range []struct {
		name   string
		reason string
		words  []string
		looks  int
	}{
		{"text", "", []string{"text", "total"}, 3},
		{"bare words", "", []string{"Check", "out", "5000"}, 3},
		{"selector", "", []string{"id=checkout", "5000"}, 3},
		{"gone", "", []string{"absent", `label="Loading your cart"`, "5000"}, 3},
		{"no time", "wait_target_absent", []string{"id=checkout", "0"}, 1},
		{"what was typed is no answer", "wait_target_absent", []string{"text", "SAVE10", "600"}, 0},
		{"a pause", "", []string{"20"}, 0},
		{"too long", "invalid_args", []string{"text", "x", "900000"}, 0},
		{"no selector", "invalid_selector", []string{"absent", "Loading"}, 0},
		{"nothing", "invalid_args", nil, 0},
	} {
		core, run := screenRig(loading, loading, shop)
		_, refused := run(t, nil, "wait", c.words...)
		if (refused == nil) != (c.reason == "") || refused != nil && refused.Reason != c.reason {
			t.Errorf("%s: %+v, want %q", c.name, refused, c.reason)
		}
		if got := len(core.called("look")); c.looks != 0 && got != c.looks {
			t.Errorf("%s: %d looks, want %d", c.name, got, c.looks)
		}
	}
	core, run := screenRig(shop)
	if _, refused := run(t, map[string]any{"timeoutMs": 4000}, "wait", "stable", "300"); refused != nil {
		t.Errorf("stable: %v", refused)
	}
	if calls := core.called("wait"); len(calls) != 1 || calls[0] != `wait {"ms":300,"still":true,"timeout":4}` {
		t.Errorf("stable asked %v", calls)
	}
}

// A wait must not hold up the commands of other sessions, and a session closed meanwhile stays closed.
func TestAWaitLetsOtherCommandsRun(t *testing.T) {
	a := NewAdapter(&screenCore{screens: []shownScreen{{nodes: shopScreen()}}}, "d1", nil, nil)
	if _, err := a.command(t.Context(), &commandParams{Session: "s", Command: "snapshot"}, ""); err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithCancel(t.Context())
	ended := make(chan error, 1)
	go func() {
		_, err := a.command(ctx, &commandParams{Session: "s", Command: "wait", Positionals: []string{"id=never", "60000"}}, "")
		ended <- err
	}()
	if _, err := a.command(t.Context(), &commandParams{Session: "s", Command: "close"}, ""); err != nil {
		t.Fatal(err)
	}
	cancel()
	if err := <-ended; !errors.Is(err, context.Canceled) {
		t.Errorf("the wait ended with %v", err)
	}
	a.mu.Lock()
	defer a.mu.Unlock()
	if a.sessions["s"] != nil {
		t.Error("the wait brought the closed session back")
	}
}

func TestFind(t *testing.T) {
	core, run := screenRig(shownScreen{nodes: shopScreen()})
	if _, refused := run(t, nil, "find", "Check out"); refused != nil || len(core.called("tap")) != 1 {
		t.Fatalf("a find taps what it found: %v %v", refused, core.called("tap"))
	}
	if data, refused := run(t, nil, "find", "label", "check", "exists"); refused != nil || data["found"] != true {
		t.Errorf("part of a label: %v %v", data, refused)
	}
	data, refused := run(t, nil, "find", "Remove", "list")
	matches := list(data["matches"])
	if refused != nil || len(matches) != 2 || at(matches[1], "ref") != "e3" || data["refsGeneration"] == nil {
		t.Fatalf("list: %v %v", data, refused)
	}
	if _, refused = run(t, nil, "press", "@e3"); refused != nil { // a ref of the list drives the next command
		t.Errorf("press a listed ref: %v", refused)
	}
	if _, refused = run(t, nil, "find", "Remove", "click"); refused == nil || refused.Code != codeAmbiguous {
		t.Errorf("two matches: %+v", refused)
	}
	if _, refused = run(t, map[string]any{"findLast": true}, "find", "Remove", "click"); refused != nil {
		t.Errorf("--last: %v", refused)
	}
	if taps := core.called("tap"); !strings.Contains(taps[len(taps)-1], "@e3~") {
		t.Errorf("--last tapped %s", taps[len(taps)-1])
	}
	if _, refused = run(t, nil, "find", "label", "Coupon", "fill", "NEW", "YEAR"); refused != nil {
		t.Errorf("fill: %v", refused)
	}
	if typed := core.called("type"); len(typed) != 1 || typed[0] != `type {"clear":true,"text":"NEW YEAR"}` {
		t.Errorf("fill typed %v", typed)
	}
	if data, refused = run(t, nil, "find", "gift", "get", "attrs"); refused != nil || at(data, "node", "checked") != true {
		t.Errorf("get attrs: %v %v", data, refused)
	}
	for _, words := range [][]string{{}, {"x", "longpress"}, {"x", "click", "twice"}, {"x", "get", "size"}, {"x", "fill"}} {
		if _, bad := run(t, nil, "find", words...); bad == nil || bad.Code != codeInvalidArgs {
			t.Errorf("find %v: %+v", words, bad)
		}
	}
	if _, refused = run(t, nil, "find", "Nowhere", "wait", "0"); refused == nil || refused.Reason != "wait_target_absent" {
		t.Errorf("wait: %+v", refused)
	}
}

// appAlertScreen is the shop under an alert as UIKit draws one: a button and the label in it carry the same text.
func appAlertScreen(title string, buttons ...string) []observe.Node {
	nodes := append(shopScreen(), shownNode(20, "_UIAlertControllerView", "", 60, 350, 270, 150))
	add := func(n observe.Node, parent int32) {
		n.Parent = observe.NodeID(parent)
		nodes = append(nodes, n)
	}
	add(shownNode(21, "UILabel", title, 80, 370, 230, 20), 20)
	add(shownNode(22, "UILabel", "This cannot be undone.", 80, 395, 230, 20), 20)
	for i, label := range buttons {
		id, x := int32(30+2*i), 60+float64(135*i) //nolint:gosec // two buttons
		add(shownButton(id, label, "", x, 450, 135, 44), 20)
		nodes[len(nodes)-1].Class = "_UIAlertControllerActionView"
		add(shownNode(id+1, "UILabel", label, x, 450, 135, 44), id)
	}
	return nodes
}

func TestAlertOfTheApp(t *testing.T) {
	core, run := screenRig(shownScreen{nodes: appAlertScreen("Delete the cart?", "Cancel", "Delete")}, shownScreen{nodes: shopScreen()})
	core.leads = map[string]int{"Cancel": 1, "Delete": 1}
	data, refused := run(t, nil, "alert")
	if refused != nil || data["status"] != "visible" || at(data, "alert", "title") != "Delete the cart?" ||
		at(data, "alert", "message") != "This cannot be undone." || fmt.Sprint(at(data, "alert", "buttons")) != "[Cancel Delete]" {
		t.Fatalf("get: %v %+v", data, refused)
	}
	if _, refused = run(t, map[string]any{"label": "Keep"}, "alert", "accept"); refused == nil || refused.Reason != "alert_button_not_found" {
		t.Errorf("a button it has not: %+v", refused)
	}
	if len(core.called("tap")) != 0 {
		t.Fatalf("reading tapped: %v", core.called("tap"))
	}
	data, refused = run(t, nil, "alert", "accept") // of two buttons one says no, so the other one accepts
	if refused != nil || data["handled"] != true || data["button"] != "Delete" {
		t.Fatalf("accept: %v %+v", data, refused)
	}
	if data, refused = run(t, nil, "alert", "get"); refused != nil || data["status"] != "none" {
		t.Errorf("after it: %v %+v", data, refused)
	}
	if _, refused = run(t, nil, "alert", "dismiss", "0"); refused == nil || refused.Reason != "alert-not-found" {
		t.Errorf("dismiss with none up: %+v", refused)
	}
	if _, refused = run(t, nil, "alert", "wait", "0"); refused == nil || refused.Reason != "alert-wait-timeout" {
		t.Errorf("wait with none up: %+v", refused)
	}
}

func TestAlertOfTheSystem(t *testing.T) {
	nodes := append(shopScreen(), shownNode(40, "FrostlineSystemAlert", "Allow “Shop” to use your location?", 60, 300, 270, 60),
		shownButton(41, "Allow Once", "", 60, 400, 270, 44), shownButton(42, "Allow While Using App", "", 60, 444, 270, 44),
		shownButton(43, "Don’t Allow", "", 60, 488, 270, 44))
	up := shownScreen{nodes: nodes, alert: &observe.SystemAlert{Title: "Allow “Shop” to use your location?",
		Buttons: []string{"Allow Once", "Allow While Using App", "Don’t Allow"}}}
	for action, want := range map[string]string{"accept": "Allow While Using App", "dismiss": "Don’t Allow"} {
		core, run := screenRig(up, shownScreen{nodes: shopScreen()})
		core.leads = map[string]int{"Allow Once": 1, "Allow While Using App": 1, "Don’t Allow": 1}
		if data, refused := run(t, nil, "alert", action); refused != nil || data["button"] != want {
			t.Errorf("%s: %v %+v, want %s", action, data, refused, want)
		}
	}
	core, run := screenRig(up) // a press that changes nothing is no answer
	core.leads = map[string]int{"none": 0}
	if _, refused := run(t, nil, "alert", "accept"); refused == nil || refused.Reason != "alert-window-expired" {
		t.Errorf("an alert that stays: %+v", refused)
	}
}

func TestAlertWhoseButtonsDoNotSay(t *testing.T) {
	core, run := screenRig(shownScreen{nodes: appAlertScreen("Send as?", "Work", "Home")})
	_, refused := run(t, nil, "alert", "accept")
	if refused == nil || refused.Reason != "alert_button_undecided" || !strings.Contains(refused.Hint, "Work, Home") || len(core.called("tap")) != 0 {
		t.Errorf("neither says yes: %+v, taps %v", refused, core.called("tap"))
	}
}

// What the client's own schema requires of an answer: an MCP client refuses an answer that leaves one out.
func TestAnswersHoldWhatTheClientRequires(t *testing.T) {
	_, run := screenRig(shownScreen{nodes: shopScreen()})
	if _, refused := run(t, nil, "snapshot"); refused != nil {
		t.Fatal(refused)
	}
	for _, c := range []struct {
		want  map[string]any
		words []string
	}{
		{map[string]any{"targetKind": "selector", "selector": "id=checkout"}, []string{"press", "id=checkout"}},
		{map[string]any{"targetKind": "point"}, []string{"press", "10", "20"}},
		{map[string]any{"targetKind": "selector", "text": "5"}, []string{"fill", "label=Coupon", "5"}},
		{map[string]any{"targetKind": "selector", "text": "<secret: 8 characters>"}, []string{"fill", "id=card-code", "4242 424"}},
		{map[string]any{"direction": "down"}, []string{"scroll", "down"}},
		{map[string]any{"action": "back", "mode": "in-app"}, []string{"back"}},
	} {
		data, refused := run(t, nil, c.words[0], c.words[1:]...)
		if refused != nil {
			t.Fatalf("%v: %v", c.words, refused)
		}
		for name, want := range c.want {
			if data[name] != want {
				t.Errorf("%v: %s is %v, want %v", c.words, name, data[name], want)
			}
		}
	}
	if data, refused := run(t, nil, "wait", "absent", "id=gone"); refused != nil || data["waitedMs"] == nil || data["kind"] != nil {
		t.Errorf("wait: %v %v, want no kind: the schema knows only selector", data, refused)
	}
}
