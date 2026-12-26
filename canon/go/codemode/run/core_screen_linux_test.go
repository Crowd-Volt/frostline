//go:build linux

package run

import (
	"bytes"
	"encoding/base64"
	"math/rand/v2"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"

	"frostline/codemode/pictures"
	"frostline/codemode/runjson"
)

// test_broker_screen: account for the images Code Mode's look attaches, and never persist one.

func bkLookReplies(png func() string, scale bool) *fakeCaller {
	return &fakeCaller{reply: func(argv []string) jsonValue {
		reply := runjson.Object{"ok": true, "cmd": "look", "verdict": "ok"}
		if !scale {
			reply["state"], reply["w"], reply["h"] = "ready", 4, 4
		}
		if slices.Contains(argv, "--only") {
			reply["rows"], reply["gen"], reply["rows_total"] = []any{}, 1, 0
			return reply
		}
		reply["labels"] = []any{runjson.Object{"label": "Status", "x": 1, "y": 1}, runjson.Object{"label": "Details", "x": 2, "y": 2}}
		reply["labels_total"] = 2
		if slices.Contains(argv, "--inline-png") {
			reply["png_b64"] = png()
			if scale {
				reply["image_scale"] = 3
			}
		}
		return reply
	}}
}

func bkInline(t *testing.T, made [][]string) int {
	t.Helper()
	n := 0
	for _, argv := range made {
		if slices.Contains(argv, "--inline-png") {
			n++
		}
	}
	return n
}

func TestBkScopedRepeatedReadsAndImageExhaustionNeverPersistAPNG(t *testing.T) {
	root := t.TempDir()
	state := filepath.Join(root, "state")
	if err := os.Mkdir(state, 0o700); err != nil {
		t.Fatal(err)
	}
	prior := filepath.Join(root, "existing-look.png")
	if err := os.WriteFile(prior, []byte("preserve"), 0o600); err != nil {
		t.Fatal(err)
	}
	png := base64.StdEncoding.EncodeToString(append([]byte("\x89PNG\r\n\x1a\n"), make([]byte, 64)...))
	caller := bkLookReplies(func() string { return png }, false)
	token := runjson.Object{"scopes": []any{"drive"}, "devices": []any{"d2"}, "name": "screen", "hash": strings.Repeat("5", 64)}
	b, err := NewBroker(&BrokerOptions{Caller: caller, Token: token, RunID: "r-screen", Device: "d2", State: state, CaptureImages: true})
	if err != nil {
		t.Fatal(err)
	}
	for range 10 {
		for _, op := range []string{"rows", "look"} {
			if r := handled(t, b, `{"op": "`+op+`"}`); r["ok"] != true {
				t.Fatalf("%s: %s", op, runjson.Encode(r))
			}
		}
	}
	if n := bkInline(t, caller.made()); n != 0 {
		t.Fatalf("a plain read asked for %d pictures", n)
	}
	var attached []any
	for range 4 {
		r := handled(t, b, `{"op": "look", "args": {"image": true}}`)
		if r["ok"] != true {
			t.Fatalf("a look with a picture: %s", runjson.Encode(r))
		}
		attached = append(attached, r["image_attached"])
		if has(r, "image_reason") && r["image_reason"] != imagesSpent {
			t.Fatalf("image_reason %v", r["image_reason"])
		}
	}
	if !slices.Equal(attached, []any{true, true, true, false}) {
		t.Fatalf("attached %v", attached)
	}
	if r := handled(t, b, `{"op": "look"}`); r["ok"] != true {
		t.Fatalf("a look past the image budget: %s", runjson.Encode(r))
	}
	made := caller.made()
	if n := bkInline(t, made); n != 3 || len(made) != 25 {
		t.Fatalf("%d calls, %d with a picture", len(made), n)
	}
	for _, argv := range made {
		if !slices.Contains(argv, "--broker-frame") {
			t.Fatalf("a read without the broker frame: %q", argv)
		}
	}
	data, _ := os.ReadFile(prior) // #nosec G304 -- the test's own file
	if string(data) != "preserve" {
		t.Fatalf("the earlier look is %q", data)
	}
	if left, _ := os.ReadDir(state); len(left) != 0 {
		t.Fatalf("the run left %v in its state", left)
	}
}

