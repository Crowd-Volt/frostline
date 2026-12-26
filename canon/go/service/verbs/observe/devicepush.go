package observeverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"regexp"
	"strconv"
	"time"
	"unicode/utf8"

	"frostline/api/wire"
	"frostline/domain/nextstep"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// `device push BUNDLE PAYLOAD|-|--payload-text TEXT` (DESIGN-device-tools 1.6): a simulated remote notification, as `xcrun simctl push`
// hands one to a simulator. Nothing contacts APNs. The core checks the payload (an APNs-sized JSON object with an aps object) and
// the bundle (the app that is up), then hands the display host the payload re-encoded from what it parsed, so the guest never
// reads bytes the core did not; the host's notification engine builds the genuine push request from it and delivers it as a
// local notification is delivered. The payload is the app's user data: the reply and the call log never repeat it.

const (
	// pushPayloadMax is APNs' limit for a remote notification's payload.
	pushPayloadMax = 4096
	// pushWait is how long the display host may take to answer a push.
	pushWait = 8 * time.Second
	// fetchWait and fetchWaitMax bound --wait, the app seconds a content-available push waits for the app's completion handler:
	// iOS gives a background fetch about 30 s.
	fetchWait    = 10.0
	fetchWaitMax = 30.0
	// pushDepthMax is the deepest nesting of objects and arrays a payload may have. The display host's JSON reader, the push
	// builder and the archiver all recurse once per level on a worker thread's stack, where an overflow ends the whole device;
	// APNs payloads are a few levels deep, so 64 is far past any real one and far inside any stack.
	pushDepthMax = 64
)

