package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"testing"

	"frostline/api/wire"
	"frostline/service"
)

// Canary 5af290ea9: every native look failed as "evidence-unavailable" with nothing to say which step of the read failed. The
// catch-all now names the step, so one failed read on an installed kit says where.
func TestEvidenceUnavailableNamesTheStepThatFailed(t *testing.T) {
	t.Parallel()
	failed := fmt.Errorf("read resident tree: %w", fmt.Errorf("validate resident tree: %w", errors.New("tree too large")))
	out := captureFailure("", failed)
	if out.Err == nil || out.Err.Code != wire.CodeEvidenceUnavailable || out.Code != 21 {
		t.Fatalf("got %+v, want evidence-unavailable exit 21", out)
	}
	var fields service.FailureDetail
	if err := json.Unmarshal(out.Err.Data, &fields); err != nil {
		t.Fatal(err)
	}
	if fields.Error != "evidence-unavailable" || fields.Why != "read resident tree: validate resident tree: tree too large" {
		t.Errorf("fields %+v", fields)
	}
	if out.Err.Message != "the resident could not supply checked evidence" {
		t.Errorf("the message changed: %q", out.Err.Message)
	}
}

func TestEvidenceWhyIsPrintableAndShort(t *testing.T) {
	t.Parallel()
	hostile := errors.New("capture: \x1b[31mred\u202e\nbell\a " + strings.Repeat("x", 500))
	why := evidenceWhy(hostile)
	if len(why) > evidenceWhyMax {
		t.Errorf("%d bytes, want at most %d", len(why), evidenceWhyMax)
	}
	for _, r := range why {
		if r < ' ' || r > '~' {
			t.Fatalf("unprintable %q in %q", r, why)
		}
	}
	if evidenceWhy(nil) != "" {
		t.Error("a nil error has no step")
	}
}

func TestEvidenceUnavailableReplyCarriesWhy(t *testing.T) {
	t.Parallel()
	out := captureFailure("", fmt.Errorf("pin host state: %w", errors.New("permission denied")))
	for _, mode := range []struct {
		name   string
		output wire.OutputMode
		want   string
	}{
		{"json", wire.OutputJSON, `"why":"pin host state: permission denied"`},
		{"human", wire.OutputHuman, "  Why:   pin host state: permission denied"},
	} {
		var stdout, stderr bytes.Buffer
		call := &service.Request{Verb: wire.VerbName("look"), Reply: wire.ReplyText, Output: mode.output, Stdout: &stdout, Stderr: &stderr}
		renderObservationFailure(call, out)
		if got := stdout.String() + stderr.String(); !strings.Contains(got, mode.want) {
			t.Errorf("%s: %q lacks %q", mode.name, got, mode.want)
		}
	}
}
