package netcalls

import (
	"encoding/json"
	"reflect"
	"strings"
	"testing"
)

// What a caller writes, and the fake that the observer reads.
func TestAskBecomesAFake(t *testing.T) {
	for _, c := range []struct {
		said string
		want Fake
	}{
		{`{"status": 500}`, Fake{Status: 500}},
		{`{"url": "*", "status": 503}`, Fake{Status: 503}},
		{`{"url": "https://api.example.com/.*", "fail": "offline"}`, Fake{URL: "https://api.example.com/*", Fail: "offline"}},
		{`{"url": "/cart", "json": {"b": 1, "a": []}}`, Fake{URL: "/cart", Status: 200, Headers: map[string]string{"Content-Type": "application/json"}, Body: []byte(`{"b": 1, "a": []}`)}},
		{`{"url": "/cart", "json": null}`, Fake{URL: "/cart", Status: 200, Headers: map[string]string{"Content-Type": "application/json"}, Body: []byte(`null`)}},
		{`{"url": "/cart", "body": ""}`, Fake{URL: "/cart", Status: 200}},
		{`{"body": "hello", "headers": {"x-try": "1"}, "method": "post"}`, Fake{Method: "POST", Status: 200, Headers: map[string]string{"Content-Type": "text/plain; charset=utf-8", "X-Try": "1"}, Body: []byte("hello")}},
		{`{"delay": 10}`, Fake{Delay: 10}},
		{`{"delay": "500ms", "status": 200, "times": 2}`, Fake{Delay: 0.5, Status: 200, Times: 2}},
		{`{"fail": "NSURLErrorTimedOut"}`, Fake{Fail: "timeout"}},
		{`{"fail": "-1005"}`, Fake{Fail: "lost"}},
		{`{"fail": "not connected to internet"}`, Fake{Fail: "offline"}},
		{`{"url": "re:/users/[0-9]+$", "status": 404}`, Fake{Regex: "/users/[0-9]+$", Status: 404}},
	} {
		ask, err := AskOf([]byte(c.said))
		if err != nil {
			t.Errorf("%s: %v", c.said, err)
			continue
		}
		fake, err := ask.Fake()
		if err != nil {
			t.Errorf("%s: %v", c.said, err)
			continue
		}
		if len(fake.Body) == 0 {
			fake.Body = nil
		}
		if !reflect.DeepEqual(*fake, c.want) {
			t.Errorf("%s: %+v, want %+v", c.said, *fake, c.want)
		}
	}
}

func TestAskIsRefusedInWords(t *testing.T) {
	for said, want := range map[string]string{
		`{}`:                                             "say what the app gets",
		`{"url": "/a"}`:                                  "say what the app gets",
		`{"status": 5000}`:                               "status is",
		`{"status": "500"}`:                              "status is a whole number",
		`{"status": 500, "fail": "offline"}`:             "has no answer",
		`{"fail": "broken"}`:                             "offline, timeout, lost, refused, dns, tls",
		`{"delay": 10000}`:                               "in seconds",
		`{"delay": -1}`:                                  "in seconds",
		`{"delay": "soon"}`:                              "number of seconds",
		`{"status": 200, "times": 0}`:                    "from 1",
		`{"code": 500}`:                                  `unknown field "code"`,
		`{"json": 1, "body": "x"}`:                       "not both",
		`{"url": "re:(", "status": 500}`:                 "cannot be read",
		`{"url": "a b", "status": 500}`:                  "without a space",
		`{"url": "{\"error\":1}", "status": 500}`:        "that is a body",
		`{"status": 200, "headers": {"a b": "c"}}`:       "a header is",
		`{"status": 200, "headers": {"A": "c\r\nB: d"}}`: "a header is",
		`{"status": 200} {}`:                             "one object",
	} {
		ask, err := AskOf([]byte(said))
		if err == nil {
			_, err = ask.Fake()
		}
		if err == nil || !strings.Contains(err.Error(), want) {
			t.Errorf("%s: %v, want %q", said, err, want)
		}
	}
}

