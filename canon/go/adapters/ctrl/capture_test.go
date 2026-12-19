package ctrl

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"strings"
	"testing"
)

func TestCaptureChecksIdentityAndDigest(t *testing.T) {
	identity := Identity{Session: "session", Epoch: "a1", Generation: 2, Version: 2}
	data := []byte{1, 2, 3, 255}
	receipt := func(generation Generation, digest [sha256.Size]byte) []byte {
		return []byte(fmt.Sprintf(`{"width":1,"height":1,"format":"rgba8","bytes":4,
			"receipt":{"kind":"frostline.capture/1","device":"device","session":"session","epoch":"a1",
			"generation":%d,"request":5,"served":5,"lane":"presented","scale":0,"host_unix_ns":123,"host_mono_ns":456,"sha256":"%x"}}`,
			generation, digest))
	}
	digest := sha256.Sum256(data)
	stale := strings.Replace(string(receipt(2, digest)), `"served":5`, `"served":4`, 1)
	if _, err := decodeCapture(t.Context(), []byte(stale), bytes.NewReader(data), identity, "device", CaptureOptions{}); !errors.Is(err, ErrProtocol) {
		t.Fatalf("presented capture served before request: %v", err)
	}
	result, err := decodeCapture(t.Context(), receipt(2, digest), bytes.NewReader(data), identity, "device", CaptureOptions{})
	if err != nil {
		t.Fatal(err)
	}
	pixels, valid := result.Pixels.Value()
	if !valid {
		t.Fatal("missing checked pixels")
	}
	got, err := io.ReadAll(pixels.Reader())
	if err != nil || !bytes.Equal(got, data) || result.Receipt.CapturedAt.UnixNano() != 123 {
		t.Fatalf("pixels = %v, receipt = %+v, error = %v", got, result.Receipt, err)
	}
	if _, decodeErr := decodeCapture(t.Context(), receipt(3, digest), bytes.NewReader(data), identity, "device", CaptureOptions{}); !errors.Is(decodeErr, ErrStale) {
		t.Fatalf("wrong generation: %v", decodeErr)
	}
	if _, decodeErr := decodeCapture(t.Context(), receipt(2, [sha256.Size]byte{}), bytes.NewReader(data), identity, "device", CaptureOptions{}); decodeErr == nil {
		t.Fatal("accepted a bad digest")
	}
}

func TestAPresentedCaptureCarriesItsFramesRenderTimeOnlyInBounds(t *testing.T) {
	identity := Identity{Session: "session", Epoch: "a1", Generation: 2, Version: 2}
	data := []byte{1, 2, 3, 255}
	digest := sha256.Sum256(data)
	reply := func(media string) []byte {
		return []byte(fmt.Sprintf(`{"width":1,"height":1,"format":"rgba8","bytes":4,
			"receipt":{"kind":"frostline.capture/1","device":"device","session":"session","epoch":"a1",
			"generation":2,"request":5,"served":5,"lane":"presented","scale":0,"host_unix_ns":123,"host_mono_ns":456%s,"sha256":"%x"}}`,
			media, digest))
	}
	for _, c := range []struct {
		media string
		want  float64
		ok    bool
	}{{``, 0, true}, {`,"render_media":716.25`, 716.25, true}, {`,"render_media":-1`, 0, false}, {`,"render_media":4e9`, 0, false}} {
		got, err := decodeCapture(t.Context(), reply(c.media), bytes.NewReader(data), identity, "device", CaptureOptions{})
		if c.ok != (err == nil) || (err == nil && got.Receipt.RenderMedia != c.want) || (err != nil && !errors.Is(err, ErrProtocol)) {
			t.Fatalf("%q: %+v, %v", c.media, got.Receipt, err)
		}
	}
}

// SEC-3460 F3: a render time belongs to the presented lane's frame; a native capture is taken on another clock, so a native
// reply that says one is not believed.
func TestANativeCaptureThatSaysARenderTimeIsRefused(t *testing.T) {
	identity := Identity{Session: "session", Epoch: "a1", Generation: 2, Version: 2}
	data := []byte{3, 2, 1, 255}
	digest := sha256.Sum256(data)
	for _, c := range []struct {
		media string
		ok    bool
	}{{``, true}, {`,"render_media":1`, false}} {
		raw := []byte(fmt.Sprintf(`{"width":1,"height":1,"format":"bgra8","bytes":4,
			"receipt":{"kind":"frostline.capture/1","device":"device","session":"session","epoch":"a1",
			"generation":2,"request":7,"served":7,"lane":"native","scale":3,"host_unix_ns":123,"host_mono_ns":456%s,"sha256":"%x"}}`,
			c.media, digest))
		_, err := decodeCapture(t.Context(), raw, bytes.NewReader(data), identity, "device", CaptureOptions{Native: true, Scale: 3})
		if c.ok != (err == nil) || (err != nil && !errors.Is(err, ErrProtocol)) {
			t.Fatalf("%q: %v", c.media, err)
		}
	}
}