// pushBundle is a bundle identifier's shape: letters, digits, hyphens and periods (Apple's rule), at most 155 bytes.
var pushBundle = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9.-]{0,154}$`)

// shownBundle is the session's bundle id as a next command may carry it: the id comes from the app's own Info.plist, so one
// that is not a bundle id's shape (a space, a ;, a $) becomes the placeholder instead of words a pasted line would run.
func shownBundle(session *ports.URLSession) (string, bool) {
	return session.BundleID, pushBundle.MatchString(session.BundleID)
}

// forShownApp is the same call again, for the app that is up.
func forShownApp(session *ports.URLSession, again func(bundle string) nextstep.Step) nextstep.Step {
	bundle, known := shownBundle(session)
	if !known {
		return nextstep.Frostline("status").Hint("it names the app that is up")
	}
	return again(bundle).Hint("or start the app you mean first")
}

// pushPayload reads the payload the call names (a file the front opened, stdin for "-", or --payload-text) and returns it re-encoded
// from its parse, or why it is refused. Nothing is sent before it passes.
func pushPayload(args *schema.DevicePushArgs, c *service.Request) ([]byte, *service.Failure) {
	usage := func(message string) *service.Failure {
		return fail("usage", message).WithStep(nextstep.Help("device push"))
	}
	var source io.Reader
	switch {
	case args.PayloadText != nil && args.Payload != nil:
		return nil, usage("device push takes the payload once: a file, - for stdin, or --payload-text TEXT")
	case args.PayloadText != nil:
		source = bytes.NewReader([]byte(*args.PayloadText))
	case args.Payload == nil:
		return nil, usage("device push needs a payload: a JSON file, - for stdin, or --payload-text TEXT")
	case *args.Payload == "-":
		if c.Stdin == nil {
			return nil, usage("device push - reads the payload from stdin, and this call has none")
		}
		source = c.Stdin
	default:
		if c.InputFile == nil || c.InputKind != wire.FDInFile {
			return nil, usage("device push: the payload file was not sent with the call")
		}
		source = c.InputFile
	}
	raw, err := io.ReadAll(io.LimitReader(source, pushPayloadMax+1))
	if err != nil {
		return nil, usage("device push: the payload could not be read")
	}
	if len(raw) > pushPayloadMax {
		return nil, usage("device push: the payload is over APNs' " + strconv.Itoa(pushPayloadMax) + " bytes")
	}
	payload, why := parsePushPayload(raw)
	if why != "" {
		return nil, usage("device push: " + why)
	}
	if len(payload) > pushPayloadMax { // re-encoding writes U+2028 and U+2029 as 6-byte escapes: the cap holds for what is sent
		return nil, usage("device push: the payload is over APNs' " + strconv.Itoa(pushPayloadMax) + " bytes once encoded")
	}
	return payload, nil
}

// parsePushPayload checks raw is one JSON object with no repeated member names and an aps object, and returns it re-encoded.
func parsePushPayload(raw []byte) ([]byte, string) {
	if !utf8.Valid(raw) {
		return nil, "the payload is not UTF-8 text"
	}
	if why := payloadShape(raw); why != "" {
		return nil, why
	}
	decoder := json.NewDecoder(bytes.NewReader(raw))
	decoder.UseNumber()
	var object map[string]any
	if err := decoder.Decode(&object); err != nil || object == nil {
		return nil, "the payload is not a JSON object"
	}
	if _, err := decoder.Token(); !errors.Is(err, io.EOF) {
		return nil, "the payload has more after its JSON object"
	}
	if _, ok := object["aps"].(map[string]any); !ok {
		return nil, `the payload has no "aps" object (APNs puts the alert, badge and sound in it)`
	}
	var out bytes.Buffer
	encoder := json.NewEncoder(&out)
	encoder.SetEscapeHTML(false)
	if err := encoder.Encode(object); err != nil {
		return nil, "the payload could not be re-encoded"
	}
	return bytes.TrimSuffix(out.Bytes(), []byte("\n")), ""
}

// payloadShape says why raw's structure is refused: nesting past pushDepthMax, or a member name that appears twice in one object
// (parsers disagree on which copy wins, so the payload the app gets would depend on whose parser read it). It never quotes the
// name: the reply and the call log do not repeat the payload. "" when the shape is fine or raw is not JSON (Decode says so).
func payloadShape(raw []byte) string {
	decoder := json.NewDecoder(bytes.NewReader(raw))
	type frame struct {
		names  map[string]bool
		object bool
		key    bool // the next string token is a member name
	}
	stack := make([]*frame, 0, 8)
	for {
		token, err := decoder.Token()
		if err != nil {
			return ""
		}
		var top *frame
		if len(stack) > 0 {
			top = stack[len(stack)-1]
		}
		isKey := top != nil && top.object && top.key
		switch t := token.(type) {
		case json.Delim:
			switch t {
			case '{', '[':
				if len(stack) == pushDepthMax {
					return "the payload nests deeper than " + strconv.Itoa(pushDepthMax) + " levels"
				}
				next := &frame{object: t == '{', key: t == '{'}
				if next.object {
					next.names = map[string]bool{}
				}
				stack = append(stack, next)
				continue
			default:
				if len(stack) > 0 {
					stack = stack[:len(stack)-1]
				}
			}
		case string:
			if isKey {
				if top.names[t] {
					return "the payload repeats a member name in one object"
				}
				top.names[t] = true
				top.key = false
				continue
			}
		}
		if len(stack) > 0 && stack[len(stack)-1].object {
			stack[len(stack)-1].key = true // a value ended: a member name comes next
		}
	}
}

// pushAgain is the push of the same payload to another app. It never repeats a payload that was given as text.
func pushAgain(args *schema.DevicePushArgs, bundle string) nextstep.Step {
	if args.Payload == nil || *args.Payload == "-" || !nextstep.IsName(*args.Payload) {
		return nextstep.Help("device push").Hint("push the same payload to " + bundle)
	}
	return nextstep.Frostline("device", "push", bundle, *args.Payload)
}

// push delivers one simulated remote notification to the app that is up.
func (v *Verbs) push(ctx context.Context, c *service.Request) (service.Reply, error) {
	r := v.begin(c, "device push")
	args, ok := service.TypedArguments(c.Args).(*schema.DevicePushArgs)
	if !ok {
		return r.failed(fail("usage", "invalid device push arguments")), nil
	}
	if args.Bundle == nil || !pushBundle.MatchString(*args.Bundle) {
		return r.failed(fail("usage", "device push takes the app's bundle id (letters, digits, '.' and '-'): device push "+
			"org.example.app payload.json").WithStep(nextstep.Help("device push"))), nil
	}
	payload, f := pushPayload(args, c)
	if f != nil {
		return r.failed(f), nil
	}
	device, refused, ok := v.openedURL(ctx, c, r, "device push")
	if !ok {
		return refused, nil
	}
	defer device.Close()
	waitFor, f := r.waitWithin(args.Wait, fetchWait, fetchWaitMax) // after openedURL, which reads the device's time scale; before anything is sent
	if f != nil {
		return r.failed(f), nil
	}
	session := device.Session()
	if exited, reason := device.AppExited(ctx); exited {
		return r.failed(urlAppGone(&session, reason)), nil
	}
	if session.BundleID != *args.Bundle {
		return r.failed(fail("usage", "device push goes to the app that is up, "+strconv.Quote(session.BundleID)+", not "+
			strconv.Quote(*args.Bundle)).WithStep(forShownApp(&session, func(bundle string) nextstep.Step { return pushAgain(args, bundle) }))), nil
	}
	state, err := device.Push(ctx, *args.Bundle, payload, pushWait, time.Duration(waitFor*float64(time.Second)))
	if err != nil {
		return r.failed(pushFailure(ctx, err)), nil
	}
	out := newObject().set("ok", true).set("outcome", state.Outcome).set("foreground", state.Foreground).set("bytes", len(payload))
	if state.ID != "" {
		out.set("id", state.ID)
	} else {
		out.set("id", nil)
	}
	fetched := pushFetch(&state, waitFor/float64(r.scale), out)
	switch state.Outcome {
	case "offered", "banner":
		out.set("delivered", true)
	case "not-authorized":
		r.way(out.set("delivered", false), nextstep.Words("the app has no notification permission: let it ask (tap Allow), or start it again "+
			"with --auto-allow-alerts"))
	case "silent":
		if f := silentFetch(state.Fetch); f != nil {
			return r.failed(f), nil
		}
		out.set("delivered", fetched)
		switch {
		case fetched:
		case state.Fetch == "": // a display host from before background fetch
			r.way(out, nextstep.Words("this kit's display host shows no push without an alert title, subtitle or body and wakes no app "+
				"for content-available: add aps.alert, or update the kit"))
		default:
			r.way(out, nextstep.Words("a push with no alert title, subtitle or body and no aps.content-available: 1 reaches nothing: add "+
				"aps.alert, or content-available: 1 to wake the app"))
		}
	case "no-engine", "unsupported":
		return r.failed(fail("unsupported", "This device's display host has no notification engine for device push (outcome "+
			state.Outcome+").").WithStep(oldKitNext)), nil
	case "not-running": // the display host's own check: no app of that bundle runs on the device (yet)
		return r.failed(fail("device-failed", "The display host does not run "+strconv.Quote(*args.Bundle)+" yet, so it did not "+
			"deliver the push.").WithStep(nextstep.Frostline("look").Hint("push again once the app is up"))), nil
	case "engine-busy": // the engine's queue kept the request past DisplayHost's 5 s: it may yet deliver it
		return r.failed(fail("device-failed", "The display host's notification engine did not answer in time; the push may still "+
			"arrive.").WithStep(nextstep.Frostline("look").Hint("see whether it came before you push again"))), nil
	default: // rejected, malformed, failed, or a word this core does not know
		return r.failed(fail("device-failed", "The display host did not deliver the push (outcome "+strconv.Quote(state.Outcome)+").")), nil
	}
	if err := device.Check(ctx); err != nil {
		return r.failed(readFailure(err)), nil
	}
	return r.finish(out), nil
}

// pushFetch puts what came of a content-available push's background fetch on out, and says whether the host sent it: whether the
// app called its completion handler (fetch_answered) and after how long. Which result the app passed is not known: the runtime's
// response does not carry it. The answer is the device's own report (code in the device can forge it), so a test checks what the
// app did with the data.
func pushFetch(state *ports.PushState, appWait float64, out *object) bool {
	switch state.Fetch {
	case "", "-":
		return false
	case "sent":
	default:
		out.set("fetch", state.Fetch).set("fetch_answered", false)
		return false
	}
	out.set("fetch", "sent")
	switch {
	case state.FetchAnswered && state.FetchResult == "answered":
		out.set("fetch_answered", true).set("fetch_ms", state.FetchMS)
	case state.FetchAnswered && state.FetchResult == "refused":
		out.set("fetch_answered", false).set("fetch_ms", state.FetchMS).set("why", "UIKit ended the app's fetch with an error "+
			"before its completion handler ran")
	case state.FetchAnswered: // timeout: the display host's own 30 s bound
		out.set("fetch_answered", false).set("fetch_ms", state.FetchMS).set("why", "the app did not call its fetch completion "+
			"handler within the 30 s iOS gives it")
	default:
		out.set("fetch_answered", false).set("fetch_ms", nil).set("why", "the app did not call its fetch completion handler within "+
			durationWords(appWait*1000)+" (--wait)")
	}
	return true
}

// silentFetch is the failure of a push with nothing to show whose background fetch the host could not send, or nil.
func silentFetch(fetch string) *service.Failure {
	switch fetch {
	case "not-running":
		return fail("device-failed", "The display host has no scene of the app to wake for the content-available push.").
			WithStep(nextstep.Frostline("look").Hint("push again once the app is up"))
	case "unsupported":
		return fail("unsupported", "This device's runtime has no remote-notification action to wake the app with.").
			WithStep(oldKitNext)
	case "failed":
		return fail("device-failed", "The display host did not send the content-available push to the app.")
	}
	return nil
}

// pushFailure judges a push that got no answer, as setScene does: a cut-off call may have delivered, and a kit before the follower
// never answers.
func pushFailure(ctx context.Context, err error) *service.Failure {
	if ctx.Err() != nil {
		return fail("timeout", "The push was cut off before the display host answered; the app may already have it.").
			WithStep(nextstep.Frostline("look").Hint("see whether it came before you push again"))
	}
	var read *ports.ReadError
	if errors.As(err, &read) && read.Kind == ports.ReadTimedOut {
		return fail("unsupported", "The device's display host did not answer the push.").WithStep(oldKitNext)
	}
	return readFailure(err).WithStep(nextstep.Frostline("look").Hint("the push may be out"))
}
