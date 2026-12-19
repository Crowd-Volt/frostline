package observeverbs

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"strconv"
	"strings"
	"time"
	"unicode"
	"unicode/utf8"

	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// The device tools the app's observer runs (DESIGN-device-tools 1.5, 1.7): `device clipboard` reads or sets the device's general
// pasteboard, `device shake` sends UIKit's shake motion. Each is one observer command on the caller's live device.

const (
	// clipboardSetMax is the most text --set puts on the clipboard: the observer reads a command of up to 8 KiB.
	clipboardSetMax = 8000
	// clipboardTextMax is the most text a read answers (the observer cuts at it too); clipboardTypesMax and clipboardTypeMax
	// bound its type list.
	clipboardTextMax  = 64 << 10
	clipboardTypesMax = 32
	clipboardTypeMax  = 200
	// toolWait is how long an observer command may take on a busy main queue.
	toolWait = 8 * time.Second
	// clipboardExpiry is how long after it is sent the observer still runs a clipboard command: a second inside toolWait, so a
	// read or a set the caller has given up on is dropped, never applied or answered after the caller was told it failed.
	clipboardExpiry = toolWait - time.Second

	oldKitNext = "frostline version   (a kit older than this command: update it)"
)

// DeviceToolNatives are `device clipboard`, `device shake`, `device motion`, `device camera`, `device bluetooth`, `device push`, `device privacy`, `device media`, `device home`, `device foreground`,
// `device lock` and `device unlock`. A repeated lock or unlock answers already. A repeated clipboard read reads again and a repeated set leaves
// the same text; a repeated shake leaves the app where the first did (its dev menu or undo prompt already up), as a repeated
// open-url does. A repeated push delivers the same notification again, as a second identical APNs push does: the app's handler
// sees the same payload, and nothing else on the device changes. A repeated motion set leaves the sample the first did, a repeated camera set the scene. A repeated privacy change leaves the permission as the first did.
// A repeated media add adds the same files again, as a second simctl addmedia does: the library holds what the calls sent.
func (v *Verbs) DeviceToolNatives() []service.Native {
	if v.URL == nil {
		return nil
	}
	return []service.Native{
		{Name: "device clipboard", Handle: v.clipboard, Repeat: service.Converges},
		{Name: "device shake", Handle: v.shake, Repeat: service.Converges},
		{Name: "device motion", Handle: v.motion, Repeat: service.Converges},
		{Name: "device camera", Handle: v.camera, Repeat: service.Converges},
		{Name: "device bluetooth", Handle: v.bluetooth, Repeat: service.Converges},
		{Name: "device push", Handle: v.push, Repeat: service.Converges},
		{Name: "device privacy", Handle: v.privacy, Repeat: service.Converges},
		{Name: "device location", Handle: v.location, Repeat: service.Converges},
		{Name: "device media", Handle: v.media, Repeat: service.Converges},
		{Name: "device home", Handle: v.home, Repeat: service.Converges},
		{Name: "device foreground", Handle: v.foreground, Repeat: service.Converges},
		{Name: "device posture", Handle: v.posture, Repeat: service.Converges},
		{Name: "device lock", Handle: v.lock, Repeat: service.Converges},
		{Name: "device unlock", Handle: v.unlock, Repeat: service.Converges},
	}
}

// clipboardAnswer is the observer's pasteboard answer. Its text is the app's user's data: it goes back to the caller and nowhere
// else (the call log leaves it out).
type clipboardAnswer struct {
	Text        *string  `json:"text"`
	Status      string   `json:"status"`
	Types       []string `json:"types"`
	ChangeCount int64    `json:"change_count"`
	TextBytes   int64    `json:"text_bytes"`
	Truncated   bool     `json:"truncated"`
	HasStrings  bool     `json:"has_strings"`
	HasURLs     bool     `json:"has_urls"`
	HasImages   bool     `json:"has_images"`
}

// clipboardText is --set's text: the word itself, or one line of stdin for "-". It is refused before anything is sent when it is
// too long or not text.
func clipboardText(set string, stdin io.Reader) (string, *service.Failure) {
	text := set
	if set == "-" {
		if stdin == nil {
			return "", fail("usage", "--set - reads the text from stdin, and this call has none")
		}
		line, err := bufio.NewReader(io.LimitReader(stdin, clipboardSetMax+2)).ReadString('\n')
		if err != nil && !errors.Is(err, io.EOF) {
			return "", fail("usage", "--set -: stdin could not be read")
		}
		text = strings.TrimSuffix(strings.TrimSuffix(line, "\n"), "\r")
	}
	if len(text) > clipboardSetMax || !utf8.ValidString(text) || strings.ContainsRune(text, 0) {
		return "", fail("usage", "--set takes at most "+strconv.Itoa(clipboardSetMax)+" bytes of UTF-8 text").
			With("next", encode("frostline help device clipboard"))
	}
	return text, nil
}

