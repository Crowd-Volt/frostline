package observeverbs

import (
	"encoding/json"
	"fmt"
	"slices"
	"strings"
	"testing"
	"time"

	"frostline/domain/netcalls"
	"frostline/service"
)

const netLoaded = `{"status":"ok","began":true,"since":1000.5,"from_start":false}`

// netSeen is the observer's list: a call that a fake answered, one that failed, a redirect, and what is not seen.
const netSeen = `{"status":"ok","began":false,"since":1000.5,"from_start":true,"ever":3,"web":true,"sockets":["192.0.2.9 5432"],"other_count":1,` +
	`"others":[{"kind":"websocket","url":"wss://example.test/live?token=zq1qz"}],"calls":[` +
	`{"n":1,"leg":0,"method":"GET","url":"https://example.test/list?page=2&access_token=zq2qz","kind":"data","begin":1,"end":1.0125,"done":true,"status":503,"size":21,"fake":1},` +
	`{"n":2,"leg":0,"method":"POST","url":"https://example.test/cart","kind":"data","begin":2,"end":3,"done":true,"size":0,` +
	`"error":{"domain":"NSURLErrorDomain","code":-1009,"text":"The Internet connection appears to be offline."}},` +
	`{"n":3,"leg":1,"method":"GET","url":"https://example.test/after","kind":"data","begin":4,"done":false,"size":0}]}`

const netFull = `{"status":"ok","from_start":true,"since":1,"call":{"n":3,"leg":1,"method":"POST","url":"https://example.test/in","begin":1,"end":1.5,"done":true,"status":200,` +
	`"size":30,"sent_size":27,"asked":{"Authorization":"Bearer zq3qz","Content-Type":"application/json"},"got":{"Set-Cookie":"a=zq4qz","Content-Type":"application/json"},` +
	`"sent":"eyJwYXNzd29yZCI6InpxNXF6IiwiYSI6MX0=","body":"eyJ0b2tlbiI6InpxNnF6IiwibmFtZSI6IkFkYSJ9"}}`

func netRigOf(t *testing.T) (*netRig, *fakeDevice) {
	t.Helper()
	device := toolDevice(map[string]string{"net-load": netLoaded, "net-calls": netSeen, "net-call": netFull})
	return newRig(device), device
}

func (a answer) lines(t *testing.T, name string) []string {
	t.Helper()
	var out []string
	if raw, has := a.body[name]; has {
		if err := json.Unmarshal(raw, &out); err != nil {
			t.Fatalf("%s: %v", raw, err)
		}
	}
	return out
}

func TestAFakeGoesIntoThePhoneAndTheAppReadsIt(t *testing.T) {
	t.Parallel()
	rig, device := netRigOf(t)
	got := rig.serve(t, "net", `{"action":"fake","url":"/list","status":503,"body":"{\"error\": \"broken\"}","header":["X-Try: 1"],"times":2}`)
	if !got.flag("ok") || got.str("in_force") != "now" || got.str("for") != "/list" || got.str("gives") != "status 503, 19 bytes, 2 times" || !strings.Contains(got.str("next"), "relaunch") {
		t.Fatalf("answer %s", got.stdout)
	}
	book := netcalls.ReadBook(device.netBook)
	if len(book.Fakes) != 1 || book.Fakes[0].N != 1 || string(book.Fakes[0].Body) != `{"error": "broken"}` || book.Fakes[0].Headers["Content-Type"] != "application/json" ||
		book.Fakes[0].Headers["X-Try"] != "1" {
		t.Fatalf("file %s", device.netBook)
	}
	rig.serve(t, "net", `{"action":"fake","fake_json":"{\"fail\": \"offline\", \"delay\": 1}"}`)
	if book = netcalls.ReadBook(device.netBook); len(book.Fakes) != 2 || book.Fakes[1].N != 2 || book.Fakes[1].Fail != "offline" { // the newest last: it wins
		t.Fatalf("file %s", device.netBook)
	}
	if want := []string{"net-load ", "net-load "}; !slices.Equal(device.asked, want) {
		t.Fatalf("asked %q", device.asked)
	}
	if text := rig.serveHuman(t, "net", `{"action":"fake","status":500}`); !strings.HasPrefix(text, "✓ fake 3, now: every address -> status 500, 0 bytes\n") {
		t.Fatalf("human %q", text)
	}
}

