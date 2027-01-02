package agentdevice

import (
	"bufio"
	"bytes"
	"context"
	"encoding/base64"
	"encoding/json"
	"fmt"
	"strconv"
	"strings"
	"sync"
	"unicode/utf8"

	"frostline/domain/gesture"
	"frostline/domain/lifecycle"
	"frostline/domain/observe"
	"frostline/domain/status"
	"frostline/schema"
	"frostline/service"
)

// fakePNG is a tiny PNG the fake core's screenshot returns.
var fakePNG, _ = base64.StdEncoding.DecodeString("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGNgYPgPAAEDAQAIicLsAAAAAElFTkSuQmCC")

// fakeCore answers the verbs the adapter calls. Its replies are built from the core's own types, so they cannot drift from
// what the core prints: look rows come from a guest tree through observe.BuildRefRows and observe.ProjectRefRows (the core's
// secure field marking included), status from status.Result and status.NoSession, app list from lifecycle.App. The stale
// tap reply is the one the lab's core printed (12-10; the Python core builds it), with rows built the same way. Its screen
// has three states: a home screen with a Continue button, an Email field and a secure Password field; a welcome screen the
// Continue tap leads to; and a sign-in screen the welcome screen's Back leads to, whose e3 is a secure field where the home
// screen's e3 is plain.
type fakeCore struct {
	fatal  error
	app    string // the bundle id up on the device; empty: not up
	refuse string // a verb the core fails
	once   string // a verb the core fails once (failOnce)
	calls  []string
	stdins []string // each call's stdin, in call order ("" when it had none)
	gen    uint64
	mu     sync.Mutex
	shown  int
	reruns int // relaunch calls
	starts int // the number in the running session's name
	// keepSafari: a Safari is up, and a web link opens in it
	keepSafari bool
	standby    bool // app is an unclaimed warm-pool standby: status marks it, and the next up claims it
}

// fakeCatalog is the core's verb catalog, which the fake core decodes every call with.
var fakeCatalog = func() *schema.Catalog {
	cat, err := schema.Commands()
	if err != nil {
		panic(err)
	}
	return &cat
}()

// labGeneration is a ref frame generation a real core printed on a lab device (4.38.33.1, 12-10).
const labGeneration = 120970255197993

// fakeScreen is the guest tree of each screen, as the observer reports it.
func fakeScreen(shown int) []observe.Node {
	at := func(x, y float64) []float64 { return []float64{x, y} }
	switch shown {
	case 1:
		return []observe.Node{{ID: 1, Class: "UILabel", Label: "Welcome", Center: at(196, 200)},
			{ID: 2, Class: "UIButton", Button: true, Label: "Back", Center: at(196, 700)}}
	case 2:
		return []observe.Node{{ID: 1, Class: "UILabel", Label: "Sign in", Center: at(196, 200)},
			{ID: 2, Class: "UIButton", Button: true, Label: "Next", Center: at(196, 400)},
			{ID: 3, Class: "UITextField", Secure: true, Label: "PIN", Center: at(196, 500)}}
	}
	return []observe.Node{{ID: 1, Class: "UILabel", Label: "Hello", Center: at(196, 200)},
		{ID: 2, Class: "UIButton", Button: true, Label: "Continue", Center: at(196, 400)},
		{ID: 3, Class: "UITextField", Field: true, Label: "Email", Placeholder: "you@example.com", Center: at(196, 500)},
		{ID: 4, Class: "UITextField", Secure: true, Label: "Password", Value: "hunter2", Placeholder: "pw", Center: at(196, 560)}}
}

// publish starts a new ref frame of the screen as it is and returns its rows, as the core's look prints them.
func (f *fakeCore) publish() []observe.PublicRow {
	if f.gen == 0 {
		f.gen = labGeneration // the core starts each device's counter at a random value below 2^48
	}
	f.gen++
	rows, err := observe.BuildRefRows(fakeScreen(f.shown), observe.LabelOptions{Width: 393, Height: 852}, "all", f.gen)
	if err != nil {
		panic(err)
	}
	return observe.ProjectRefRows(rows)
}

// failOnce makes the next call of verb fail, as a core does when an input may or may not have landed.
func (f *fakeCore) failOnce(verb string) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.once = verb
}

func (f *fakeCore) Calls() []string {
	f.mu.Lock()
	defer f.mu.Unlock()
	return append([]string(nil), f.calls...)
}

func (f *fakeCore) Stdins() []string {
	f.mu.Lock()
	defer f.mu.Unlock()
	return append([]string(nil), f.stdins...)
}

func reply(v any) Reply {
	b, _ := json.Marshal(v)
	return Reply{JSON: b}
}

func refusedReply(kind, message string) Reply {
	b, _ := json.Marshal(map[string]any{"ok": false, "error": kind, "message": message})
	return Reply{JSON: b, Code: 1}
}

func quoted(s string) json.RawMessage { b, _ := json.Marshal(s); return b }

