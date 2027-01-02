package observeverbs

import (
	"context"
	"crypto/rand"
	"encoding/json"
	"fmt"
	"path"
	"regexp"
	"strconv"
	"strings"
	"time"
	"unicode/utf8"

	"frostline/domain/linelook"
	"frostline/domain/nextstep"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// `device at FILE:LINE`: what the app's variables hold when it comes by a line of its source. The command does it in three steps, for the
// debug information lies on the caller's machine (cli/atline): which files the program was made from, then the places that the command worked
// out from them, then what was seen there. The app's own observer looks there (runtime/linux-ui-observer/line_look.m), so
// nobody traces the app. What comes back is the app's word and is bounded here.

var atWho = regexp.MustCompile(`^[A-Z2-7]{20,40}$`)

const (
	atWait       = 30.0 // seconds for the app to come by
	atWaitMax    = 240.0
	atAnswerWait = 10 * time.Second // for the observer to answer after that
	atPart       = 6000             // bytes of the places in one command: the observer reads 8,192 of one, and a quote counts twice
	atPlacesMost = 400 << 10
	atAnswerMost = 2 << 20
)

type atAnswer struct {
	Status  string            `json:"status"`
	Who     string            `json:"-"` // whose places they are: only that call may take what was seen there
	Objects []linelook.Object `json:"objects"`
	Hits    []linelook.Hit    `json:"hits"`
}

// atAsk is what a call wants; the last is why it cannot be done.
func atAsk(args *schema.DeviceAtArgs) (plan linelook.Plan, wait time.Duration, wrong string) {
	seconds := atWait
	if args.Timeout != nil {
		seconds = *args.Timeout
	}
	if !(seconds >= 0 && seconds <= atWaitMax) {
		return plan, 0, fmt.Sprintf("--timeout is 0 to %g seconds", atWaitMax)
	}
	wait = time.Duration(seconds * float64(time.Second))
	if said(args.Step) != "set" {
		if said(args.Step) == "take" && !atWho.MatchString(said(args.Places)) {
			return plan, 0, "--places is the word that --step set answered"
		}
		return plan, wait, ""
	}
	if len(said(args.Places)) > atPlacesMost || json.Unmarshal([]byte(said(args.Places)), &plan) != nil {
		return plan, 0, "--places is the JSON that the frostline command makes of FILE:LINE"
	}
	plan.Times = 1
	if args.Times != nil {
		plan.Times = int(min(max(*args.Times, 0), linelook.TimesMost+1))
	}
	if !plan.Good() {
		return plan, 0, fmt.Sprintf("--times is 1 to %d, for at most %d places", linelook.TimesMost, linelook.PlacesMost)
	}
	return plan, wait, ""
}

func (v *Verbs) atLine(ctx context.Context, c *service.Request) (service.Reply, error) {
	r := v.begin(c, "device at")
	args, ok := service.TypedArguments(c.Args).(*schema.DeviceAtArgs)
	if !ok {
		return r.failed(fail("usage", "invalid device at arguments")), nil
	}
	plan, wait, wrong := atAsk(args)
	if wrong != "" {
		return r.failed(fail("usage", wrong).WithStep(nextstep.Help("device at"))), nil
	}
	device, refused, ok := v.openedURL(ctx, c, r, "device at")
	if !ok {
		return refused, nil
	}
	defer device.Close()
	session := device.Session()
	if session.UnderTest {
		return r.failed(fail("unsupported", "A UI test runs on this device: its runner would answer. Start the app with frostline up for it.").WithStep(nextstep.Help("device at"))), nil
	}
	if exited, record := device.AppExited(ctx); exited {
		return r.failed(urlAppGone(&session, record)), nil
	}
	got, f := atSay(ctx, device, args, &plan, wait)
	if f != nil {
		if exited, record := device.AppExited(ctx); exited {
			f = urlAppGone(&session, record)
		}
		return r.failed(f), nil
	}
	out := newObject().set("ok", true)
	switch said(args.Step) {
	case "set":
		out.set("places", len(plan.Places)).set("who", got.Who)
	case "take":
		out.set("hits", got.Hits[:min(len(got.Hits), linelook.TimesMost)])
	default:
		out.set("objects", got.Objects[:min(len(got.Objects), linelook.ObjectsMost)])
	}
	return r.finish(out), nil
}

// atSay does one step.
func atSay(ctx context.Context, device ports.URLDevice, args *schema.DeviceAtArgs, plan *linelook.Plan, wait time.Duration) (*atAnswer, *service.Failure) {
	switch said(args.Step) {
	case "take":
		return atTell(ctx, device, "line-take", said(args.Places)+" "+strconv.FormatInt(wait.Milliseconds(), 10), wait)
	case "set":
		who := rand.Text()
		for _, part := range atParts(string(encode(plan))) {
			if got, f := atTell(ctx, device, "line-part", who+" "+part, 0); f != nil {
				return got, f
			}
		}
		got, f := atTell(ctx, device, "line-arm", who+" "+strconv.FormatInt(wait.Milliseconds(), 10), 0)
		if f == nil {
			got.Who = who
		}
		return got, f
	}
	file, _, _ := strings.Cut(said(args.Place), ":")
	return atTell(ctx, device, "line-objects", path.Base(file), 0)
}

// atParts cuts the places into what one command can hold, never inside a letter.
func atParts(text string) []string {
	out := []string{}
	for len(text) > 0 {
		end := min(len(text), atPart)
		for end < len(text) && !utf8.RuneStart(text[end]) {
			end--
		}
		out, text = append(out, text[:end]), text[end:]
	}
	return out
}

func atTell(ctx context.Context, device ports.URLDevice, verb, argument string, wait time.Duration) (*atAnswer, *service.Failure) {
	raw, err := device.Ask(ctx, verb, argument, wait+atAnswerWait, true)
	if err != nil {
		return nil, readFailure(err)
	}
	got := &atAnswer{}
	if len(raw) > atAnswerMost || json.Unmarshal(raw, got) != nil {
		return nil, fail("device-failed", "The app's answer about its source lines cannot be read.")
	}
	again := nextstep.Frostline("relaunch")
	switch got.Status {
	case "ok":
		return got, nil
	case "busy":
		return nil, fail("busy", "Somebody else looks at a line of this app now.")
	case "no-function":
		return nil, fail("not-found", "The app that runs was not built from these object files: it has no such function. Build it, and start what you built.").WithStep(again)
	case "other-build":
		return nil, fail("not-found", "The app that runs is not this build: the function there has other instructions than the one in the object file. Start what you built.").WithStep(again)
	case "gone":
		return nil, fail("timeout", "The time was over, and somebody else looks at a line of this app now.")
	case "no-place", "bad-places":
		return nil, fail("device-failed", "The app cannot be looked at on this line: the instruction there cannot be done anywhere else.")
	}
	return nil, fail("unsupported", "The app's observer cannot look at a source line.").WithStep(oldKitNext)
}
