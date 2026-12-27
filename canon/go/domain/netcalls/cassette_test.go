package netcalls

import (
	"testing"
	"time"
)

func TestBuildAndApplyCassette(t *testing.T) {
	now := time.Date(2026, 12, 27, 17, 0, 0, 0, time.UTC)
	calls := []Full{
		{
			Call: Call{N: 1, Method: "GET", URL: "https://api.example.test/v1/events?city=nyc", Status: 200, Done: true},
			Got:  map[string]string{"Content-Type": "application/json", "Set-Cookie": "sid=secret", "Content-Length": "12", "X-Auth-Token": "tok"},
			Body: []byte(`{"v":1}`),
		},
		{
			// Newer response for the same URL replaces the older one.
			Call: Call{N: 2, Method: "GET", URL: "https://api.example.test/v1/events?city=nyc", Status: 200, Done: true},
			Got:  map[string]string{"Content-Type": "application/json", "Content-Encoding": "gzip"},
			Body: []byte(`{"v":2}`),
		},
		{
			// Binary PNG body is base64-encoded.
			Call: Call{N: 3, Method: "GET", URL: "https://cdn.example.test/card.png", Status: 200, Done: true},
			Got:  map[string]string{"Content-Type": "image/png"},
			Body: []byte{0x89, 'P', 'N', 'G', 0x00, 0xff},
		},
		{
			// Mutation skipped by default.
			Call: Call{N: 4, Method: "POST", URL: "https://api.example.test/v1/orders", Status: 201, Done: true},
			Body: []byte(`{"id":9}`),
		},
		{
			// 500 error skipped by default.
			Call: Call{N: 5, Method: "GET", URL: "https://api.example.test/v1/broken", Status: 500, Done: true},
			Body: []byte(`err`),
		},
		{
			// Incomplete call skipped.
			Call: Call{N: 6, Method: "GET", URL: "https://api.example.test/v1/pending", Done: false},
		},
	}

	c, sum, err := BuildCassette(calls, RecordOptions{}, now)
	if err != nil {
		t.Fatalf("BuildCassette: %v", err)
	}
	if sum.Recorded != 2 || sum.Replaced != 1 || sum.SkippedMutation != 1 || sum.SkippedError != 1 || sum.SkippedIncomplete != 1 {
		t.Fatalf("unexpected summary: %+v", sum)
	}
	if c.Entries[0].Body != `{"v":2}` {
		t.Fatalf("expected latest deduplicated body, got %q", c.Entries[0].Body)
	}
	if _, leaked := c.Entries[0].Headers["Set-Cookie"]; leaked {
		t.Fatalf("Set-Cookie leaked into cassette headers: %+v", c.Entries[0].Headers)
	}
	if _, enc := c.Entries[0].Headers["Content-Encoding"]; enc {
		t.Fatalf("Content-Encoding leaked into cassette headers: %+v", c.Entries[0].Headers)
	}
	if c.Entries[1].BodyB64 == "" || c.Entries[1].Body != "" {
		t.Fatalf("expected binary body in body_b64, got %+v", c.Entries[1])
	}

	raw, err := c.Encode()
	if err != nil {
		t.Fatalf("Encode: %v", err)
	}
	parsed, err := ParseCassette(raw)
	if err != nil {
		t.Fatalf("ParseCassette: %v", err)
	}

	book := Book{}
	if _, err = book.Add(&Fake{URL: "old", Status: 418}); err != nil {
		t.Fatalf("seed book: %v", err)
	}
	applied, err := ApplyCassette(&book, parsed, ReplayOptions{Strict: true, Match: MatchPath})
	if err != nil {
		t.Fatalf("ApplyCassette: %v", err)
	}
	if applied.Loaded != 2 || applied.Cleared != 1 || !applied.Strict || applied.Match != MatchPath {
		t.Fatalf("unexpected replay summary: %+v", applied)
	}
	// Strict catch-all must be FIRST (lowest precedence) and entries after it.
	if len(book.Fakes) != 3 || book.Fakes[0].Fail != "offline" || book.Fakes[0].Regex != "" {
		t.Fatalf("expected strict catch-all at index 0, got %+v", book.Fakes)
	}
	// Path match ignores query params.
	if !book.Fakes[1].Meets("GET", "https://api.example.test/v1/events?city=miami&ts=123") {
		t.Fatalf("path regex %q should match different query params", book.Fakes[1].Regex)
	}
	if book.Fakes[1].Meets("GET", "https://api.example.test/v1/events/other") {
		t.Fatalf("path regex %q should not match deeper path", book.Fakes[1].Regex)
	}
}
