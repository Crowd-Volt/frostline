package model

import (
	"encoding/json"
	"fmt"
	"strings"
	"testing"
)

// A record's guest path decodes from a string or null and writes back the same.
func TestGuestPathJSON(t *testing.T) {
	var rec struct {
		A GuestPath `json:"a"`
		B GuestPath `json:"b"`
		C GuestPath `json:"c"`
	}
	if err := json.Unmarshal([]byte(`{"a":"/state/p/frames","b":null,"c":""}`), &rec); err != nil {
		t.Fatal(err)
	}
	if rec.A.UnsafeGuestPath() != "/state/p/frames" || rec.A.IsZero() || !rec.B.IsZero() || !rec.C.IsZero() {
		t.Fatalf("%+v", rec)
	}
	if out, err := json.Marshal(rec); err == nil {
		t.Fatalf("a guest path was encoded: %s", out)
	}
	if s := fmt.Sprintf("%v %+v %#v %s", rec, rec, rec, rec.A); strings.Contains(s, "/state") {
		t.Fatalf("a guest path was printed: %s", s)
	}
	if NewGuestPath("/state/p/frames") != rec.A || NewGuestPath("/state/p/other") == rec.A {
		t.Fatal("equal paths must compare equal, others not") // a session record read twice compares equal
	}
	type holder struct{ g GuestPath } // an unexported field: fmt cannot call String through it
	if s := fmt.Sprintf("%v %+v %#v", holder{rec.A}, holder{rec.A}, holder{rec.A}); strings.Contains(s, "/state") {
		t.Fatalf("a guest path was printed through an unexported field: %s", s)
	}
	if NewHostPath("/var/lib/frostline/").Path() != "/var/lib/frostline" {
		t.Fatal("host path not cleaned")
	}
	if err := json.Unmarshal([]byte(`{"a":7}`), &rec); err == nil {
		t.Fatal("a number decoded as a path")
	}
}
