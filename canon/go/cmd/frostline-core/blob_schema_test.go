package main

import (
	"encoding/json"
	"strings"
	"testing"

	"frostline/schema"
	"frostline/service"
)

// The generated _blob grammar (canon/stack/tools/verbs.json, operation _blob, impl go) decodes stat, put and get into an argument
// vector the handler reads as intended, and refuses what the handler would refuse.
func TestBlobSchemaArgvMatchesTheHandler(t *testing.T) {
	t.Parallel()
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	verbs, err := service.ManifestFromSchema(&cat)
	if err != nil {
		t.Fatal(err)
	}
	if v, ok := verbs.Lookup("_blob"); !ok || v.Impl != service.ImplGo || !v.Guard.Stdin {
		t.Fatalf("_blob manifest: %+v (found %v)", v, ok)
	}
	decode := service.NativeDecoders(&cat)["_blob"]
	if decode == nil {
		t.Fatal("no decoder for _blob")
	}
	sha := strings.Repeat("ab", 32)
	for _, tc := range []struct {
		args   string
		action string
		size   int64
		offset int64
	}{
		{`{"action":"stat","sha":"` + sha + `"}`, "stat", 0, 0},
		{`{"action":"get","sha":"` + sha + `"}`, "get", 0, 0},
		{`{"action":"put","sha":"` + sha + `","size":10,"offset":4}`, "put", 10, 4},
	} {
		args, err := decode(json.RawMessage(tc.args))
		if err != nil {
			t.Fatalf("%s: %v", tc.args, err)
		}
		req, err := parseBlobArgs(args.Argv())
		if err != nil || req.action != tc.action || req.digest.String() != sha || req.size != tc.size || req.offset != tc.offset {
			t.Fatalf("%s -> argv %q -> %+v %v", tc.args, args.Argv(), req, err)
		}
	}
	for _, bad := range []string{`{"action":"drop","sha":"` + sha + `"}`, `{"sha":"` + sha + `"}`, `{"action":"put","sha":"` + sha + `","size":"x"}`} {
		if args, err := decode(json.RawMessage(bad)); err == nil {
			if _, perr := parseBlobArgs(args.Argv()); perr == nil {
				t.Errorf("%s was accepted by both the grammar and the handler", bad)
			}
		}
	}
}
