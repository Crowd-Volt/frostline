package main

import (
	"encoding/json"
	"fmt"
	"strings"
	"testing"

	"frostline/api/wire"
)

// canonical is a document with its keys in one order.
func canonical(t *testing.T, doc string) string {
	t.Helper()
	var v any
	must(t, json.Unmarshal([]byte(doc), &v))
	return jsonArg(t, v)
}

// Root ruling on REVIEW-1746 N7 (probe C): the pages of one list are one snapshot. A device that starts, and a record
// that changes, between two pages are neither missed, doubled nor mixed in; a snapshot the core no longer holds says so.
func TestSessionListIsOneSnapshot(t *testing.T) {
	store := testOwners(t)
	h := sessionVerb(store, t.TempDir(), nil).Handle
	want := map[string]string{}
	for i := range 8 {
		key := fmt.Sprint("m", i)
		want[key] = fmt.Sprintf(`{"id":"s%d","state":"booting","pad":%q}`, i, strings.Repeat("x", 200<<10))
		seedSession(t, store, key, []byte(want[key]))
	}
	got, after, pages := map[string]string{}, "", 0
	for {
		args := map[string]string{"action": "list"}
		if after != "" {
			args["device"] = after
		}
		out, res := sessionCall(t, h, serviceUser, jsonArg(t, args))
		if out.Code != 0 || len(out.Result) >= wire.MaxFrame-4096 {
			t.Fatalf("page %d: %+v, %d bytes", pages, out.Err, len(out.Result))
		}
		var page map[string]json.RawMessage
		must(t, json.Unmarshal(res["sessions"], &page))
		for key, doc := range page {
			if _, twice := got[key]; twice {
				t.Fatal("listed twice:", key)
			}
			got[key] = canonical(t, string(doc))
		}
		if pages == 0 {
			seedSession(t, store, "a-new", []byte(`{"id":"new","state":"launching"}`))
			if _, _, err := store.MergeSession(t.Context(), "m7", []byte(`{"id":"s7","state":"ended"}`), []string{"state"}, nil); err != nil {
				t.Fatal(err)
			}
		}
		pages++
		if res["next"] == nil {
			break
		}
		must(t, json.Unmarshal(res["next"], &after))
	}
	for key := range want {
		want[key] = canonical(t, want[key])
	}
	if pages < 3 || jsonArg(t, got) != jsonArg(t, want) {
		t.Fatalf("%d pages, %d records; a-new %v", pages, len(got), got["a-new"] != "")
	}
	// the last page released the snapshot, and an unknown one is an answer the client starts over on
	for _, cursor := range []string{after, "no-such-snapshot"} {
		out, res := sessionCall(t, h, serviceUser, jsonArg(t, map[string]string{"action": "list", "device": cursor}))
		if out.Code != 0 || string(res["expired"]) != "true" || res["sessions"] != nil {
			t.Fatalf("cursor %q: %+v %s", cursor, out.Err, out.Result)
		}
	}
}
