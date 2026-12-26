package observeverbs

import (
	"bytes"
	"context"
	"errors"
	"io"
	"os"
	"strconv"
	"strings"
	"time"

	"frostline/domain/nextstep"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// `device media add FILE...`: photos, videos and contacts into the device's own photo library and contacts, as `xcrun simctl
// addmedia` puts them in a simulator. The core checks each file's type from its bytes (never its name) and its size, writes the
// files to the device's import inbox through the one door, and the device's import helper hands them to PhotoKit and Contacts,
// so the device's own daemons build their stores. The files are the caller's data: the reply and the call log name none.

const (
	mediaFilesMax  = 12        // the most one call takes; the call's descriptors are capped at 16
	mediaFileMax   = 256 << 20 // one photo or video
	mediaCardMax   = 4 << 20   // one vCard file
	mediaTotalMax  = 512 << 20 // all of one call
	mediaWait      = 120 * time.Second
	mediaSniffSize = 16
)

// mediaType is the type a file's first bytes say: the inbox name's extension, or "" for a type the photo library and contacts
// do not take.
func mediaType(head []byte) string {
	switch {
	case bytes.HasPrefix(head, []byte{0xFF, 0xD8, 0xFF}):
		return "jpg"
	case bytes.HasPrefix(head, []byte("\x89PNG\r\n\x1a\n")):
		return "png"
	case bytes.HasPrefix(head, []byte("GIF87a")), bytes.HasPrefix(head, []byte("GIF89a")):
		return "gif"
	case len(head) >= 12 && string(head[4:8]) == "ftyp":
		switch string(head[8:12]) {
		case "heic", "heix", "heim", "heis", "hevc", "hevx", "mif1", "msf1":
			return "heic"
		case "qt  ":
			return "mov"
		case "isom", "iso2", "mp41", "mp42", "avc1", "M4V ", "M4VP", "mp4v":
			return "mp4"
		}
	case len(head) >= 8 && (string(head[4:8]) == "moov" || string(head[4:8]) == "mdat" || string(head[4:8]) == "wide"):
		return "mov" // a QuickTime file older than ftyp
	}
	text := bytes.TrimLeft(bytes.TrimPrefix(head, []byte("\xEF\xBB\xBF")), " \t\r\n")
	if len(text) >= 11 && bytes.EqualFold(text[:11], []byte("BEGIN:VCARD")) {
		return "vcf"
	}
	return ""
}

// mediaFiles checks the call's files (the front opened them: the first is InputFile, the rest Inputs) and returns them, or why
// they are refused. Nothing is written before every file passes.
func mediaFiles(c *service.Request, named int) ([]ports.MediaFile, *service.Failure) {
	usage := func(message string) *service.Failure {
		return fail("usage", message).WithStep(nextstep.Frostline("help", "media"))
	}
	opened := make([]*os.File, 0, 1+len(c.Inputs))
	if c.InputFile != nil {
		opened = append(opened, c.InputFile)
	}
	for _, input := range c.Inputs {
		opened = append(opened, input.File)
	}
	if named == 0 || named > mediaFilesMax {
		return nil, usage("device media add takes 1 to " + strconv.Itoa(mediaFilesMax) + " files: add more in another call")
	}
	if len(opened) != named {
		return nil, usage("device media add: the files were not sent with the call")
	}
	files := make([]ports.MediaFile, 0, named)
	var total int64
	for i, file := range opened {
		which := "file " + strconv.Itoa(i+1)
		info, err := file.Stat()
		if err != nil || !info.Mode().IsRegular() {
			return nil, usage("device media add: " + which + " is not a regular file")
		}
		head := make([]byte, mediaSniffSize)
		n, err := file.ReadAt(head, 0)
		if err != nil && !errors.Is(err, io.EOF) {
			return nil, usage("device media add: " + which + " could not be read")
		}
		ext, size := mediaType(head[:n]), info.Size()
		limit := int64(mediaFileMax)
		if ext == "vcf" {
			limit = mediaCardMax
		}
		switch {
		case ext == "":
			return nil, usage("device media add: " + which + " is not a JPEG, PNG, GIF or HEIC image, a MOV or MP4 video, or a vCard")
		case size > limit:
			return nil, usage("device media add: " + which + " is over " + strconv.FormatInt(limit>>20, 10) + " MiB")
		}
		if total += size; total > mediaTotalMax {
			return nil, usage("device media add: the files are over " + strconv.Itoa(mediaTotalMax>>20) + " MiB together: split them")
		}
		files = append(files, ports.MediaFile{Body: io.NewSectionReader(file, 0, size), Ext: ext, Size: size})
	}
	return files, nil
}

// media adds the call's files to the device's photo library and contacts.
func (v *Verbs) media(ctx context.Context, c *service.Request) (service.Reply, error) {
	r := v.begin(c, "device media")
	args, ok := service.TypedArguments(c.Args).(*schema.DeviceMediaArgs)
	if !ok {
		return r.failed(fail("usage", "invalid device media arguments")), nil
	}
	if args.Change == nil || *args.Change != "add" {
		return r.failed(fail("usage", "device media takes add and the files: device media add beach.jpg people.vcf").
			WithStep(nextstep.Frostline("help", "media"))), nil
	}
	files, f := mediaFiles(c, len(args.Files))
	if f != nil {
		return r.failed(f), nil
	}
	device, refused, ok := v.openedURL(ctx, c, r, "device media")
	if !ok {
		return refused, nil
	}
	defer device.Close()
	state, err := device.AddMedia(ctx, files, mediaWait)
	if err != nil {
		return r.failed(mediaFailure(ctx, err)), nil
	}
	counts := " (" + strconv.Itoa(state.Photos) + " photos, " + strconv.Itoa(state.Videos) + " videos, " +
		strconv.Itoa(state.Contacts) + " contacts went in; " + strconv.Itoa(state.Failed) + " files did not)"
	switch state.Outcome {
	case "done":
	case "no-helper":
		return r.failed(fail("unsupported", "This device's launch hosts no photo library or contacts to add to.").
			WithStep(oldKitNext)), nil
	case "no-privacy-service":
		return r.failed(fail("unsupported", "This device's launch hosts no privacy service (tccd), so its photo library and contacts "+
			"take no files; nothing was added.").
			WithStep(nextstep.StartAgain("with --variant services: it hosts the device's services, tccd among them"))), nil
	case "partial":
		return r.failed(fail("device-failed", "The device took only some of the files"+counts+".").
			WithStep(nextstep.Frostline("logs", "--grep", "frostline-mediaimport").Hint("the lines say why"))), nil
	default:
		return r.failed(fail("device-failed", "The device did not take the files (outcome "+strconv.Quote(state.Outcome)+")"+counts+".").
			WithStep(nextstep.Frostline("logs", "--grep", "frostline-mediaimport").Hint("the lines say why"))), nil
	}
	if err := device.Check(ctx); err != nil {
		return r.failed(readFailure(err)), nil
	}
	out := newObject().set("ok", true).set("photos", state.Photos).set("videos", state.Videos).set("contacts", state.Contacts).
		set("files", len(files))
	return r.finish(out), nil
}

// mediaFailure judges a call that got no answer: a cut-off call may have added some files, and a kit before the helper never
// answers.
func mediaFailure(ctx context.Context, err error) *service.Failure {
	if ctx.Err() != nil {
		return fail("timeout", "The call was cut off before the device answered; some files may already be in its library.").
			WithStep(nextstep.Frostline("look").Hint("see what came before you add them again"))
	}
	switch {
	case errors.Is(err, ports.ErrMediaBusy):
		return fail("busy", "Other media adds of yours, or files an app in one of your devices still holds, take as many bytes as the core allows; nothing was written.").
			WithStep(nextstep.Words("run it again when the other adds end; if it stays busy, an app in one of your devices holds the files"))
	case errors.Is(err, ports.ErrMediaNoRoom):
		return fail("full", "The device has no room for the files and their import; nothing was written ("+innermost(err)+").").
			WithStep(nextstep.Words("add fewer or smaller files, or take the device down and up"))
	case errors.Is(err, ports.ErrMediaInboxHeld):
		return fail("device-failed", "An app in the device holds the media inbox, so nothing was written ("+innermost(err)+").").
			WithStep(nextstep.Frostline("relaunch").Hint("or take the device down and up"))
	}
	var read *ports.ReadError
	if errors.As(err, &read) && read.Kind == ports.ReadTimedOut {
		return fail("device-failed", "The device's import helper did not answer in "+strconv.Itoa(int(mediaWait/time.Second))+
			" s; some files may already be in its library.").
			WithStep(nextstep.Frostline("logs", "--grep", "frostline-mediaimport").Hint("the lines say whether the helper ran").Or(oldKitNext))
	}
	if read != nil && read.Kind == ports.ReadFailed && read.Cause != nil {
		return fail("device-failed", "The files could not be written in the device's frames folder: "+read.Cause.Error()+".")
	}
	return readFailure(err)
}

// innermost is the last cause in err's message: what the device said, without the layers the core put round it.
func innermost(err error) string {
	message := err.Error()
	if i := strings.LastIndex(message, ": "); i >= 0 {
		return message[i+2:]
	}
	return message
}
