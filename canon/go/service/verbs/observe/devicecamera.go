package observeverbs

import (
	"bytes"
	"context"
	"encoding/hex"
	"encoding/json"
	"errors"
	"image"
	_ "image/jpeg" // DecodeConfig reads a JPEG's size
	_ "image/png"  // and a PNG's
	"io"
	"os"
	"strconv"
	"time"
	"unicode/utf8"

	"frostline/domain/nextstep"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// `device camera set [--image FILE] [--code TEXT] | off | status`: what the app's camera sees. The app's observer loads the camera
// (runtime/linux-camera/camera_sim.m, ported from x86Sim's host/simcam/simcam.m, GPL-3.0-or-later), which lists a back and a front
// camera to AVFoundation and runs its capture sessions on frames it draws: the picture (or a video's, one after the other and
// again from its beginning), a QR code drawn from the text, or a test pattern. The code's text is what the app's metadata output reports, over the picture too (a picture of a code reads as it).

const (
	cameraPictureMax = 32 << 20   // bytes of one picture or video
	cameraPixelsMax  = 50_000_000 // its pixels: what ImageIO decodes in the app before it scales the picture down
	cameraCodeMax    = 1024       // bytes of a code's text: a version 40 QR code holds at most 2331 at level M
	cameraWait       = 30 * time.Second
)

// cameraPictureFile is cameraPicture for the file the front opened, which must be a regular file.
func cameraPictureFile(file *os.File) (*ports.MediaFile, string) {
	info, err := file.Stat()
	if err != nil || !info.Mode().IsRegular() {
		return nil, "--image is not a regular file"
	}
	return cameraPicture(file, info.Size())
}

// cameraPicture checks the picture the front opened (a PNG or JPEG of at most cameraPictureMax bytes and cameraPixelsMax
// pixels, its type and size from its bytes) and returns it, or why it is refused. An MP4 or MOV passes by its first bytes: the
// app's own AVFoundation reads it, and refuses a video over the sizes camera_sim.m takes.
func cameraPicture(file io.ReaderAt, size int64) (*ports.MediaFile, string) {
	if size <= 0 || size > cameraPictureMax {
		return nil, "--image is over " + strconv.Itoa(cameraPictureMax>>20) + " MiB or empty"
	}
	head := make([]byte, mediaSniffSize)
	n, err := file.ReadAt(head, 0)
	if err != nil && !errors.Is(err, io.EOF) {
		return nil, "--image could not be read"
	}
	ext := mediaType(head[:n])
	if ext == "mp4" || ext == "mov" {
		return &ports.MediaFile{Body: io.NewSectionReader(file, 0, size), Ext: ext, Size: size}, ""
	}
	if ext != "png" && ext != "jpg" {
		return nil, "--image takes a PNG or JPEG picture, or an MP4 or MOV video"
	}
	config, _, err := image.DecodeConfig(io.NewSectionReader(file, 0, size))
	if err != nil || config.Width <= 0 || config.Height <= 0 {
		return nil, "--image is not a picture this can read"
	}
	if int64(config.Width)*int64(config.Height) > cameraPixelsMax {
		return nil, "--image is over 50 megapixels: scale it down"
	}
	return &ports.MediaFile{Body: io.NewSectionReader(file, 0, size), Ext: ext, Size: size}, ""
}

// cameraAnswer is the observer's answer: written by code in the device, so the reply takes only what it checks.
type cameraAnswer struct {
	Status     string  `json:"status"`
	Off        string  `json:"off"`
	Refused    string  `json:"refused"`
	Mode       string  `json:"mode"`
	Picture    []int64 `json:"picture"`
	VideoMS    int64   `json:"video_ms"`
	Code       bool    `json:"code"`
	CodeDrawn  bool    `json:"code_drawn"`
	Streams    int64   `json:"streams"`
	Discovered int64   `json:"discoveries"`
	Frames     int64   `json:"delivered"`
	CodeFrames int64   `json:"with_code"`
	Photos     int64   `json:"photos"`
}

// cameraOff is the refusal for an app with no camera, by the observer's code.
func cameraOff(code string) *service.Failure {
	switch code {
	case "apple-app":
		return fail("unsupported", "Apple's own apps keep the simulator's camera, which has none; device camera is for an app of yours.")
	case "no-capture":
		return fail("unsupported", "The app has not loaded AVFoundation's capture classes, so it has no camera to show.")
	case "layout":
		return fail("unsupported", "This iOS runtime's capture framework is not the one the device's camera was built for, so the app sees none.").
			WithStep(oldKitNext)
	}
	return fail("unsupported", "The app's observer has no camera.").WithStep(oldKitNext)
}

// cameraRefused is the failure for a set the observer did not take, by its code.
func cameraRefused(code string) *service.Failure {
	switch code {
	case "picture-file", "picture-name":
		return fail("device-failed", "The app's camera could not read the picture from the device's inbox; nothing changed.")
	case "picture-unreadable":
		return fail("usage", "The app's camera could not decode the picture; nothing changed.").WithStep(nextstep.Words("use another PNG or JPEG"))
	}
	if code == "video-unreadable" {
		return fail("usage", "The app's camera could not play the video; nothing changed.").
			WithStep(nextstep.Words("use an H.264 or HEVC video of at most 4096 pixels a side"))
	}
	return fail("device-failed", "The app's camera did not take the change ("+code+"); nothing changed.").WithStep(oldKitNext)
}

// cameraFailure is readFailure, with the picture's own refusals.
func cameraFailure(err error) *service.Failure {
	switch {
	case errors.Is(err, ports.ErrMediaBusy):
		return fail("busy", "Other media calls of yours, or files an app in one of your devices still holds, take as many bytes as the core allows; nothing was written.").
			WithStep(nextstep.Words("run it again when the other calls end"))
	case errors.Is(err, ports.ErrMediaNoRoom):
		return fail("full", "The device has no room for the picture; nothing was written ("+innermost(err)+").")
	case errors.Is(err, ports.ErrMediaInboxHeld):
		return fail("device-failed", "An app in the device holds the camera inbox, so nothing was written ("+innermost(err)+").").
			WithStep(nextstep.Frostline("relaunch").Hint("or take the device down and up"))
	}
	return readFailure(err)
}

// camera sets what the app's camera sees, turns it off, or says what the app's camera did.
func (v *Verbs) camera(ctx context.Context, c *service.Request) (service.Reply, error) {
	r := v.begin(c, "device camera")
	args, ok := service.TypedArguments(c.Args).(*schema.DeviceCameraArgs)
	if !ok {
		return r.failed(fail("usage", "invalid device camera arguments")), nil
	}
	usage := func(message string) service.Reply {
		return r.failed(fail("usage", message).WithStep(nextstep.Help("device camera")))
	}
	change := ""
	if args.Change != nil {
		change = *args.Change
	}
	switch {
	case change != "set" && change != "off" && change != "status":
		return usage("device camera takes set, off or status first: device camera set --code https://example.com"), nil
	case change != "set" && (args.Image != nil || args.Code != nil):
		return usage("device camera " + change + " takes no --image or --code"), nil
	case args.Image != nil && c.InputFile == nil:
		return usage("device camera set: the picture was not sent with the call"), nil
	}
	codeHex := "-"
	if args.Code != nil {
		text := *args.Code
		if text == "" || len(text) > cameraCodeMax || !utf8.ValidString(text) || bytes.IndexByte([]byte(text), 0) >= 0 {
			return usage("--code is 1 to " + strconv.Itoa(cameraCodeMax) + " bytes of text"), nil
		}
		codeHex = hex.EncodeToString([]byte(text))
	}
	var picture *ports.MediaFile
	if args.Image != nil {
		var why string
		if picture, why = cameraPictureFile(c.InputFile); picture == nil {
			return usage(why), nil
		}
	}
	var answer cameraAnswer
	ask := func(device ports.URLDevice) (json.RawMessage, error) {
		if change == "set" {
			reply, err := device.SetCamera(ctx, codeHex, picture, cameraWait)
			if err != nil && (errors.Is(err, ports.ErrMediaBusy) || errors.Is(err, ports.ErrMediaNoRoom) || errors.Is(err, ports.ErrMediaInboxHeld)) {
				return nil, &askFailure{cameraFailure(err)}
			}
			return reply, err //nolint:wrapcheck // read as askObserver reads Ask's
		}
		return device.Ask(ctx, "sensor-camera", change, cameraWait, true) //nolint:wrapcheck // read as askObserver reads Ask's
	}
	if reply, done := v.askObserverBy(ctx, c, r, "device camera", false, &answer, ask); done {
		return reply, nil
	}
	if answer.Off != "" || (answer.Mode != "on" && answer.Mode != "off") {
		return r.failed(cameraOff(answer.Off)), nil
	}
	if answer.Refused != "" {
		return r.failed(cameraRefused(answer.Refused)), nil
	}
	out := newObject().set("ok", true).set("change", change).set("mode", answer.Mode)
	if len(answer.Picture) == 2 && answer.Picture[0] > 0 && answer.Picture[1] > 0 && answer.Picture[0] <= 1<<16 && answer.Picture[1] <= 1<<16 {
		out.set("picture", answer.Picture)
	}
	if answer.VideoMS > 0 && answer.VideoMS <= 86_400_000 {
		out.set("video_ms", answer.VideoMS)
	}
	out.set("code", answer.Code).set("code_drawn", answer.CodeDrawn)
	counts := newObject()
	for _, count := range []struct {
		name  string
		value int64
	}{
		{"streams", answer.Streams}, {"discoveries", answer.Discovered}, {"delivered", answer.Frames}, {"with_code", answer.CodeFrames},
		{"photos", answer.Photos},
	} {
		counts.set(count.name, max(count.value, 0))
	}
	return r.finish(out.set("app", counts)), nil
}