func TestAFakeIsRefusedInWords(t *testing.T) {
	t.Parallel()
	for args, want := range map[string]string{
		`{"deadline":9}`:                     "say what the app gets",
		`{"status":500,"fail":"offline"}`:    "a call that fails has no answer",
		`{"delay":"10000"}`:                  "10 is ten seconds",
		`{"status":200,"header":["broken"]}`: "Name: value",
		`{"file":"/x"}`:                      "not sent",
		`{"fake_json":"{}","status":500}`:    "no other option",
		`{"fake_json":"{\"delayMs\": 5}"}`:   "delayMs",
		`{"status":0}`:                       "100 to 599",
		`{"status":200,"times":0}`:           "from 1",
	} {
		rig, device := netRigOf(t)
		got := rig.serve(t, "net", `{"action":"fake",`+args[1:])
		if got.flag("ok") || got.str("error") != "usage" || !strings.Contains(got.str("message"), want) || device.netBook != nil || len(device.asked) != 0 {
			t.Errorf("%s: %s", args, got.stdout)
		}
	}
}

// A device with no app up keeps the fake on the host for its next start; a device that is up takes in what was not taken by it.
func TestAFakeBeforeTheStartWaits(t *testing.T) {
	t.Parallel()
	rig, device := netRigOf(t)
	rig.down = &worldHost{}
	got := rig.serve(t, "net", `{"action":"fake","status":500}`)
	if !got.flag("ok") || !strings.Contains(got.str("in_force"), "after up") || len(netcalls.ReadBook(rig.waiting["d1"]).Fakes) != 1 {
		t.Fatalf("answer %s, waiting %s", got.stdout, rig.waiting["d1"])
	}
	rig.down = nil
	device.netBook = []byte(`{"fakes":[{"n":4,"status":404}],"last":4}`)
	rig.serve(t, "net", `{"action":"calls"}`)
	book := netcalls.ReadBook(device.netBook)
	if len(book.Fakes) != 2 || book.Fakes[1].N != 5 || book.Fakes[1].Status != 500 || rig.waiting["d1"] != nil {
		t.Fatalf("file %s, waiting %s", device.netBook, rig.waiting["d1"])
	}
	rig.down = &worldHost{}
	rig.serve(t, "net", `{"action":"fake","status":500}`)
	if got = rig.serve(t, "net", `{"action":"clear"}`); !got.flag("ok") || rig.waiting["d1"] != nil {
		t.Fatalf("answer %s, waiting %s", got.stdout, rig.waiting["d1"])
	}
}

func TestCallsAreListedWithoutTheirSecrets(t *testing.T) {
	t.Parallel()
	rig, device := netRigOf(t)
	device.netBook = []byte(`{"fakes":[{"n":1,"url":"/list","status":503},{"n":2,"url":"/basket","status":500}],"last":2}`)
	device.netHits = []uint32{0, 1, 0}
	got := rig.serve(t, "net", `{"action":"calls"}`)
	if strings.Contains(got.stdout, "zq") {
		t.Fatalf("a secret is shown: %s", got.stdout)
	}
	var calls []map[string]any
	if err := json.Unmarshal(got.body["calls"], &calls); err != nil || len(calls) != 3 {
		t.Fatalf("answer %s", got.stdout)
	}
	if calls[0]["id"] != "1" || calls[0]["status"] != 503.0 || calls[0]["ms"] != 12.5 || calls[0]["fake"] != 1.0 || calls[0]["failed"] != true ||
		calls[1]["error"] != "-1009 notConnectedToInternet: The Internet connection appears to be offline." || calls[2]["id"] != "3.1" || calls[2]["running"] != true {
		t.Fatalf("calls %v", calls)
	}
	if unmet := got.lines(t, "unmet"); len(unmet) != 1 || !strings.HasPrefix(unmet[0], "no call met fake 2 (/basket); the app asked GET https://example.test/after, POST https://example.test/cart") {
		t.Fatalf("unmet %q", unmet)
	}
	not := strings.Join(got.lines(t, "not_seen"), "\n")
	for _, want := range []string{"wss://example.test/live?token=(hidden)", "1 open connection(s) past URLSession", "192.0.2.9 5432", "web view"} {
		if !strings.Contains(not, want) {
			t.Errorf("not seen %q lacks %q", not, want)
		}
	}
	for args, want := range map[string]string{`{"failed":true}`: "1 2", `{"url":"/cart"}`: "2", `{"last":1}`: "3.1"} {
		_ = json.Unmarshal(rig.serve(t, "net", `{"action":"calls",`+args[1:]).body["calls"], &calls)
		ids := []string{}
		for _, call := range calls {
			ids = append(ids, fmt.Sprint(call["id"]))
		}
		if strings.Join(ids, " ") != want {
			t.Errorf("%s: %v, want %s", args, ids, want)
		}
	}
	if text := rig.serveHuman(t, "net", `{"action":"calls"}`); !strings.Contains(text, "2  POST  https://example.test/cart  failed: -1009 notConnectedToInternet") || strings.Contains(text, "zq") {
		t.Errorf("human %q", text)
	}
}