func TestCaptureStubDoesNotClaimAnArtifact(t *testing.T) {
	for _, raw := range []json.RawMessage{nil, []byte("{}")} {
		if _, err := decodeCapture(t.Context(), raw, nil, Identity{}, "device", CaptureOptions{}); !errors.Is(err, ErrProtocol) {
			t.Fatalf("invalid reply: %v", err)
		}
	}
	if _, err := CaptureFrame(t.Context(), nil, Identity{}, "device", CaptureOptions{TimeoutMS: 100}); !errors.Is(err, ErrCaptureUnavailable) {
		t.Fatalf("unwired capture: %v", err)
	}
}

func TestNativeCaptureAcceptsTheResidentNonceWidth(t *testing.T) {
	identity := Identity{Session: "session", Epoch: "a1", Generation: 2, Version: 2}
	data := []byte{3, 2, 1, 255}
	digest := sha256.Sum256(data)
	for _, tc := range []struct {
		nonce  uint64
		served uint64
		valid  bool
	}{
		{nonce: 1<<53 - 1, served: 1<<53 - 1, valid: true},
		{nonce: 5, served: 6, valid: false},
		{nonce: 1 << 53, valid: false},
		{nonce: 0, valid: false},
	} {
		raw := []byte(fmt.Sprintf(`{"width":1,"height":1,"format":"bgra8","bytes":4,
			"receipt":{"kind":"frostline.capture/1","device":"device","session":"session","epoch":"a1",
			"generation":2,"request":%d,"served":%d,"lane":"native","scale":3,"host_unix_ns":123,"host_mono_ns":456,"sha256":"%x"}}`,
			tc.nonce, tc.served, digest))
		if _, err := decodeCapture(t.Context(), raw, bytes.NewReader(data), identity, "device", CaptureOptions{Native: true, Scale: 3}); (err == nil) != tc.valid {
			t.Fatalf("nonce %d: %v", tc.nonce, err)
		}
	}
}

// A native capture's receipt repeats the scale asked for, 0 (the app's own) included: `screenshot --native` with no
// --scale failed as an invalid frame on a device (djtest, 11-28) because 0 was refused here.
func TestNativeCaptureReceiptRepeatsTheRequestedScale(t *testing.T) {
	identity := Identity{Session: "session", Epoch: "a1", Generation: 2, Version: 2}
	data := []byte{3, 2, 1, 255}
	digest := sha256.Sum256(data)
	for _, tc := range []struct {
		asked, answered uint8
		valid           bool
	}{{asked: 0, answered: 0, valid: true}, {asked: 2, answered: 2, valid: true}, {asked: 0, answered: 3}, {asked: 3, answered: 0}, {asked: 2, answered: 3}} {
		raw := []byte(fmt.Sprintf(`{"width":1,"height":1,"format":"bgra8","bytes":4,
			"receipt":{"kind":"frostline.capture/1","device":"device","session":"session","epoch":"a1",
			"generation":2,"request":7,"served":7,"lane":"native","scale":%d,"host_unix_ns":123,"host_mono_ns":456,"sha256":"%x"}}`,
			tc.answered, digest))
		_, err := decodeCapture(t.Context(), raw, bytes.NewReader(data), identity, "device", CaptureOptions{Native: true, Scale: tc.asked})
		if (err == nil) != tc.valid {
			t.Errorf("asked %d, answered %d: %v", tc.asked, tc.answered, err)
		}
	}
}

// A held capture says so on the wire, and only then; it never goes with the native lane.
func TestCaptureAsksForTheStandingFrameOnlyWhenHeld(t *testing.T) {
	identity := Identity{Session: "session", Epoch: "a1", Generation: 2, Version: 2}
	sent := []string{}
	exchange := func(_ context.Context, _ string, params json.RawMessage) (json.RawMessage, io.ReadCloser, error) {
		sent = append(sent, string(params))
		return nil, nil, io.ErrUnexpectedEOF
	}
	for _, held := range []bool{false, true} {
		if _, err := CaptureFrame(t.Context(), exchange, identity, "device", CaptureOptions{TimeoutMS: 100, Held: held}); !errors.Is(err, io.ErrUnexpectedEOF) {
			t.Fatal(err)
		}
	}
	if len(sent) != 2 || strings.Contains(sent[0], "held") || !strings.Contains(sent[1], `"held":true`) {
		t.Fatalf("params: %v", sent)
	}
	if _, err := CaptureFrame(t.Context(), exchange, identity, "device", CaptureOptions{TimeoutMS: 100, Held: true, Native: true}); !errors.Is(err, ErrProtocol) || len(sent) != 2 {
		t.Fatalf("a held native capture: %v, %d calls", err, len(sent))
	}
}
