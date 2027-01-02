package agentdevice

import (
	"encoding/json"
	"slices"
	"strings"
	"testing"
	"time"

	"frostline/domain/observe"
)

// sent are the calls of a core without the looks around them.
func (c *screenCore) sent() []string {
	c.mu.Lock()
	defer c.mu.Unlock()
	return slices.DeleteFunc(slices.Clone(c.calls), func(call string) bool {
		return strings.HasPrefix(call, "look ") || strings.HasPrefix(call, "status ")
	})
}

// Every command becomes one verb of the core, in the core's own words; the core here decodes each call as the real one does.
func TestDeviceCommandsAreTheCoresVerbs(t *testing.T) {
	for _, c := range []struct {
		want  string // "" when nothing may be sent
		words []string
	}{
		{`tap {"hold_ms":800,"x":"@e4~s1"}`, []string{"longpress", "id=checkout"}},
		{`tap {"hold_ms":1200,"x":"@e4~s1"}`, []string{"longpress", "id=checkout", "1200"}},
		{`tap {"hold_ms":900,"x":40,"y":50}`, []string{"longpress", "40", "50", "900"}},
		{`tap {"hold_ms":800,"x":40,"y":50}`, []string{"longpress", "40", "50"}},
		{"", []string{"longpress", "id=checkout", "90000"}},
		{`swipe {"ms":300,"x1":200,"x2":200,"y1":600,"y2":100}`, []string{"swipe", "200", "600", "200", "100"}},
		{"", []string{"swipe", "200", "600", "200"}},
		{"", []string{"swipe", "200", "600", "200", "-5"}},
		{`tap {"x":10,"y":20}`, []string{"focus", "10", "20"}},
		{`device home {}`, []string{"home"}},
		{`device shake {}`, []string{"shake"}},
		{`device rotate {"orientation":"upside-down"}`, []string{"orientation", "portrait-upside-down"}},
		{"", []string{"orientation", "auto"}},
		{`device clipboard {}`, []string{"clipboard", "read"}},
		{`device clipboard {"set":"a b"}`, []string{"clipboard", "write", "a", "b"}},
		{"", []string{"clipboard", "write", "-"}},
		{`key {"name":"return"}`, []string{"keyboard", "enter"}},
		{`key {"name":"backspace"}`, []string{"keyboard", "press", "delete"}},
		{"", []string{"keyboard", "press", "forward-delete"}},
		{"", []string{"keyboard", "status"}},
		{"", []string{"keyboard", "dismiss"}}, // none is up
		{`device appearance {"style":"dark"}`, []string{"settings", "appearance", "dark"}},
		{`device accessibility {"text_size":"accessibility-large"}`, []string{"settings", "text-size", "accessibility-large"}},
		{`device location {"change":"set","points":"-33.8688,151.2093"}`, []string{"settings", "location", "set", "-33.8688", "151.2093"}},
		{"", []string{"settings", "location", "set", "95", "0"}},
		{`device face-id {"change":"no-match"}`, []string{"settings", "faceid", "nonmatch"}},
		{`device privacy {"bundle":"com.example.shop","change":"revoke","service":"camera"}`, []string{"settings", "permission", "deny", "camera"}},
		{`device privacy {"bundle":"com.example.shop","change":"grant","service":"location"}`, []string{"settings", "location", "on"}},
		{"", []string{"settings", "permission", "grant", "nfc"}},
		{"", []string{"settings", "permission", "grant", "photos", "limited"}},
		{"", []string{"settings", "wifi", "off"}},
		{`device open-url {"url":"shop://cart/42?x=1"}`, []string{"open", "shop://cart/42?x=1"}},
		{"", []string{"open", "file:///etc/passwd"}},
	} {
		core, run := screenRig(shownScreen{nodes: shopScreen()})
		_, refused := run(t, nil, c.words[0], c.words[1:]...)
		want := []string{}
		if c.want != "" {
			want = []string{c.want}
		}
		if sent := core.sent(); !slices.Equal(sent, want) {
			t.Errorf("%v sent %q, want %q (%v)", c.words, sent, want, refused)
		}
		if c.want != "" && refused != nil {
			t.Errorf("%v: %+v", c.words, refused)
		}
		if c.want == "" && refused == nil && c.words[0] != "keyboard" {
			t.Errorf("%v was not refused", c.words)
		}
	}
}

// A newer client sends a swipe as input, not as positionals.
func TestSwipeAsInput(t *testing.T) {
	core := &screenCore{screens: []shownScreen{{nodes: shopScreen()}}}
	a := NewAdapter(core, "d1", nil, nil)
	swipe := func(input string) (any, error) {
		return a.command(t.Context(), &commandParams{Session: "s", Command: "swipe", Input: json.RawMessage(input)}, "")
	}
	out, err := swipe(`{"from":{"x":300,"y":400},"to":{"x":50,"y":400},"count":3,"pattern":"ping-pong","pauseMs":1}`)
	if err != nil {
		t.Fatal(err)
	}
	there, back := `swipe {"ms":300,"x1":300,"x2":50,"y1":400,"y2":400}`, `swipe {"ms":300,"x1":50,"x2":300,"y1":400,"y2":400}`
	if sent := core.sent(); !slices.Equal(sent, []string{there, back, there}) {
		t.Errorf("sent %q", sent)
	}
	for _, field := range []string{"kind", "durationMs", "pointerCount", "from", "to", "count", "pauseMs", "pattern"} { // the client's schema requires each
		if at(out, field) == nil {
			t.Errorf("the answer has no %s: %v", field, out)
		}
	}
	for _, input := range []string{`{"from":{"x":1,"y":2}}`, `{"from":{"x":1,"y":2},"to":{"x":1,"y":9},"count":51}`, `{"from":{"x":1,"y":2},"to":{"x":1,"y":9},"pattern":"zigzag"}`, `7`} {
		if _, err := swipe(input); err == nil {
			t.Errorf("%s was swiped", input)
		}
	}
}

