package observeverbs

import (
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"frostline/ports"
)

// mediaRig is a rig whose call carries these files, in order, as the front sends a list of in-file arguments.
func mediaRig(t *testing.T, device *fakeDevice, bodies ...string) (*netRig, string) {
	t.Helper()
	rig := newRig(device)
	names := make([]string, 0, len(bodies))
	for i, body := range bodies {
		path := filepath.Join(t.TempDir(), "f")
		if err := os.WriteFile(path, []byte(body), 0o600); err != nil {
			t.Fatal(err)
		}
		file, err := os.Open(path) //nolint:gosec // a test folder
		if err != nil {
			t.Fatal(err)
		}
		t.Cleanup(func() { _ = file.Close() })
		if i == 0 {
			rig.input = file
		} else {
			rig.inputs = append(rig.inputs, file)
		}
		names = append(names, path)
	}
	raw, _ := json.Marshal(names)
	return rig, `{"change":"add","files":` + string(raw) + `}`
}

const (
	jpegBody = "\xFF\xD8\xFF\xE0 a photo"
	movBody  = "\x00\x00\x00\x14ftypqt  \x00\x00 a clip"
	cardBody = "\xEF\xBB\xBF\r\nbegin:vcard\r\nFN:Ada\r\nEND:VCARD\r\n"
)

// Each file goes to the device with the type its bytes say, whatever its name, and the reply counts what went in.
func TestMediaAddSendsEachFileWithTheTypeItsBytesSay(t *testing.T) {
	t.Parallel()
	device := toolDevice(nil)
	device.media = ports.MediaState{Outcome: "done", Photos: -1}
	rig, args := mediaRig(t, device, jpegBody, movBody, cardBody, "\x89PNG\r\n\x1a\nimage", "\x00\x00\x00\x18ftypheic\x00\x00")
	got := rig.serve(t, "device media", args)
	want := []string{"jpg:" + jpegBody, "mov:" + movBody, "vcf:" + cardBody, "png:\x89PNG\r\n\x1a\nimage", "heic:\x00\x00\x00\x18ftypheic\x00\x00"}
	if !got.flag("ok") || strings.Join(device.mediaSent, "|") != strings.Join(want, "|") ||
		!strings.Contains(got.stdout, `"photos":3`) || !strings.Contains(got.stdout, `"videos":1`) || !strings.Contains(got.stdout, `"contacts":1`) {
		t.Fatalf("%s sent %q", got.stdout, device.mediaSent)
	}
	if strings.Contains(got.stdout, "a photo") || strings.Contains(got.stdout, "Ada") {
		t.Fatalf("the reply repeats the files: %s", got.stdout)
	}
}

// A file of another type, too many files, or a call whose files did not come is refused before anything is sent.
func TestMediaAddRefusesWhatThePhotoLibraryWouldNotTakeBeforeSendingAnything(t *testing.T) {
	t.Parallel()
	for name, bodies := range map[string][]string{
		"text":       {jpegBody, "just text"},
		"empty":      {""},
		"avif":       {"\x00\x00\x00\x1cftypavif\x00\x00"},
		"pdf":        {"%PDF-1.7"},
		"thirteen":   strings.Split(strings.Repeat(jpegBody+"|", 13)[:13*len(jpegBody)+12], "|"),
		"no-files":   {},
		"bare-vcard": {"BEGIN:VCAR"},
	} {
		device := toolDevice(nil)
		device.media = ports.MediaState{Outcome: "done", Photos: -1}
		rig, args := mediaRig(t, device, bodies...)
		if got := rig.serve(t, "device media", args); got.flag("ok") || got.str("error") != "usage" || len(device.mediaSent) != 0 {
			t.Errorf("%s: %s (sent %d)", name, got.stdout, len(device.mediaSent))
		}
	}
	device := toolDevice(nil)
	rig, args := mediaRig(t, device, jpegBody, jpegBody)
	rig.inputs = nil // the front named two files and sent one
	if got := rig.serve(t, "device media", args); got.str("error") != "usage" || len(device.mediaSent) != 0 {
		t.Fatalf("a missing file: %s", got.stdout)
	}
}

// The device's own answer decides: a launch with no helper is unsupported, a partial import fails with the counts.
func TestMediaAddReportsWhatTheDeviceTook(t *testing.T) {
	t.Parallel()
	for outcome, want := range map[string]string{"no-helper": "unsupported", "no-privacy-service": "unsupported", "partial": "device-failed",
		"failed": "device-failed"} {
		device := toolDevice(nil)
		device.media = ports.MediaState{Outcome: outcome, Photos: 1, Failed: 1}
		rig, args := mediaRig(t, device, jpegBody, jpegBody)
		if got := rig.serve(t, "device media", args); got.flag("ok") || got.str("error") != want {
			t.Errorf("%s: %s", outcome, got.stdout)
		}
	}
	// A launch with no privacy service: Photos and Contacts let no import in, and the answer says so and how to host one.
	plain := toolDevice(nil)
	plain.media = ports.MediaState{Outcome: "no-privacy-service"}
	plainRig, plainArgs := mediaRig(t, plain, jpegBody)
	if got := plainRig.serve(t, "device media", plainArgs); !strings.Contains(got.str("message"), "no privacy service") ||
		got.str("next") != "frostline --device d1 status" || !strings.Contains(got.str("hint"), "--variant services") {
		t.Errorf("no privacy service: %s", got.stdout)
	}
	// No answer is the helper's, not the kit's; the refusals before writing say which and what next.
	for want, err := range map[string]error{
		"device-failed": &ports.ReadError{Kind: ports.ReadTimedOut},
		"busy":          &ports.ReadError{Cause: ports.ErrMediaBusy},
		"full":          &ports.ReadError{Cause: fmt.Errorf("%w: 10 MiB free, 74 MiB needed", ports.ErrMediaNoRoom)},
	} {
		device := toolDevice(nil)
		device.mediaErr = err
		rig, args := mediaRig(t, device, jpegBody)
		if got := rig.serve(t, "device media", args); got.str("error") != want || got.str("next")+got.str("hint") == "" {
			t.Errorf("%v: %s", err, got.stdout)
		}
	}
	device := toolDevice(nil)
	device.mediaErr = &ports.ReadError{Cause: fmt.Errorf("%w: guest snapshot exceeds limit", ports.ErrMediaInboxHeld)}
	rig, args := mediaRig(t, device, jpegBody)
	if got := rig.serve(t, "device media", args); got.str("error") != "device-failed" ||
		!strings.Contains(got.str("message"), "holds the media inbox") {
		t.Fatalf("a held inbox: %s", got.stdout)
	}
}