// clipboard reads the device's clipboard, or with --set puts text on it. The answer never repeats the text that was put there.
func (v *Verbs) clipboard(ctx context.Context, c *service.Request) (service.Reply, error) {
	r := v.begin(c, "device clipboard")
	args, ok := service.TypedArguments(c.Args).(*schema.DeviceClipboardArgs)
	if !ok {
		return r.failed(fail("usage", "invalid device clipboard arguments")), nil
	}
	verb, argument, text := "pasteboard-read", "", ""
	if args.Set != nil {
		var f *service.Failure
		if text, f = clipboardText(*args.Set, c.Stdin); f != nil {
			return r.failed(f), nil
		}
		verb, argument = "pasteboard-write", strconv.Itoa(len(text))+"\n"+text // the observer refuses a command cut short
	}
	var answer clipboardAnswer
	if reply, done := v.askObserver(ctx, c, r, "device clipboard", verb, argument, true, &answer); done {
		return reply, nil
	}
	out := newObject().set("ok", true)
	if args.Set != nil {
		return r.finish(out.set("set", true).set("bytes", len(text)).set("change_count", answer.ChangeCount)), nil
	}
	read, truncated := guestText(answer.Text, clipboardTextMax)
	out.set("text", read).set("text_bytes", answer.TextBytes).set("truncated", answer.Truncated || truncated).
		set("types", guestTypes(answer.Types)).set("has_strings", answer.HasStrings).set("has_urls", answer.HasURLs).
		set("has_images", answer.HasImages).set("change_count", answer.ChangeCount)
	return r.finish(out), nil
}

// shake sends UIKit's shake motion to the app.
func (v *Verbs) shake(ctx context.Context, c *service.Request) (service.Reply, error) {
	r := v.begin(c, "device shake")
	if _, ok := service.TypedArguments(c.Args).(*schema.DeviceShakeArgs); !ok {
		return r.failed(fail("usage", "invalid device shake arguments")), nil
	}
	var answer struct {
		Status string `json:"status"`
		Route  string `json:"route"`
	}
	if reply, done := v.askObserver(ctx, c, r, "device shake", "shake", "", false, &answer); done {
		return reply, nil
	}
	route, _ := guestText(&answer.Route, 64)
	return r.finish(newObject().set("ok", true).set("shaken", true).set("route", route)), nil
}

// askObserver sends one command to the app's observer and decodes its answer into into. done is true when the call is over:
// the reply then says why (no device, an app that exited, an observer that did not answer or did not run the command). An
// expiring command's first line is the wall-clock millisecond after which the observer drops it, counted from once the device
// is open, so opening it does not use up the observer's time.
func (v *Verbs) askObserver(ctx context.Context, c *service.Request, r *run, name, verb, argument string, expiring bool,
	into any,
) (service.Reply, bool) {
	return v.askObserverBy(ctx, c, r, name, expiring, into, func(device ports.URLDevice) (json.RawMessage, error) {
		if expiring {
			deadline := strconv.FormatInt(r.clock.Now().Add(clipboardExpiry).UnixMilli(), 10)
			if argument != "" {
				deadline += "\n"
			}
			argument = deadline + argument
		}
		return device.Ask(ctx, verb, argument, toolWait, true) //nolint:wrapcheck // forget: the clipboard's text does not stay in the device's folder
	})
}

// askFailure is an ask's own failure, which askObserverBy replies as it is.
type askFailure struct{ failure *service.Failure }

func (e *askFailure) Error() string { return e.failure.Message }