func bkLook(t *testing.T, b *Broker, args string) runjson.Object {
	t.Helper()
	return handled(t, b, `{"op": "look", "args": `+args+`}`)
}

func bkImageData(t *testing.T, raw []byte) []byte {
	t.Helper()
	block, ok := runjson.DecodeObject(raw)
	if !ok {
		t.Fatalf("image block %s", raw)
	}
	data, err := base64.StdEncoding.DecodeString(runjson.Text(block["data"]))
	if err != nil {
		t.Fatal(err)
	}
	return data
}

func TestBkScaleReachesTheCoreAndANativeFrameIsAttachedWhole(t *testing.T) {
	// 3.5 MiB: over the 512 KiB of a 1x picture, and over 4 MiB once it is base64 in the core's reply.
	native := append([]byte("\x89PNG\r\n\x1a\n"), make([]byte, 7<<19)...)
	frame := native
	caller := bkLookReplies(func() string { return base64.StdEncoding.EncodeToString(frame) }, true)
	open := func(images bool) *Broker {
		b, err := NewBroker(&BrokerOptions{Caller: caller, RunID: "r-native", CaptureImages: images})
		if err != nil {
			t.Fatal(err)
		}
		return b
	}
	last := func() []string { made := caller.made(); return made[len(made)-1] }
	b := open(true)
	reply := bkLook(t, b, `{"image": true, "scale": "native"}`)
	if reply["ok"] != true || reply["image_attached"] != true || pyStr(reply["image_scale"]) != "3" {
		t.Fatalf("a native look: %s", runjson.Encode(reply))
	}
	if _, has := reply["png_b64"]; has {
		t.Fatal("the reply kept the inline picture")
	}
	if !slices.Contains(last(), "--scale=native") {
		t.Fatalf("the core was not asked for the native scale: %q", last())
	}
	if images := b.Outcome().Images; len(images) != 1 || !bytes.Equal(bkImageData(t, images[0]), native) {
		t.Fatal("the native frame was not attached whole")
	}
	if reasons := b.ImageReasons(); len(reasons) != 0 {
		t.Fatalf("reasons %v", reasons)
	}
	if r := bkLook(t, b, `{"image": true, "scale": 1}`); r["ok"] != true || !slices.Contains(last(), "--scale=1") {
		t.Fatalf("a 1x look: %s %q", runjson.Encode(r), last())
	}
	// A frame over what an image API takes is shrunk, and the run says so: it is no longer at the scale asked for.
	rgba := make([]byte, 1206*2622*4)
	_, _ = rand.NewChaCha8([32]byte{1}).Read(rgba) // noise: no compression shrinks it
	frame = pictures.EncodePNG(rgba, 1206, 2622, 1)
	if r := bkLook(t, open(true), `{"image": true, "scale": "native"}`); r["image_attached"] != true {
		t.Fatalf("a big native look: %s", runjson.Encode(r))
	}
	big := open(true)
	bkLook(t, big, `{"image": true, "scale": "native"}`)
	if reasons := big.ImageReasons(); len(reasons) != 1 || string(runjson.Encode(reasons[0])) != `{"index":1,"reason":"shrunk to 603x1311"}` {
		t.Fatalf("reasons %v", reasons)
	}
	// With no picture asked for, the core gets the scale and answers as the CLI does.
	bkLook(t, b, `{"scale": "native"}`)
	if !slices.Contains(last(), "--scale=native") || slices.Contains(last(), "--inline-png") {
		t.Fatalf("a look without a picture: %q", last())
	}
	// A run that cannot receive images takes no native frame.
	reply = bkLook(t, open(false), `{"image": true, "scale": "native"}`)
	if reply["image_attached"] != false || reply["image_reason"] != noImageChannel || slices.Contains(last(), "--scale=native") {
		t.Fatalf("a blind run: %s %q", runjson.Encode(reply), last())
	}
}
