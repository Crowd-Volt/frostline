package lifecycleverbs

import (
	"bytes"
	"encoding/json"
	"strings"
	"testing"
	"time"

	"frostline/api/wire"
	"frostline/schema"
	"frostline/service"
)

func claimArgs(t *testing.T, raw string) service.Args {
	t.Helper()
	cat, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	args, err := service.NativeDecoders(&cat)["device claim"](json.RawMessage(raw))
	if err != nil {
		t.Fatal(err)
	}
	return args
}

// The core runs as one account, so every device is that account's: a claim changes nothing and says so.
func TestAClaimNeedsNothingOnABoxWithOneAccount(t *testing.T) {
	var out bytes.Buffer
	h := &Claim{Reads: Reads{Now: func() time.Time { return time.Unix(1100, 0) }}}
	reply, err := h.Handle(t.Context(), &service.Request{Stdout: &out, Output: wire.OutputJSON, Args: claimArgs(t, `{"session":"s1"}`)})
	if err != nil || reply.Err != nil || !strings.Contains(out.String(), `"ok":true`) || !strings.Contains(out.String(), "a-s1") {
		t.Fatalf("%v %v %s", err, reply.Err, out.String())
	}
	if _, err := h.Handle(t.Context(), &service.Request{Stdout: &out, Output: wire.OutputJSON, Args: claimArgs(t, `{"session":"bad session!"}`)}); err == nil {
		t.Fatal("a session id the device name rules refuse was accepted")
	}
	if _, err := h.Handle(t.Context(), &service.Request{Stdout: &out, Output: wire.OutputJSON, Device: "other", Args: claimArgs(t, `{"session":"s1"}`)}); err == nil {
		t.Fatal("a claim for a device that is not the session's own was accepted")
	}
}
