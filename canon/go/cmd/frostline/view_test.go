package main

import (
	"strings"
	"testing"

	"frostline/cli/view"
)

// An agent hands the link over as it stands in the answer: an & written as \u0026 would open nothing.
func TestALinkInTheAnswerCanBeCopied(t *testing.T) {
	r := newRig(t, "")
	link := view.Link{URL: "http://127.0.0.1:41733/#t=T&d=demo", Listen: "127.0.0.1:41733", Reach: view.ReachHere}
	if code := r.app.printResult(true, link.Answer(), ""); code != 0 || !strings.Contains(r.stdout.String(), `"url":"`+link.URL+`"`) {
		t.Fatalf("code %d: %s", code, r.stdout)
	}
}