// askObserverBy is askObserver with the asking its own: ask runs once the device is open and the app is up, and its answer is
// read as askObserver reads one.
func (v *Verbs) askObserverBy(ctx context.Context, c *service.Request, r *run, name string, expiring bool, into any,
	ask func(ports.URLDevice) (json.RawMessage, error),
) (service.Reply, bool) {
	device, refused, ok := v.openedURL(ctx, c, r, name)
	if !ok {
		return refused, true
	}
	defer device.Close()
	if exited, reason := device.AppExited(ctx); exited { // no observer left to ask: asking would only time out
		session := device.Session()
		return r.failed(urlAppGone(&session, reason)), true
	}
	reply, err := ask(device)
	var own *askFailure
	if errors.As(err, &own) {
		return r.failed(own.failure), true
	}
	if err != nil {
		return r.failed(expiringFailure(err, name, expiring)), true
	}
	var status struct {
		Status string `json:"status"`
		Ran    bool   `json:"ran"`
	}
	if json.Unmarshal(reply, &status) != nil || json.Unmarshal(reply, into) != nil {
		return r.failed(fail("unsupported", "The app's observer did not answer "+name+".").With("next", encode(oldKitNext))), true
	}
	switch status.Status {
	case "ok":
	case "unsupported":
		return r.failed(fail("unsupported", "This iOS runtime's UIKit has no entry for "+name+".")), true
	case "expired": // the main thread was busy past the deadline; the answer carries no text
		if status.Ran {
			return r.failed(fail("timeout", "The app's main thread finished "+name+" after its deadline, so its answer was dropped; it may "+
				"have taken effect.").With("next", encode("frostline wait --still   (then try again)"))), true
		}
		return r.failed(fail("timeout", "The app's main thread took "+name+" after its deadline; nothing was done.").
			With("next", encode("frostline wait --still   (then try again)"))), true
	case "length-mismatch":
		return r.failed(fail("device-failed", "The app's observer received the text cut short; nothing was put on the clipboard.")), true
	default:
		return r.failed(fail("unsupported", "The app's observer did not run "+name+".").With("next", encode(oldKitNext))), true
	}
	if err := device.Check(ctx); err != nil {
		return r.failed(readFailure(err)), true
	}
	return service.Reply{}, false
}

// expiringFailure is readFailure, but a stalled expiring command says what became of it: one the main thread had not started
// is dropped once the claim goes, and one it had started may still take effect.
func expiringFailure(err error, name string, expiring bool) *service.Failure {
	var read *ports.ReadError
	if !expiring || !errors.As(err, &read) || read == nil || read.Kind != ports.ReadStalled || read.State == "no-pickup" {
		return readFailure(err)
	}
	f := stallFailure(read)
	if read.State == "queued" || read.State == "blocked" {
		f.Message = "The app's main thread did not start " + name + " in time (busy or blocked); it is dropped, and nothing was done."
	} else {
		f.Message = "The app's main thread started " + name + " but did not finish in time; it may have taken effect."
	}
	f.Set("next", encode("frostline wait --still   (then try again)"))
	return f
}

// guestText is text the app wrote, cut to at most limit bytes on a character boundary (the observer cuts it already; a guest
// that does not is not trusted to). nil stays nil.
func guestText(text *string, limit int) (*string, bool) {
	if text == nil {
		return nil, false
	}
	value := strings.ToValidUTF8(*text, "�")
	if len(value) <= limit {
		return &value, false
	}
	cut := limit
	for cut > 0 && !utf8.RuneStart(value[cut]) {
		cut--
	}
	value = value[:cut]
	return &value, true
}

// guestTypes is the pasteboard's type list, bounded.
func guestTypes(types []string) []string {
	out := make([]string, 0, min(len(types), clipboardTypesMax))
	for _, t := range types[:min(len(types), clipboardTypesMax)] {
		if short, _ := guestText(&t, clipboardTypeMax); short != nil {
			out = append(out, *short)
		}
	}
	return out
}

// clipboardHuman is a clipboard read for a person: the text itself (the member's own clipboard), with what UIKit would not
// print shown as an escape, so the app's text cannot move the terminal. A clipboard with no text names its types.
func clipboardHuman(reply *object) string {
	var answer struct {
		Text      *string  `json:"text"`
		Types     []string `json:"types"`
		TextBytes int64    `json:"text_bytes"`
		Truncated bool     `json:"truncated"`
	}
	_ = json.Unmarshal(reply.values["text"], &answer.Text)
	_ = json.Unmarshal(reply.values["types"], &answer.Types)
	_ = json.Unmarshal(reply.values["text_bytes"], &answer.TextBytes)
	_ = json.Unmarshal(reply.values["truncated"], &answer.Truncated)
	if answer.Text == nil {
		if len(answer.Types) == 0 {
			return "✓ device clipboard is empty"
		}
		return "✓ device clipboard holds no text (types: " + printable(strings.Join(answer.Types, ", ")) + ")"
	}
	text := printable(*answer.Text)
	if answer.Truncated {
		text += "\n(cut at " + strconv.Itoa(clipboardTextMax>>10) + " KiB of " + strconv.FormatInt(answer.TextBytes, 10) + " bytes)"
	}
	return text
}

// printable is text with its control characters, all but newline and tab, and its bidirectional controls (which reorder what
// a terminal shows) written as \u escapes.
func printable(text string) string {
	var b strings.Builder
	for _, r := range text {
		if r != '\n' && r != '\t' && (unicode.IsControl(r) || unicode.Is(unicode.Bidi_Control, r)) {
			b.WriteString(fmt.Sprintf("\\u%04x", r))
			continue
		}
		b.WriteRune(r)
	}
	return b.String()
}
