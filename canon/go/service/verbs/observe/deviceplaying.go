package observeverbs

import (
	"context"
	"encoding/json"
	"fmt"
	"math"
	"strings"
	"time"

	"frostline/domain/nextstep"
	"frostline/domain/observe"
	"frostline/schema"
	"frostline/service"
)

// `device now-playing [BUTTON]`: what a player tells the lock screen, and the buttons there. The app's observer asks MediaPlayer, and a press
// goes to the app's own handlers (runtime/linux-ui-observer/now_playing.m). The answer is the app's word and is bounded here.

const (
	playingWait = 15 * time.Second
	playingTo   = 1e6
	playingLate = " The press may still reach it: look at what plays before you press again."
)

type playingInfo struct {
	Duration *float64 `json:"duration,omitempty"`
	Elapsed  *float64 `json:"elapsed,omitempty"`
	Rate     *float64 `json:"rate,omitempty"`
	Title    string   `json:"title,omitempty"`
	Artist   string   `json:"artist,omitempty"`
	Album    string   `json:"album,omitempty"`
	Live     bool     `json:"live,omitempty"`
	Artwork  bool     `json:"artwork"`
}

type playingButton struct {
	Seconds *float64 `json:"seconds,omitempty"`
	Button  string   `json:"button"`
	Enabled bool     `json:"enabled"`
}

type playingAnswer struct {
	Playing *playingInfo    `json:"playing"`
	Status  string          `json:"status"`
	Buttons []playingButton `json:"buttons"`
	Said    []int64         `json:"said"`
}

// playingSaid is Apple's MPRemoteCommandHandlerStatus in words, or "no-answer" when the button was pressed and no handler gave one.
func playingSaid(all []int64) string {
	if len(all) == 0 {
		return "no-answer"
	}
	worst := int64(0)
	for _, one := range all {
		worst = max(worst, one)
	}
	switch worst {
	case 0:
		return "success"
	case 100:
		return "no-such-content"
	case 110:
		return "nothing-playing"
	case 120:
		return "no-device"
	}
	return "failed"
}

func playingAsk(args *schema.DeviceNowPlayingArgs) (verb string, what map[string]any, wrong string) {
	button := said(args.Button)
	takes := button == "seek" || button == "rate" || button == "forward" || button == "back"
	switch {
	case button == "" && args.To != nil:
		return "", nil, "--to goes with a button, as in device now-playing seek --to 42.5"
	case button == "":
		return "playing-list", nil, ""
	case args.To == nil && (button == "seek" || button == "rate"):
		return "", nil, button + " needs --to"
	case args.To != nil && !takes:
		return "", nil, button + " takes no --to"
	case args.To != nil && !(*args.To >= 0 && *args.To <= playingTo):
		return "", nil, fmt.Sprintf("--to is 0 to %.0f", playingTo)
	}
	what = map[string]any{"button": button}
	if args.To != nil {
		what["value"] = *args.To
	}
	return "playing-press", what, ""
}

func (v *Verbs) nowPlaying(ctx context.Context, c *service.Request) (service.Reply, error) {
	r := v.begin(c, "device now-playing")
	args, ok := service.TypedArguments(c.Args).(*schema.DeviceNowPlayingArgs)
	if !ok {
		return r.failed(fail("usage", "invalid device now-playing arguments")), nil
	}
	verb, what, wrong := playingAsk(args)
	if wrong != "" {
		return r.failed(fail("usage", wrong).WithStep(nextstep.Help("device now-playing"))), nil
	}
	device, refused, ok := v.openedURL(ctx, c, r, "device now-playing")
	if !ok {
		return refused, nil
	}
	defer device.Close()
	session := device.Session()
	if session.UnderTest {
		return r.failed(fail("unsupported", "A UI test runs on this device: its runner would answer. Start the app with frostline up for it.").WithStep(nextstep.Help("device now-playing"))), nil
	}
	if exited, record := device.AppExited(ctx); exited {
		return r.failed(urlAppGone(&session, record)), nil
	}
	argument := ""
	if what != nil {
		argument = string(encode(what))
	}
	raw, err := device.Ask(ctx, verb, argument, playingWait, true)
	if err != nil {
		if exited, record := device.AppExited(ctx); exited { // its handler brought it down
			return r.failed(urlAppGone(&session, record)), nil
		}
		f := readFailure(err)
		if what != nil {
			f.Message += playingLate
		}
		return r.failed(f), nil
	}
	got := playingAnswer{}
	if json.Unmarshal(raw, &got) != nil {
		return r.failed(fail("device-failed", "The app's answer about what it plays cannot be read.")), nil
	}
	if f := playingRefused(&got, said(args.Button)); f != nil {
		return r.failed(f), nil
	}
	if what != nil {
		return r.finish(newObject().set("ok", true).set("button", said(args.Button)).set("said", playingSaid(got.Said))), nil
	}
	return r.finish(playingList(&got)), nil
}

