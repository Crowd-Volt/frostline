package observeverbs

import (
	"encoding/json"
	"slices"
	"strings"
	"testing"
)

func hasPage(answer string) *fakeDevice {
	said, _ := json.Marshal(answer) //nolint:errchkjson // a text
	one := `{"status":"ok","answer":` + string(said) + `}`
	return &fakeDevice{answers: map[string]string{"web-run": one, "web-console": one,
		"web-list": `{"status":"ok","pages":[{"title":"Cart","url":"https://example.com/cart","loading":false,"at":[0,100,402,700]},{"title":"Ad\u001b[2J","url":"about:blank","loading":true,"at":[0,0,10,10]}]}`}}
}

func TestAScriptsAnswerIsTheValueItself(t *testing.T) {
	t.Parallel()
	device := hasPage(`{"type":"object","value":{"b":1,"a":[null,"<p>"]},"cut":false}`)
	got := newRig(device).serve(t, "device web", `{"script":" cart.items ","page":2,"timeout":3}`)
	if !got.flag("ok") || !strings.Contains(got.stdout, `"page":2,"type":"object","value":{"b":1,"a":[null,"<p>"]}`) || strings.Contains(got.stdout, "cut") {
		t.Error(got.stdout)
	}
	if want := []string{`web-run {"page":2,"script":"cart.items","wait_ms":3000}`}; !slices.Equal(device.asked, want) || device.kept != 0 {
		t.Errorf("asked %q, %d answers stay in the device's folder", device.asked, device.kept)
	}
}

func TestThePagesAreCountedAndTheirNamesArePlain(t *testing.T) {
	t.Parallel()
	got := newRig(hasPage("")).serve(t, "device web", `{}`)
	if !got.flag("ok") || !strings.Contains(got.stdout, `"page":1,"title":"Cart"`) || !strings.Contains(got.stdout, `"page":2`) || strings.Contains(got.stdout, `\u001b`) {
		t.Error(got.stdout)
	}
	none := newRig(&fakeDevice{answers: map[string]string{"web-list": `{"status":"ok","pages":[]}`}}).serve(t, "device web", `{}`)
	if !none.flag("ok") || !strings.Contains(none.stdout, `"pages":[]`) || !strings.Contains(none.str("hint"), "SFSafariViewController") {
		t.Error(none.stdout)
	}
}

func TestTheConsoleSaysThatItBeganAndWhatIsMissing(t *testing.T) {
	t.Parallel()
	first := newRig(hasPage(`{"type":"object","value":{"began":true,"count":0,"lines":[]},"cut":false}`)).serve(t, "device web", `{"console":true}`)
	if !first.flag("ok") || !first.flag("began") || !strings.Contains(first.stdout, `"lines":[]`) || !strings.Contains(first.str("hint"), "ask again") {
		t.Error(first.stdout)
	}
	device := hasPage(`{"type":"object","value":{"began":false,"count":5,"lines":[{"at":1,"level":"error","text":"a\nb"}]},"cut":true}`)
	got := newRig(device).serve(t, "device web", `{"console":true}`)
	if !got.flag("cut") || got.flag("began") || device.asked[0] != `web-console {"page":1,"wait_ms":10000}` {
		t.Errorf("asked %q: %s", device.asked, got.stdout)
	}
	reply := newObject().set("page", 1).set("count", 5).set("lines", []webLine{{Level: "error", Text: "a\n\x1b[2Jb"}})
	if text := webHuman(reply); text != "error  a\nb\n(4 older lines are not kept)" {
		t.Errorf("in words: %q", text)
	}
}

func TestWhatAPersonReadsOfAPagesValue(t *testing.T) {
	t.Parallel()
	for value, want := range map[string]string{`"Shop\nnow"`: "Shop\nnow", `"\u001b]0;x\u0007y"`: "y", `3`: "3", `null`: "null", `{"a":1}`: `{"a":1}`} {
		if got := webHuman(newObject().set("page", 1).set("type", "x").set("value", json.RawMessage(value))); got != want {
			t.Errorf("%s: %q, not %q", value, got, want)
		}
	}
}

func TestWhatIsAskedWronglyReachesNoPage(t *testing.T) {
	t.Parallel()
	for _, args := range []string{`{"script":"a","console":true}`, `{"script":" "}`, `{"page":2}`, `{"timeout":3}`, `{"script":"a","page":0}`, `{"script":"a","page":17}`,
		`{"script":"a","timeout":0}`, `{"script":"a","timeout":241}`, `{"script":"` + strings.Repeat("a", webMost) + `"}`} {
		device := hasPage("")
		if got := newRig(device).serve(t, "device web", args); got.str("error") != "usage" || len(device.asked) != 0 {
			t.Errorf("%.60s: %.200s asked %q", args, got.stdout, device.asked)
		}
	}
}

func TestAPageThatFailsIsSaidSo(t *testing.T) {
	t.Parallel()
	for answer, want := range map[string][2]string{
		`{"status":"threw","message":"ReferenceError: x"}`:    {"script-failed", "ReferenceError: x"},
		`{"status":"failed","message":"gone"}`:                {"device-failed", "gone"},
		`{"status":"timeout"}`:                                {"timeout", "10 s"},
		`{"status":"no-page","count":0}`:                      {"not-found", "No web view"},
		`{"status":"no-page","count":1}`:                      {"not-found", "shows 1"},
		`{"status":"unknown-command"}`:                        {"unsupported", ""},
		`{"status":"ok"}`:                                     {"device-failed", "cannot be read"},
		`{"status":"ok","answer":"{\"type\":\"string\"}"}`:    {"device-failed", "cannot be read"},
		`{"status":"ok","answer":"{\"value\":1e999999999}"}x`: {"device-failed", "cannot be read"},
	} {
		got := newRig(&fakeDevice{answers: map[string]string{"web-run": answer}}).serve(t, "device web", `{"script":"x"}`)
		if got.flag("ok") || got.str("error") != want[0] || !strings.Contains(got.str("message"), want[1]) {
			t.Errorf("%s: %s", answer, got.stdout)
		}
	}
}
