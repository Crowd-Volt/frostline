//go:build linux

package run

import (
	"bytes"
	"compress/flate"
	"encoding/base64"
	"testing"

	"frostline/codemode/pictures"
	"frostline/codemode/runjson"
)

// test_broker_deferred_input: Code Mode after an input the server settles in the background (W2-input review of #1810).

// packedFrame is a presented frame as the core sends it (observeverbs.PresentedFrame): raw deflate in base64.
func packedFrame(raw []byte) string {
	var out bytes.Buffer
	writer, _ := flate.NewWriter(&out, flate.BestSpeed) //nolint:errcheck // a valid level
	_, _ = writer.Write(raw)
	_ = writer.Close()
	return base64.StdEncoding.EncodeToString(out.Bytes())
}

// bkFrame is a look's reply carrying a presented 2x2 frame and the earlier input the server reports.
func bkFrame(previous any) runjson.Object {
	reply := runjson.Object{"ok": true, "w": 2, "h": 2, "_look_session": "s1", "_presented": packedFrame(make([]byte, 16))}
	if previous != nil {
		reply["previous_input"] = previous
	}
	return reply
}

// bkVerdict is the action a look reads after an action noted as after, with the earlier input previous: "unchanged", true or
// false (Broker._look_reply's after_action). Perceive says it only through the picture it earns, so the look is read twice:
// with no earlier frame (only "unchanged" earns one) and over the same frame (any action earns one).
func bkVerdict(t *testing.T, after pictures.Action, previous any) any {
	t.Helper()
	earned := func(last bool) bool {
		b := newTestBroker(t, &fakeCaller{reply: func([]string) jsonValue { return nil }}, nil)
		b.opts.CaptureImages = true
		if last {
			b.lastPresent = pictures.TakePresented(bkFrame(nil))
		}
		b.afterAction = after
		result := bkFrame(previous)
		if issue := b.lookReply(result, runjson.Object{}); issue != "" {
			t.Fatal(issue)
		}
		if b.afterAction != pictures.NoAction {
			t.Fatal("the verdict is spent once a look has read it")
		}
		return result["image_reason"] == "unchanged-after-action"
	}
	switch fresh, same := earned(false), earned(true); {
	case fresh && same:
		return "unchanged"
	case same:
		return true
	case !fresh:
		return false
	}
	t.Fatal("a picture with no earlier frame but none over the same frame")
	return nil
}

func TestBkTheLookAfterADeferredInputSaysTheScreenDidNotMove(t *testing.T) {
	moved := runjson.Object{"cmd": "tap", "effect": runjson.Object{"screen_changed": false}}
	if got := bkVerdict(t, pictures.AfterAction, moved); got != "unchanged" {
		t.Fatalf("verdict %v", got)
	}
}

func TestBkAMovedScreenOrNoEarlierInputChangesNothing(t *testing.T) {
	for _, tc := range []struct {
		previous any
		want     any
		after    pictures.Action
	}{
		{runjson.Object{"effect": runjson.Object{"screen_changed": true}}, true, pictures.AfterAction},
		{nil, true, pictures.AfterAction},
		{runjson.Object{"effect": runjson.Object{"screen_changed": false}}, false, pictures.NoAction},
	} {
		if got := bkVerdict(t, tc.after, tc.previous); got != tc.want {
			t.Errorf("after %v, previous %v: verdict %v, want %v", tc.after, tc.previous, got, tc.want)
		}
	}
}

func TestBkADeferredActionIsNotAnUnsettledOneInTheTrace(t *testing.T) {
	caller := &fakeCaller{reply: func([]string) jsonValue {
		return runjson.Object{"ok": true, "cmd": "key", "settled": false, "settle_note": "settling in the background: ..."}
	}}
	b, err := NewBroker(&BrokerOptions{Caller: caller, RunID: "r-deferred", Device: "d1"})
	if err != nil {
		t.Fatal(err)
	}
	handled(t, b, `{"op": "key", "args": {"name": "return"}}`)
	trace := b.Outcome().Trace
	row, _ := runjson.DecodeObject(trace[len(trace)-1])
	if settled, has := row["settled"]; !has || settled != nil || row["ok"] != true {
		t.Fatalf("trace row %s", trace[len(trace)-1])
	}
}
