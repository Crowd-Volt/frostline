//go:build linux

package run

import (
	"fmt"
	"strings"
	"testing"

	"frostline/codemode/runjson"
)

// netDevice is a device whose app asks /cart and never /basket.
func netDevice(argv []string, _ [][]string) runjson.Object {
	if len(argv) < 2 || argv[0] != "net" {
		return runjson.Object{"ok": true}
	}
	switch argv[1] {
	case "fake":
		return runjson.Object{"ok": true, "id": 1, "for": "/basket", "gives": "status 500, 0 bytes", "in_force": "now", "next": "frostline relaunch"}
	case "clear":
		return runjson.Object{"ok": true, "cleared": []any{}, "left": 0}
	}
	call := runjson.Object{"id": "7", "method": "GET", "url": "https://api.example.test/cart?page=2", "status": 200, "failed": false, "size": 2000,
		"headers": runjson.Object{"Set-Cookie": "(hidden)", "Authorization": "Bearer shown"}, "body": strings.Repeat("a line\n", 1000)}
	return runjson.Object{"ok": true, "calls": []any{call}, "call": call, "total": 1, "record": "from the app's start", "secret_path": "/home/somebody",
		"unmet": []any{"no call met fake 1 (/basket); the app asked GET https://api.example.test/cart"}}
}

// The calls the docs show, run as a script: what reaches the command line, and what a script reads of the reply.
func TestNetFakeIsCalledAsTheDocsSay(t *testing.T) {
	result, events := tyRun(t, `
d.net.fake({url: "/api/cart", status: 500, json: {b: "two\nlines", a: [1, null]}});
d.net.fake("/api/cart", {status: 404});
d.net.fake(/cart\/[0-9]+/, {fail: "offline"});
d.net.fake({fail: "timeout", delay: 2, times: 1, method: "POST"});
d.net.fake({body: "<p>", headers: {"content-type": "text/html"}});
d.net.fake({json: [], headers: {"Content-Type": "application/hal+json"}});
const one = d.net.calls({id: 7}).call;
d.net.calls("7.1", {show: ["authorization", "body"]});
d.net.calls({url: /cart$/, failed: true, last: 5});
const all = d.net.calls();
d.net.clear(1);
console.log(JSON.stringify([one.url, one.headers["Set-Cookie"], one.headers.Authorization, one.body.length, all.unmet.length, all.record, "secret_path" in all]));
d.net.clear();
`, "ts", netDevice, nil, nil)
	tySame(t, tyValue(t, result, events), `["https://api.example.test/cart?page=2", "(hidden)", "Bearer shown", 7000, 1, "from the app's start", false]`)
	want := []string{
		`["net" "fake" "--fake-json={\"body\":\"{\\\"b\\\":\\\"two\\\\nlines\\\",\\\"a\\\":[1,null]}\",\"headers\":{\"Content-Type\":\"application/json\"},\"status\":500,\"url\":\"/api/cart\"}"]`,
		`["net" "fake" "--fake-json={\"status\":404,\"url\":\"/api/cart\"}"]`,
		`["net" "fake" "--fake-json={\"fail\":\"offline\",\"url\":\"re:cart\\\\/[0-9]+\"}"]`,
		`["net" "fake" "--fake-json={\"delay\":2,\"fail\":\"timeout\",\"method\":\"POST\",\"times\":1}"]`,
		`["net" "fake" "--fake-json={\"body\":\"<p>\",\"headers\":{\"content-type\":\"text/html\"}}"]`,
		`["net" "fake" "--fake-json={\"body\":\"[]\",\"headers\":{\"Content-Type\":\"application/hal+json\"}}"]`,
		`["net" "calls" "7"]`,
		`["net" "calls" "--show=authorization" "--show=body" "7.1"]`,
		`["net" "calls" "--failed" "--last=5" "--url=re:cart$"]`,
		`["net" "calls"]`,
		`["net" "clear" "1"]`,
		`["net" "clear"]`,
	}
	for i, line := range want {
		if i >= len(events) {
			t.Fatalf("no call %d, want %s", i, line)
		}
		if got := fmt.Sprintf("%q", events[i]); got != line {
			t.Errorf("call %d was %s, want %s", i, got, line)
		}
	}
	if len(events) != len(want) {
		t.Errorf("%d calls, want %d: after d.net.clear() nothing is asked at the end", len(events), len(want))
	}
}

// A script that faked an address its app never asked would end well and prove nothing: the run's own reply says so.
func TestARunSaysWhichFakeWasNotMet(t *testing.T) {
	result, events := tyRun(t, `d.net.fake({url: "/basket", status: 500}); d.relaunch(); console.log(1);`, "ts", netDevice, nil, nil)
	unmet, _ := result["fakes_unmet"].([]any)
	if len(unmet) != 1 || !strings.HasPrefix(fmt.Sprint(unmet[0]), "no call met fake 1 (/basket); the app asked GET https://api.example.test/cart") {
		t.Fatalf("result %s", runjson.Encode(result))
	}
	if last := fmt.Sprintf("%q", events[len(events)-1]); last != `["net" "calls" "--last=1"]` {
		t.Fatalf("the last call was %s", last)
	}
	if line := string(EncodeAnswer(result)); strings.Index(line, `"fakes_unmet"`) > strings.Index(line, `"stdout"`) {
		t.Fatalf("an agent reads it after what the script printed: %s", line)
	}
	if text := FormatHuman(result); !strings.Contains(text, "no call met fake 1") {
		t.Fatalf("a person reads %q", text)
	}
	result, _ = tyRun(t, `d.look();`, "ts", netDevice, nil, nil)
	if result["fakes_unmet"] != nil {
		t.Fatalf("a run that faked nothing says %v", result["fakes_unmet"])
	}
}

// A word that is not one of d.net.fake's, or a value of another kind, is refused with what a script writes.
func TestNetFakeSaysWhatItTakes(t *testing.T) {
	for script, want := range map[string]string{
		`d.net.fake({status: "500" as any})`:                      "status: 500, a whole number",
		`d.net.fake({url: "/a", delay: "10s" as any})`:            "delay: 10, in seconds",
		`d.net.fake({url: "/a", status: 200, header: {}} as any)`: "headers: {",
		`d.net.fake({code: 500} as any)`:                          "status?: number",
		`d.net.fake({fail: "nointernet"} as any)`:                 "offline",
	} {
		result, events := tyRun(t, script, "ts", netDevice, nil, nil)
		if said := string(runjson.Encode(result)); len(events) != 0 || !strings.Contains(strings.ReplaceAll(said, `\\"`, `"`), want) {
			t.Errorf("%s: %q, %s", script, events, said)
		}
	}
}

// A script that ends with d.down() takes its fakes with it: which of them nobody met is asked before.
func TestARunThatTakesItsDeviceDownSaysItToo(t *testing.T) {
	result, events := tyRun(t, `d.net.fake({url: "/basket", status: 500}); d.relaunch(); d.down();`, "ts", netDevice, nil, nil)
	if unmet, _ := result["fakes_unmet"].([]any); len(unmet) != 1 {
		t.Fatalf("result %s", runjson.Encode(result))
	}
	last := fmt.Sprintf("%q", events[len(events)-2:])
	if last != `[["net" "calls" "--last=1"] ["down"]]` {
		t.Fatalf("the last calls were %s", last)
	}
	if _, events = tyRun(t, `d.down();`, "ts", netDevice, nil, nil); len(events) != 1 {
		t.Fatalf("a run that faked nothing asked %q", events)
	}
}