func TestKeyboardIsSeenAndHidden(t *testing.T) {
	key := shownNode(50, "UIKBKeyView", "q", 5, 600, 35, 45)
	key.Keyboard = true
	up := shownScreen{nodes: append(shopScreen(), key)}
	_, run := screenRig(up, up, shownScreen{nodes: shopScreen()})
	if data, refused := run(t, nil, "keyboard"); refused != nil || data["visible"] != true || data["action"] != "status" {
		t.Errorf("status: %v %+v", data, refused)
	}
	if data, refused := run(t, nil, "keyboard", "dismiss"); refused != nil || data["dismissed"] != true || data["wasVisible"] != true {
		t.Errorf("dismiss: %v %+v", data, refused)
	}
	_, run = screenRig(up)
	if _, refused := run(t, nil, "keyboard", "dismiss"); refused == nil || refused.Reason != "keyboard_dismiss_failed" {
		t.Errorf("a keyboard that stays: %+v", refused)
	}
}

// open brings an app back that home sent away, and only then.
func TestOpenBringsTheAppBackAfterHome(t *testing.T) {
	r := newRig(t, nil)
	r.command(t, "open", []string{"Hello"}, nil)
	r.command(t, "open", []string{"Hello"}, nil)
	if calls := r.core.Calls(); slices.Contains(calls, "device foreground {}") {
		t.Fatalf("an app that is in front was brought there: %v", calls)
	}
	r.command(t, "home", nil, nil)
	if a := r.command(t, "open", []string{"Hello", "hello://x"}, nil); a.Error != nil {
		t.Fatalf("open after home: %+v", a.Error)
	}
	calls := r.core.Calls()
	if n := len(calls); calls[n-2] != "device foreground {}" || calls[n-1] != `device open-url {"url":"hello://x"}` {
		t.Errorf("open after home with a link called %v", calls[len(calls)-3:])
	}
	r.command(t, "open", []string{"Hello"}, nil)
	if got := r.core.Calls(); got[len(got)-1] == "device foreground {}" {
		t.Error("the second open brought it back again")
	}
}

func TestSwipesRestBetween(t *testing.T) {
	core, run := screenRig(shownScreen{nodes: []observe.Node{}})
	started := time.Now()
	if _, refused := run(t, map[string]any{"count": 2, "pauseMs": 60}, "swipe", "1", "2", "3", "4"); refused != nil || len(core.sent()) != 2 {
		t.Fatalf("two swipes: %v %v", refused, core.sent())
	}
	if took := time.Since(started); took < 60*time.Millisecond {
		t.Errorf("the pause lasted %v", took)
	}
}

// A web link puts Safari in the app's place; open brings the app back by stopping that Safari, and never another one.
func TestOpenComesBackFromTheSafariItsLinkStarted(t *testing.T) {
	r := newRig(t, nil)
	r.command(t, "open", []string{"Hello"}, nil)
	a := r.command(t, "open", []string{"https://example.com/"}, nil)
	if a.Error != nil || at(a.Result.Data, "appBundleId") != safariBundle {
		t.Fatalf("a web link: %+v %+v", a.Result, a.Error)
	}
	if a = r.command(t, "open", []string{"Hello"}, nil); a.Error != nil || at(a.Result.Data, "appBundleId") == safariBundle {
		t.Fatalf("back to the app: %+v %+v", a.Result, a.Error)
	}
	downs := func() (n int) {
		for _, call := range r.core.Calls() {
			if strings.HasPrefix(call, "down ") {
				n++
			}
		}
		return n
	}
	if downs() != 1 {
		t.Fatalf("calls: %v", r.core.Calls())
	}
	r.core.mu.Lock()
	r.core.app = "com.example.hello"
	r.core.mu.Unlock()
	r.command(t, "open", []string{"https://example.com/"}, nil)
	r.core.mu.Lock()
	r.core.starts++ // somebody else ended that Safari and started their own
	r.core.mu.Unlock()
	if a = r.command(t, "open", []string{"Hello"}, nil); a.Error == nil || downs() != 1 {
		t.Errorf("another's Safari was stopped: %+v %v", a.Error, r.core.Calls())
	}
}

// A Safari that was up before the link is a person's or another client's: a session that opens a link in it may not stop it later.
func TestASafariThatWasUpBeforeTheLinkStaysUp(t *testing.T) {
	for name, before := range map[string]string{"another's Safari": safariBundle, "nothing up": ""} {
		t.Run(name, func(t *testing.T) {
			r := newRig(t, nil)
			r.core.mu.Lock()
			r.core.app = before
			r.core.starts = 7
			r.core.keepSafari = before != ""
			r.core.mu.Unlock()
			if a := r.command(t, "open", []string{"https://example.com/"}, nil); a.Error != nil || at(a.Result.Data, "appBundleId") != safariBundle {
				t.Fatalf("the link: %+v %+v", a.Result, a.Error)
			}
			if a := r.command(t, "open", []string{"Hello"}, nil); a.Error == nil {
				t.Errorf("the app took the place of a Safari that is not this session's")
			}
			for _, call := range r.core.Calls() {
				if strings.HasPrefix(call, "down") {
					t.Errorf("the adapter stopped it: %v", r.core.Calls())
				}
			}
		})
	}
}