func (f *fakeCore) Call(_ context.Context, verb string, args json.RawMessage, stdin []byte) (Reply, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.calls = append(f.calls, verb+" "+string(args))
	f.stdins = append(f.stdins, string(stdin))
	// Every call the adapter makes is one the core decodes: its schema, and the command line the core writes from it.
	decode := service.SchemaDecoder(fakeCatalog, verb)
	if decode == nil {
		return refusedReply("usage", "the core has no verb "+verb), nil
	}
	if _, err := decode(args); err != nil {
		return refusedReply("usage", "decode: "+err.Error()), nil
	}
	if f.fatal != nil {
		return Reply{}, f.fatal
	}
	if verb == f.once {
		f.once = ""
		return refusedReply("device-failure", verb+" failed"), nil
	}
	if verb == f.refuse {
		return refusedReply("device-failure", verb+" failed"), nil
	}
	if stdin != nil && verb != "type" {
		return refusedReply("usage", verb+" reads no stdin"), nil
	}
	var a map[string]any
	_ = json.Unmarshal(args, &a)
	switch verb {
	case "status":
		if f.app == "" { // as the core answers for a device that is not up
			return reply(status.NoSession(nil, 0)), nil
		}
		app, _ := json.Marshal(status.App{Display: quoted("Hello"), BundleID: quoted(f.app)})
		res := status.Result{OK: true, State: "ready", Device: "d1", App: app, Session: quoted("run-" + strconv.Itoa(f.starts)),
			DeviceType: &status.DeviceType{Name: "iPhone 15", Points: status.Points{393, 852}},
			Screen:     &status.Screen{Points: status.Points{393, 852}}}
		if f.standby { // as the core marks an unclaimed standby (lifecycleverbs.statusReply)
			return reply(struct {
				status.Result
				Standby bool `json:"standby"`
			}{res, true}), nil
		}
		return reply(res), nil
	case "app list":
		id1, id2 := "com.example.hello", "com.example.settings"
		return reply(map[string]any{"ok": true, "dir": "/apps", "apps": []lifecycle.App{{Name: "hello", Display: "Hello", BundleID: &id1},
			{Name: "settings", Display: "Settings", BundleID: &id2}}}), nil
	case "up":
		if f.standby { // up claims the standby
			f.standby = false
			f.app, _ = a["target"].(string)
			return reply(map[string]any{"ok": true}), nil
		}
		if f.app != "" {
			return refusedReply("busy", f.app+" is already running on device d1"), nil
		}
		f.app, _ = a["target"].(string)
		return reply(map[string]any{"ok": true}), nil
	case "relaunch":
		if f.app == "" {
			return refusedReply("no-session", "nothing is up on device d1"), nil
		}
		if a["app"] != nil { // as the core answers relaunch --app on a session up without the device host
			return refusedReply("usage", "relaunch --app needs the device host (up --dev)"), nil
		}
		f.reruns++
		f.shown = 0
		return reply(map[string]any{"ok": true}), nil
	case "type":
		return typedReply(a, stdin), nil
	case "device open-url":
		if url, _ := a["url"].(string); strings.HasPrefix(url, "https:") && !f.keepSafari { // no app claims it: the core puts Safari in the app's place
			f.app = safariBundle
			f.starts++
		}
		return reply(map[string]any{"ok": true}), nil
	case "down":
		f.app = ""
		return reply(map[string]any{"ok": true}), nil
	case "swipe", "key", "device home", "device foreground":
		return reply(map[string]any{"ok": true}), nil
	case "look":
		if a["image"] == true {
			return reply(map[string]any{"ok": true, "image_b64": fakePNG}), nil
		}
		if a["raw"] == true {
			return reply(map[string]any{"ok": true, "nodes": fakeScreen(f.shown)}), nil
		}
		rows := f.publish()
		return reply(map[string]any{"ok": true, "rows": rows, "rows_total": len(rows), "gen": f.gen, "w": 393, "h": 852}), nil
	case "tap":
		if ref, ok := a["x"].(string); ok {
			if !strings.HasSuffix(ref, "~s"+strconv.FormatUint(f.gen, 10)) {
				// As the core does: the refusal publishes the screen as it is now, in a new frame.
				rows := f.publish()
				b, _ := json.Marshal(map[string]any{"ok": false, "cmd": "tap", "error": "stale-ref", "message": ref + " is from an older screen generation",
					"next": "the rows above are the screen now; use their refs", "gen": f.gen, "rows": rows, "ms": 97.9})
				return Reply{JSON: b, Code: 1}, nil
			}
			f.gen++ // the core expires its ref frame before every input
			if strings.HasPrefix(ref, "@e2~") && f.shown < 2 {
				f.shown++
			}
		}
		return reply(map[string]any{"ok": true}), nil
	}
	return refusedReply("usage", "the fake core does not serve "+verb), nil
}

// typedReply answers type as the core's parseType and text do: --secret takes its text only from the first line of stdin (with
// no text, or "-", which the core's decoding refuses before parseType sees it) and echoes a count; anything else is typed
// from args and echoed back whole, which is why a secure field must go as a secret.
func typedReply(a map[string]any, stdin []byte) Reply {
	text, given := a["text"].(string)
	if a["secret"] != true {
		if !given || stdin != nil {
			return refusedReply("usage", "frostline type TEXT (or --secret with the text on stdin)")
		}
		return reply(map[string]any{"ok": true, "text": text, "via": "hid"})
	}
	if given && text != "-" {
		return refusedReply("usage", "--secret reads the text from stdin: frostline type --secret < FILE")
	}
	line, _ := bufio.NewReader(bytes.NewReader(stdin)).ReadString('\n')
	secret := strings.TrimRight(line, "\r\n")
	if secret == "" {
		return refusedReply("usage", "--secret: no text on stdin")
	}
	if _, _, ok := gesture.TextKeys(secret); !ok {
		return refusedReply("usage", "no US-keyboard key for a character; use --via text")
	}
	return reply(map[string]any{"ok": true, "text": fmt.Sprintf("<secret: %d chars>", utf8.RuneCountInString(secret)), "via": "hid"})
}