func TestABookNumbersItsFakesOnce(t *testing.T) {
	book := ReadBook(nil)
	for _, want := range []int{1, 2} {
		if n, err := book.Add(&Fake{Status: 500}); err != nil || n != want {
			t.Fatalf("%d %v, want %d", n, err, want)
		}
	}
	if gone := book.Clear(1); len(gone) != 1 || gone[0].N != 1 || book.Off {
		t.Fatalf("%+v %+v", gone, book)
	}
	if gone := book.Clear(0); len(gone) != 1 || !book.Off {
		t.Fatalf("%+v %+v", gone, book)
	}
	book = ReadBook(book.Encode())
	if n, err := book.Add(&Fake{Status: 404}); err != nil || n != 3 || book.Off { // the app counts by number: 1 would be met already
		t.Fatalf("%d %v %+v", n, err, book)
	}
	if hostile := ReadBook([]byte(`{"fakes": [{"n": 0}, {"n": 99999}, {"n": 7}], "last": -4}`)); len(hostile.Fakes) != 1 || hostile.Last != 7 {
		t.Fatalf("%+v", hostile)
	}
	full := Book{Last: FakesMax}
	if _, err := full.Add(&Fake{Status: 500}); err == nil {
		t.Fatal("a number past the observer's table")
	}
	heavy := Book{}
	for range BodiesMax / BodyMax {
		if _, err := heavy.Add(&Fake{Status: 200, Body: make([]byte, BodyMax)}); err != nil {
			t.Fatal(err)
		}
	}
	if _, err := heavy.Add(&Fake{Status: 200, Body: []byte("x")}); err == nil {
		t.Fatal("more than the app reads")
	}
	// the observer's file is at most 32 MiB (net_calls.m FILE_MAX): the bodies in base64 stay below
	if raw := heavy.Encode(); len(raw) > 24<<20 || !json.Valid(raw) {
		t.Fatalf("%d bytes", len(raw))
	}
}

func TestMeetsAsTheObserverDoes(t *testing.T) {
	const url = "https://api.example.com/v1/Cart/7?page=2"
	for said, want := range map[string]bool{
		"": true, "/v1/cart": true, "*/cart/*": true, "api.example.com*page=2": true, "cart*v1": false, "/v2": false, "re:/cart/[0-9]+": true, "re:^/cart": false,
	} {
		fake := &Fake{}
		if err := fake.address(said); err != nil {
			t.Fatal(err)
		}
		if got := fake.Meets("GET", url); got != want {
			t.Errorf("%q: %t", said, got)
		}
		fake.Method = "POST"
		if fake.Meets("GET", url) {
			t.Errorf("%q: a GET meets a POST's fake", said)
		}
	}
}

func TestAFakeSaysWhatItDoes(t *testing.T) {
	for want, fake := range map[string]Fake{
		"every address: status 500, 0 bytes":                                   {Status: 500},
		"POST /cart: fails with -1009 notConnectedToInternet, after 2 s, once": {URL: "/cart", Method: "POST", Fail: "offline", Delay: 2, Times: 1},
		"re:/a$: the server's own answer, after 0.5 s, 3 times":                {Regex: "/a$", Delay: 0.5, Times: 3},
	} {
		if got := fake.Names() + ": " + fake.Gives(); got != want {
			t.Errorf("%q, want %q", got, want)
		}
	}
}

func TestABodyGetsItsKind(t *testing.T) {
	for body, want := range map[string]string{
		`{"items": []}`: "application/json", " 7\n": "application/json", "gone": "text/plain; charset=utf-8", "<!DOCTYPE html><p>x": "text/html; charset=utf-8",
		"\x89PNG\r\n\x1a\n": "image/png", "\xff\xd8\xff\xe0": "image/jpeg", "\x00\xff": "application/octet-stream",
	} {
		if got := kindOf([]byte(body)); got != want {
			t.Errorf("%q: %s, want %s", body, got, want)
		}
	}
	fake, err := (&Ask{Body: []byte("{}"), HasBody: true, Headers: map[string]string{"content-type": "text/x", "x-try": "1"}}).Fake()
	if err != nil || len(fake.Headers) != 2 || fake.Headers["Content-Type"] != "text/x" || fake.Headers["X-Try"] != "1" {
		t.Fatalf("%+v %v", fake, err)
	}
}
