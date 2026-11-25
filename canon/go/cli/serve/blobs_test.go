package serve

import (
	"encoding/json"
	"errors"
	"testing"

	"frostline/api/https"
	"frostline/api/wire"
)

// The core's state answer is checked like the client checks serve's headers: a known state, 0 <= offset <= size,
// absent empty, partial short, committed whole.
func TestBlobStateAnswerIsChecked(t *testing.T) {
	for _, tc := range []struct {
		result string
		want   https.BlobState
		ok     bool
	}{
		{`{"state":"absent","offset":0,"size":0}`, https.BlobState{}, true},
		{`{"state":"partial","offset":3,"size":9}`, https.BlobState{Offset: 3, Size: 9}, true},
		{`{"state":"partial","offset":0,"size":9}`, https.BlobState{Size: 9}, true},
		{`{"state":"committed","offset":9,"size":9}`, https.BlobState{Offset: 9, Size: 9, Committed: true}, true},
		{`{"state":"committed","offset":0,"size":0}`, https.BlobState{Committed: true}, true},
		{`{"state":"absent","offset":1,"size":1}`, https.BlobState{}, false},
		{`{"state":"partial","offset":9,"size":9}`, https.BlobState{}, false},
		{`{"state":"committed","offset":3,"size":9}`, https.BlobState{}, false},
		{`{"state":"partial","offset":-1,"size":9}`, https.BlobState{}, false},
		{`{"state":"partial","offset":1,"size":5000000000}`, https.BlobState{}, false},
		{`{"state":"held","offset":0,"size":0}`, https.BlobState{}, false},
		{`not json`, https.BlobState{}, false},
	} {
		st, err := blobState(wire.Exit{Result: json.RawMessage(tc.result)})
		if tc.ok != (err == nil) || (tc.ok && st != tc.want) {
			t.Errorf("%s: %+v %v", tc.result, st, err)
		}
		if err != nil && !errors.Is(err, ErrCore) {
			t.Errorf("%s: not ErrCore: %v", tc.result, err)
		}
	}
}

// A refusal with a known data.blob keeps its kind; anything else (an authorization refusal of the call itself, an unknown
// kind, no error object) is a core failure that serve logs and answers as unavailable.
func TestBlobRefusalMapping(t *testing.T) {
	var refused *https.BlobError
	err := blobRefusal(&wire.Exit{Code: 2, Error: &wire.Error{Code: wire.CodeDenied, Message: "full", Data: json.RawMessage(`{"blob":"space"}`)}}, "")
	if !errors.As(err, &refused) || refused.Refusal != wire.BlobSpace || refused.Message != "full" {
		t.Fatalf("space: %v", err)
	}
	if err = blobRefusal(&wire.Exit{Code: 2, Error: &wire.Error{Code: wire.CodeUsage, Data: json.RawMessage(`{"blob":"mismatch"}`)}}, ""); !errors.Is(err, https.ErrDigestMismatch) {
		t.Fatalf("mismatch: %v", err)
	}
	// The core refused the call itself (authorization): scope, so serve answers 403 and the client does not retry it.
	if err = blobRefusal(&wire.Exit{Code: 2, Error: &wire.Error{Code: wire.CodeDenied, Message: "not a member"}}, ""); !errors.Is(err, https.ErrScope) || errors.As(err, &refused) {
		t.Fatalf("authz refusal: %v", err)
	}
	for _, exit := range []wire.Exit{
		{Code: 2, Error: &wire.Error{Code: wire.CodeUsage, Data: json.RawMessage(`{"blob":"other"}`)}},
		{Code: 2, Error: &wire.Error{Code: wire.CodeUsage, Data: json.RawMessage(`[1]`)}},
		{Code: 1},
	} {
		if err = blobRefusal(&exit, "stderr"); !errors.Is(err, ErrCore) || errors.As(err, &refused) {
			t.Errorf("%+v: %v", exit, err)
		}
	}
}