func playingRefused(got *playingAnswer, button string) *service.Failure {
	list := nextstep.Frostline("device", "now-playing")
	switch got.Status {
	case "ok":
		return nil
	case "not-linked":
		return fail("not-found", "The app says nothing to the lock screen: it does not use MediaPlayer.")
	case "no-target":
		return fail("not-found", "The app takes no "+button+": it gave MPRemoteCommandCenter no handler for it.").WithStep(list)
	case "disabled":
		return fail("disabled", "The app has switched the button "+button+" off.").WithStep(list)
	case "timeout":
		f := fail("timeout", "The app's main thread did not answer within 5 seconds.").WithStep(nextstep.Frostline("status"))
		if button != "" {
			f.Message += playingLate
			f.Step = list
		}
		return f
	}
	return fail("unsupported", "The app's observer cannot ask what it plays.").WithStep(oldKitNext)
}

func playingList(got *playingAnswer) *object {
	out := newObject().set("ok", true)
	if p := got.Playing; p != nil {
		one := *p
		for _, text := range []*string{&one.Title, &one.Artist, &one.Album} {
			if len(*text) > 1200 {
				*text = strings.ToValidUTF8((*text)[:1200], "")
			}
		}
		out.set("playing", &one)
	}
	buttons := []playingButton{}
	for _, one := range got.Buttons[:min(len(got.Buttons), 13)] {
		one.Button = observe.TerminalText(one.Button)
		buttons = append(buttons, one)
	}
	out.set("buttons", buttons)
	if got.Playing == nil && len(buttons) == 0 {
		out.set("hint", "the app has told the lock screen nothing yet, and takes no button")
	}
	return out
}

// playingHuman is the answer in words.
func playingHuman(reply *object) string {
	got := struct {
		Playing *playingInfo    `json:"playing"`
		Button  string          `json:"button"`
		Said    string          `json:"said"`
		Hint    string          `json:"hint"`
		Buttons []playingButton `json:"buttons"`
	}{}
	if json.Unmarshal(encode(reply), &got) != nil {
		return ""
	}
	if got.Button != "" {
		return got.Button + ": " + got.Said
	}
	out := []string{}
	if p := got.Playing; p != nil {
		names := []string{}
		for _, text := range []string{p.Title, p.Artist, p.Album} {
			if text != "" {
				names = append(names, observe.TerminalText(text))
			}
		}
		line := strings.Join(names, ", ")
		if line == "" {
			line = "(no title)"
		}
		if p.Elapsed != nil && p.Duration != nil {
			line += "  " + playingClock(*p.Elapsed) + " of " + playingClock(*p.Duration)
		}
		if p.Rate != nil && *p.Rate == 0 {
			line += "  (paused)"
		}
		out = append(out, line)
	}
	words := []string{}
	for _, one := range got.Buttons {
		word := observe.TerminalText(one.Button)
		if !one.Enabled {
			word += " (off)"
		}
		words = append(words, word)
	}
	if len(words) != 0 {
		out = append(out, "buttons: "+strings.Join(words, ", "))
	}
	if got.Hint != "" {
		out = append(out, got.Hint)
	}
	return strings.Join(out, "\n")
}

func playingClock(seconds float64) string {
	n := int64(min(max(math.Floor(seconds), 0), 1e9))
	return fmt.Sprintf("%d:%02d", n/60, n%60)
}
