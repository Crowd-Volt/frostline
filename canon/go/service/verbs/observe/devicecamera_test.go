package observeverbs

import (
	"bytes"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"hash/crc32"
	"image"
	"image/color"
	"image/png"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"frostline/ports"
)

const cameraOK = `{"status":"ok","mode":"on","code":true,"code_drawn":true,"streams":1,"discoveries":2,"delivered":90,` +
	`"with_code":9,"photos":1}`

// cameraRig is a rig whose call carries a picture file, as the front sends --image.
func cameraRig(t *testing.T, device *fakeDevice, body []byte) (*netRig, string) {
	t.Helper()
	rig := newRig(device)
	path := filepath.Join(t.TempDir(), "picture")
	if err := os.WriteFile(path, body, 0o600); err != nil {
		t.Fatal(err)
	}
	file, err := os.Open(path) //nolint:gosec // a test folder
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = file.Close() })
	rig.input = file
	return rig, path
}

func pngOf(t *testing.T, w, h int) []byte {
	t.Helper()
	img := image.NewGray(image.Rect(0, 0, w, h))
	img.Set(0, 0, color.White)
	var b bytes.Buffer
	if err := png.Encode(&b, img); err != nil {
		t.Fatal(err)
	}
	return b.Bytes()
}

func TestCameraSetSendsTheCodeInHexAndNoPicture(t *testing.T) {
	t.Parallel()
	device := toolDevice(map[string]string{"sensor-camera": cameraOK})
	text := "https://example.com/t/42 ünïcode"
	got := newRig(device).serve(t, "device camera", `{"change":"set","code":"`+text+`"}`)
	if !got.flag("ok") || got.str("change") != "set" || got.str("mode") != "on" || !got.flag("code") || !got.flag("code_drawn") {
		t.Fatalf("answer %s", got.stdout)
	}
	var counts map[string]int64
	if err := json.Unmarshal(got.body["app"], &counts); err != nil || counts["delivered"] != 90 || counts["with_code"] != 9 || len(counts) != 5 {
		t.Fatalf("app %s", got.body["app"])
	}
	if want := "sensor-camera set " + hex.EncodeToString([]byte(text)) + " -"; len(device.asked) != 1 || device.asked[0] != want {
		t.Fatalf("asked %q, want %q", device.asked, want)
	}
	if len(device.mediaSent) != 0 {
		t.Fatalf("sent %q", device.mediaSent)
	}
}

func TestCameraSetSendsThePictureThroughTheInbox(t *testing.T) {
	t.Parallel()
	device := toolDevice(map[string]string{"sensor-camera": strings.Replace(cameraOK, `"code":true`, `"picture":[640,480],"code":false`, 1)})
	body := pngOf(t, 64, 48)
	rig, path := cameraRig(t, device, body)
	got := rig.serve(t, "device camera", `{"change":"set","image":"`+path+`"}`)
	if !got.flag("ok") || string(got.body["picture"]) != "[640,480]" || got.flag("code") {
		t.Fatalf("answer %s", got.stdout)
	}
	if len(device.asked) != 1 || device.asked[0] != "sensor-camera set - 01.png" || len(device.mediaSent) != 1 ||
		device.mediaSent[0] != "png:"+string(body) {
		t.Fatalf("asked %q sent %d", device.asked, len(device.mediaSent))
	}
}

// A video goes the picture's way, under its own ending, by its bytes and not its name; the reply says how long it is.
func TestCameraSetSendsAVideo(t *testing.T) {
	t.Parallel()
	for ext, body := range map[string]string{
		"mp4": "\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomiso2", "mov": "\x00\x00\x00\x14ftypqt  \x00\x00\x02\x00qt  ",
	} {
		device := toolDevice(map[string]string{"sensor-camera": strings.Replace(cameraOK, `"code":true`, `"picture":[1080,1920],"video_ms":2000,"code":false`, 1)})
		rig, path := cameraRig(t, device, []byte(body))
		got := rig.serve(t, "device camera", `{"change":"set","image":"`+path+`"}`)
		if !got.flag("ok") || string(got.body["video_ms"]) != "2000" || string(got.body["picture"]) != "[1080,1920]" {
			t.Fatalf("%s: answer %s", ext, got.stdout)
		}
		if len(device.asked) != 1 || device.asked[0] != "sensor-camera set - 01."+ext || len(device.mediaSent) != 1 || device.mediaSent[0] != ext+":"+body {
			t.Fatalf("%s: asked %q sent %d", ext, device.asked, len(device.mediaSent))
		}
	}
	device := toolDevice(map[string]string{"sensor-camera": strings.Replace(cameraOK, `"mode":"on"`, `"mode":"off","refused":"video-unreadable"`, 1)})
	rig, path := cameraRig(t, device, []byte("\x00\x00\x00\x18ftypisom no video"))
	if got := rig.serve(t, "device camera", `{"change":"set","image":"`+path+`"}`); got.flag("ok") || got.str("error") != "usage" ||
		!strings.Contains(got.str("message"), "could not play the video") {
		t.Fatalf("unreadable: %s", got.stdout)
	}
}

func TestCameraOffAndStatusSendTheWordAlone(t *testing.T) {
	t.Parallel()
	for _, change := range []string{"off", "status"} {
		device := toolDevice(map[string]string{"sensor-camera": strings.Replace(cameraOK, `"mode":"on"`, `"mode":"off"`, 1)})
		got := newRig(device).serve(t, "device camera", `{"change":"`+change+`"}`)
		if !got.flag("ok") || got.str("mode") != "off" || len(device.asked) != 1 || device.asked[0] != "sensor-camera "+change {
			t.Fatalf("%s: %s asked %q", change, got.stdout, device.asked)
		}
	}
}