func TestOneCallInFullHidesAndShows(t *testing.T) {
	t.Parallel()
	rig, device := netRigOf(t)
	got := rig.serve(t, "net", `{"action":"calls","id":"3.1"}`)
	if strings.Contains(got.stdout, "zq") || !slices.Equal(got.lines(t, "hidden"), []string{"authorization", "password", "set-cookie", "token"}) {
		t.Fatalf("answer %s", got.stdout)
	}
	if device.asked[0] != "net-call 3 1" || !strings.Contains(got.stdout, `Ada`) {
		t.Fatalf("asked %q, answer %s", device.asked, got.stdout)
	}
	if got = rig.serve(t, "net", `{"action":"calls","id":"3.1","show":["Set-Cookie"]}`); !strings.Contains(got.stdout, "zq4qz") || strings.Contains(got.stdout, "zq3qz") || strings.Contains(got.stdout, "zq6qz") {
		t.Fatalf("answer %s", got.stdout)
	}
	device.answers["net-call"] = `{"status":"ok","call":{"n":4,"method":"POST","url":"https://example.test/up","done":true,"status":200,"sent_size":50000}}`
	if got = rig.serve(t, "net", `{"action":"calls","id":"4"}`); !strings.Contains(got.stdout, "a stream: its bytes are not kept") {
		t.Fatalf("answer %s", got.stdout)
	}
	device.answers["net-call"] = `{"status":"ok"}`
	if got = rig.serve(t, "net", `{"action":"calls","id":"9"}`); got.str("error") != "not-found" {
		t.Fatalf("answer %s", got.stdout)
	}
	if got = rig.serve(t, "net", `{"action":"calls","id":"/cart"}`); got.str("error") != "usage" || !strings.Contains(got.str("message"), "--url") {
		t.Fatalf("answer %s", got.stdout)
	}
}

// The first question makes the app's next start note from its first call; clearing the last fake takes that back, and a clear in a
// phone where nobody asked touches nothing.
func TestAskingAndClearingLeaveTheRightFile(t *testing.T) {
	t.Parallel()
	rig, device := netRigOf(t)
	if got := rig.serve(t, "net", `{"action":"clear"}`); !got.flag("ok") || device.netBook != nil || len(device.asked) != 0 {
		t.Fatalf("answer %s, file %s, asked %q", got.stdout, device.netBook, device.asked)
	}
	rig.serve(t, "net", `{"action":"calls"}`)
	if string(device.netBook) != `{"fakes":[]}` {
		t.Fatalf("file %s", device.netBook)
	}
	rig.serve(t, "net", `{"action":"fake","url":"/basket","status":500}`)
	rig.serve(t, "net", `{"action":"fake","url":"/list","status":500}`)
	device.netHits = []uint32{0, 0, 4}
	got := rig.serve(t, "net", `{"action":"clear","id":"2"}`)
	if len(got.lines(t, "unmet")) != 0 || !strings.Contains(got.stdout, `"met": 4`) && !strings.Contains(got.stdout, `"met":4`) {
		t.Fatalf("answer %s", got.stdout)
	}
	rig.serve(t, "net", `{"action":"fake","url":"/basket2","status":500}`)
	if unmet := rig.serve(t, "net", `{"action":"clear"}`).lines(t, "unmet"); len(unmet) != 2 || !strings.Contains(unmet[0], "the app asked GET ") || unmet[1] != "no call met fake 3 (/basket2)" {
		t.Fatalf("unmet %q", unmet) // what the app asked instead is said once
	}
	if book := netcalls.ReadBook(device.netBook); !book.Off || len(book.Fakes) != 0 || book.Last != 3 {
		t.Fatalf("file %s", device.netBook)
	}
	if got = rig.serve(t, "net", `{"action":"clear","id":"7"}`); got.str("error") != "not-found" {
		t.Fatalf("answer %s", got.stdout)
	}
}