func TestCameraRefusesBadArgumentsBeforeAsking(t *testing.T) {
	t.Parallel()
	long := strings.Repeat("x", cameraCodeMax+1)
	for _, args := range []string{
		`{}`,
		`{"change":"on"}`,
		`{"change":"off","code":"x"}`,
		`{"change":"status","image":"/tmp/x.png"}`,
		`{"change":"set","code":""}`,
		`{"change":"set","code":"` + long + `"}`,
		`{"change":"set","code":"a\u0000b"}`,
		`{"change":"set","image":"/tmp/x.png"}`, // named, not sent
	} {
		device := toolDevice(map[string]string{"sensor-camera": cameraOK})
		got := newRig(device).serve(t, "device camera", args)
		if got.flag("ok") || got.str("error") != "usage" || len(device.asked) != 0 {
			t.Errorf("%.80s: %s asked %q", args, got.stdout, device.asked)
		}
	}
}

func TestCameraRefusesPicturesItCannotVouchFor(t *testing.T) {
	t.Parallel()
	gif := []byte("GIF89a\x01\x00\x01\x00\x00\x00\x00;")
	broken := append([]byte("\x89PNG\r\n\x1a\n"), make([]byte, 64)...)
	// a PNG header claiming 10000 x 10000 pixels: refused from its header, before anything decodes it
	huge := pngOf(t, 1, 1)
	huge[16], huge[17], huge[18], huge[19] = 0, 0, 0x27, 0x10
	huge[20], huge[21], huge[22], huge[23] = 0, 0, 0x27, 0x10
	binary.BigEndian.PutUint32(huge[29:33], crc32.ChecksumIEEE(huge[12:29])) // the header chunk's checksum, so only its size is wrong
	for name, body := range map[string][]byte{"gif": gif, "text": []byte("hello"), "broken": broken, "empty": {}, "huge": huge} {
		device := toolDevice(map[string]string{"sensor-camera": cameraOK})
		rig, path := cameraRig(t, device, body)
		got := rig.serve(t, "device camera", `{"change":"set","image":"`+path+`"}`)
		if got.flag("ok") || got.str("error") != "usage" || len(device.asked) != 0 || len(device.mediaSent) != 0 {
			t.Errorf("%s: %s asked %q", name, got.stdout, device.asked)
		}
	}
}

func TestCameraSaysWhyTheAppHasNoCamera(t *testing.T) {
	t.Parallel()
	for _, tc := range []struct{ answer, code, says string }{
		{`{"status":"ok","off":"apple-app"}`, "unsupported", "Apple's own apps"},
		{`{"status":"ok","off":"no-capture"}`, "unsupported", "has not loaded AVFoundation's capture classes"},
		{`{"status":"ok","off":"layout"}`, "unsupported", "not the one the device's camera was built for"},
		{`{"status":"ok","off":"no-library"}`, "unsupported", "The app's observer has no camera."},
		{`{"status":"ok","off":"<script>"}`, "unsupported", "The app's observer has no camera."},
		{`{"status":"ok","mode":"filming"}`, "unsupported", "The app's observer has no camera."},
		{`{"status":"unknown-verb"}`, "unsupported", "did not run device camera"},
		{`{"status":"ok","mode":"on","refused":"picture-unreadable"}`, "usage", "could not decode the picture"},
		{`{"status":"ok","mode":"on","refused":"picture-file"}`, "device-failed", "could not read the picture"},
		{`{"status":"ok","mode":"on","refused":"<script>"}`, "device-failed", "did not take the change"},
	} {
		got := newRig(toolDevice(map[string]string{"sensor-camera": tc.answer})).serve(t, "device camera", `{"change":"status"}`)
		if got.flag("ok") || got.str("error") != tc.code || !strings.Contains(got.str("message"), tc.says) {
			t.Errorf("%s: %s", tc.answer, got.stdout)
		}
	}
}

func TestCameraSaysWhyThePictureWasNotWritten(t *testing.T) {
	t.Parallel()
	for _, tc := range []struct {
		err        error
		code, says string
	}{
		{ports.ErrMediaBusy, "busy", "take as many bytes as the core allows"},
		{ports.ErrMediaNoRoom, "full", "no room for the picture"},
		{ports.ErrMediaInboxHeld, "device-failed", "holds the camera inbox"},
	} {
		device := toolDevice(map[string]string{"sensor-camera": cameraOK})
		device.mediaErr = tc.err
		rig, path := cameraRig(t, device, pngOf(t, 4, 4))
		got := rig.serve(t, "device camera", `{"change":"set","image":"`+path+`"}`)
		if got.flag("ok") || got.str("error") != tc.code || !strings.Contains(got.str("message"), tc.says) {
			t.Errorf("%v: %s", tc.err, got.stdout)
		}
	}
}

func TestCameraTakesOnlyWhatItKnowsFromTheApp(t *testing.T) {
	t.Parallel()
	answer := `{"status":"ok","mode":"on","picture":[0,99999999],"delivered":-5,"photos":2,"<extra>":1}`
	got := newRig(toolDevice(map[string]string{"sensor-camera": answer})).serve(t, "device camera", `{"change":"status"}`)
	var counts map[string]int64
	if !got.flag("ok") || got.body["picture"] != nil || json.Unmarshal(got.body["app"], &counts) != nil || counts["delivered"] != 0 ||
		counts["photos"] != 2 || len(counts) != 5 || strings.Contains(got.stdout, "extra") {
		t.Fatalf("answer %s", got.stdout)
	}
}