func TestARuntimeWithoutTheStepsIsNotPromisedAFake(t *testing.T) {
	t.Parallel()
	rig, device := netRigOf(t)
	device.answers["net-load"] = `{"status":"ok","missing":["NSURLSessionConfiguration setProtocolClasses:"]}`
	if got := rig.serve(t, "net", `{"action":"fake","status":500}`); got.str("error") != "unsupported" {
		t.Fatalf("answer %s", got.stdout)
	}
	device.answers["net-load"] = `{"status":"unknown-verb"}`
	if got := rig.serve(t, "net", `{"action":"fake","status":500}`); got.str("error") != "unsupported" || !strings.Contains(got.stdout, "older than this command") {
		t.Fatalf("answer %s", got.stdout)
	}
}

// Apple's patterns and Go's differ in a few forms. A fake whose pattern the phone refused is not "in force", and does not stay in the file.
func TestAPatternThatThePhoneRefusesIsNoFake(t *testing.T) {
	t.Parallel()
	rig, device := netRigOf(t)
	rig.serve(t, "net", `{"action":"fake","url":"/a","status":500}`)
	device.answers["net-load"] = `{"status":"ok","refused":[2]}`
	got := rig.serve(t, "net", `{"action":"fake","url":"re:/cart(?P<n>[0-9])","status":500}`)
	if got.str("error") != "usage" || !strings.Contains(got.str("message"), "does not take the pattern") {
		t.Fatalf("answer %s", got.stdout)
	}
	if book := netcalls.ReadBook(device.netBook); len(book.Fakes) != 1 || book.Fakes[0].URL != "/a" {
		t.Fatalf("file %s", device.netBook)
	}
}

// Each call reads the fakes' file and writes it again: of two at once the later would drop the earlier one's fake.
func TestCallsOfOneDeviceTakeTurns(t *testing.T) {
	t.Parallel()
	books := WaitingFakes(fakeWaiting{})
	end := books.turn(&service.Request{Device: "a"})
	books.turn(&service.Request{Device: "b"})() // another device's does not wait
	second := make(chan struct{})
	go func() {
		defer books.turn(&service.Request{Device: "a"})()
		close(second)
	}()
	select {
	case <-second:
		t.Fatal("two calls of one device at once")
	case <-time.After(50 * time.Millisecond):
	}
	end()
	<-second
}

// What the record does not hold is said for each kind; and no question leaves its answer, with calls and bodies, in the device's folder.
func TestWhatIsNotSeenIsSaid(t *testing.T) {
	t.Parallel()
	rig, device := netRigOf(t)
	for seen, want := range map[string]string{
		`"web":false`:  "",
		`"web":"busy"`: "the app's main thread is busy, so nobody looked for a web view",
		`"web":true`:   "a web view is on screen: what the page itself loads is neither shown nor faked",
		`"others":[{"kind":"background","url":"https://example.test/big?token=zq9qz"}]`: "calls of a background session are neither shown nor faked: https://example.test/big?token=(hidden)",
	} {
		device.answers["net-calls"] = `{"status":"ok","calls":[],` + seen + `}`
		if got := rig.serve(t, "net", `{"action":"calls"}`); strings.Join(got.lines(t, "not_seen"), "\n") != want {
			t.Errorf("%s: %s", seen, got.stdout)
		}
	}
	if device.kept != 0 || len(device.asked) == 0 {
		t.Fatalf("%d of %q stay in the device's folder", device.kept, device.asked)
	}
}

// Under a UI test the observer that answers is the test runner's: a fake would be "in force" in an app that nobody tests.
func TestAnAppUnderAUITestIsNotPromisedAFake(t *testing.T) {
	t.Parallel()
	for _, args := range []string{`{"action":"fake","status":500}`, `{"action":"calls"}`, `{"action":"clear"}`} {
		rig, device := netRigOf(t)
		device.session.UnderTest = true
		if got := rig.serve(t, "net", args); got.str("error") != "unsupported" || !strings.Contains(got.str("message"), "UI test") || len(device.asked) != 0 || device.netBook != nil {
			t.Errorf("%s: %s, asked %q", args, got.stdout, device.asked)
		}
	}
}

// A fake that was asked for while the device started comes into its file with the next question: the app reads it before the list is made.
func TestAFakeThatCameLateIsRead(t *testing.T) {
	t.Parallel()
	rig, device := netRigOf(t)
	device.netBook, rig.waiting["d1"] = []byte(`{"fakes":[]}`), []byte(`{"fakes":[{"n":1,"status":500}],"last":1}`)
	rig.serve(t, "net", `{"action":"calls"}`)
	rig.serve(t, "net", `{"action":"calls"}`)
	if want := []string{"net-load ", "net-calls ", "net-calls "}; !slices.Equal(device.asked, want) {
		t.Fatalf("asked %q, want %q", device.asked, want)
	}
}
