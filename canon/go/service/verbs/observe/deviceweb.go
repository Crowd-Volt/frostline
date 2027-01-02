package observeverbs

import (
	"context"
	"encoding/json"
	"fmt"
	"strings"
	"time"

	"frostline/domain/nextstep"
	"frostline/domain/observe"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// `device web [JS]`: the page in the app's web view. The observer that the runtime loads into every app asks WebKit's own public call to run
// a script there (runtime/linux-ui-observer/web_page.m), so the app needs no change. What comes back is the page's and the app's word: its
// size is bounded here, and what is printed for a person is made plain.

const (
	webWait       = 10.0 // seconds for a script, with the promise it gives
	webWaitMax    = 240.0
	webAnswerWait = 5 * time.Second // for the observer to answer after that
	webMost       = 8000            // bytes of a question: what the observer reads of one command
	webSaid       = 1 << 20         // bytes of an answer: several times what web_page.m's SHOW writes
	pagesMost     = 16
)

type webPage struct {
	Title   string     `json:"title"`
	URL     string     `json:"url"`
	At      [4]float64 `json:"at"`
	Loading bool       `json:"loading"`
}

type webAnswer struct {
	Status  string    `json:"status"`
	Message string    `json:"message"`
	Answer  string    `json:"answer"`
	Pages   []webPage `json:"pages"`
	Count   int       `json:"count"`
}

// webShown is what SHOW made of a value.
type webShown struct {
	Type  string          `json:"type"`
	Value json.RawMessage `json:"value"`
	Cut   bool            `json:"cut"`
}

type webLine struct {
	Level string  `json:"level"`
	Text  string  `json:"text"`
	At    float64 `json:"at"`
}

type webConsole struct {
	Lines []webLine `json:"lines"`
	Count int64     `json:"count"`
	Began bool      `json:"began"`
}

// webAsk is what a call asks the observer; the last is why it cannot be asked.
func webAsk(args *schema.DeviceWebArgs) (question, argument string, wait time.Duration, wrong string) {
	script, seconds, page := strings.TrimSpace(said(args.Script)), webWait, int64(1)
	if args.Timeout != nil {
		seconds = *args.Timeout
	}
	if args.Page != nil {
		page = *args.Page
	}
	question = "web-run"
	console := args.Console != nil && *args.Console
	switch {
	case !(seconds >= 0.1 && seconds <= webWaitMax):
		return "", "", 0, fmt.Sprintf("--timeout is 0.1 to %g seconds", webWaitMax)
	case page < 1 || page > pagesMost:
		return "", "", 0, fmt.Sprintf("--page is 1 to %d, as the list of device web counts them", pagesMost)
	case console && script != "":
		return "", "", 0, "a script or --console, not both"
	case console:
		question = "web-console"
	case script == "" && args.Script != nil:
		return "", "", 0, "an empty script: device web alone lists the pages"
	case script == "" && (args.Page != nil || args.Timeout != nil):
		return "", "", 0, `what of the page? A script, as in device web "document.title", or --console`
	case script == "":
		return "web-list", "", 0, ""
	}
	wait = time.Duration(seconds * float64(time.Second))
	what := map[string]any{"page": page, "wait_ms": wait.Milliseconds()}
	if script != "" {
		what["script"] = script
	}
	if argument = string(encode(what)); len(argument) > webMost {
		return "", "", 0, fmt.Sprintf("the script is too long: %d bytes, and %d are read", len(argument), webMost)
	}
	return question, argument, wait, ""
}

func (v *Verbs) webPage(ctx context.Context, c *service.Request) (service.Reply, error) {
	r := v.begin(c, "device web")
	args, ok := service.TypedArguments(c.Args).(*schema.DeviceWebArgs)
	if !ok {
		return r.failed(fail("usage", "invalid device web arguments")), nil
	}
	question, argument, wait, wrong := webAsk(args)
	if wrong != "" {
		return r.failed(fail("usage", wrong).WithStep(nextstep.Help("device web"))), nil
	}
	device, refused, ok := v.openedURL(ctx, c, r, "device web")
	if !ok {
		return refused, nil
	}
	defer device.Close()
	session := device.Session()
	if session.UnderTest {
		return r.failed(fail("unsupported", "A UI test runs on this device: its runner would answer. Start the app with frostline up for it.").WithStep(nextstep.Help("device web"))), nil
	}
	if exited, record := device.AppExited(ctx); exited {
		return r.failed(urlAppGone(&session, record)), nil
	}
	got, f := webSay(ctx, device, question, argument, wait)
	if f != nil {
		if exited, record := device.AppExited(ctx); exited { // the script brought it down
			f = urlAppGone(&session, record)
		}
		return r.failed(f), nil
	}
	if question == "web-list" {
		return r.finish(r.webPages(got.Pages)), nil
	}
	page := int64(1)
	if args.Page != nil {
		page = *args.Page
	}
	var shown webShown
	if len(got.Answer) > webSaid || json.Unmarshal([]byte(got.Answer), &shown) != nil || len(shown.Value) == 0 {
		return r.failed(fail("device-failed", "The page's answer cannot be read.")), nil
	}
	out := newObject().set("ok", true).set("page", page)
	if question == "web-console" {
		var console webConsole
		if json.Unmarshal(shown.Value, &console) != nil {
			return r.failed(fail("device-failed", "The page's console cannot be read.")), nil
		}
		if console.Lines == nil {
			console.Lines = []webLine{}
		}
		out.set("began", console.Began).set("count", console.Count).set("lines", console.Lines)
		if console.Began {
			out.set("hint", "the console is kept from now on, also over reloads: do what is wrong, and ask again")
		}
	} else {
		out.set("type", shown.Type).set("value", shown.Value)
		if shown.Type == "undefined" {
			out.set("hint", "the script gave nothing: end it in return VALUE, or write an expression")
		}
	}
	if shown.Cut {
		out.set("cut", true)
	}
	return r.finish(out), nil
}

// webPages is the answer of a call without a script.
func (r *run) webPages(all []webPage) *object {
	list := []map[string]any{}
	for i, one := range all[:min(len(all), pagesMost)] {
		list = append(list, map[string]any{"page": i + 1, "title": observe.TerminalText(one.Title), "url": observe.TerminalText(one.URL), "loading": one.Loading, "at": one.At})
	}
	out := newObject().set("ok", true).set("pages", list)
	if len(list) == 0 {
		return out.set("hint", "no web view of the app's is on the screen; the page of a SFSafariViewController is not seen here")
	}
	return r.way(out, nextstep.Frostline("device", "web", "document.title").Hint("runs in the first page; --console shows what it logs"))
}

// webSay sends the app's observer one question.
func webSay(ctx context.Context, device ports.URLDevice, verb, argument string, wait time.Duration) (*webAnswer, *service.Failure) {
	raw, err := device.Ask(ctx, verb, argument, wait+webAnswerWait, true)
	if err != nil {
		return nil, readFailure(err)
	}
	got := &webAnswer{}
	if json.Unmarshal(raw, got) != nil {
		return nil, fail("device-failed", "The app's answer about its web pages cannot be read.")
	}
	message := got.Message
	if len(message) > 2000 {
		message = strings.ToValidUTF8(message[:2000], "") + "…"
	}
	list := nextstep.Frostline("device", "web")
	switch got.Status {
	case "ok":
		return got, nil
	case "no-page":
		if got.Count <= 0 {
			return nil, fail("not-found", "No web view of the app's is on the screen. The page of a SFSafariViewController is not seen here.").WithStep(nextstep.Frostline("look"))
		}
		return nil, fail("not-found", fmt.Sprintf("There is no such page: the app shows %d.", got.Count)).WithStep(list)
	case "threw":
		return nil, fail("script-failed", "The script failed in the page: "+message)
	case "failed":
		return nil, fail("device-failed", "WebKit did not run the script: "+message).WithStep(list)
	case "timeout":
		return nil, fail("timeout", fmt.Sprintf("The page gave no answer within %g s. The script may still run; --timeout gives it longer.", wait.Seconds())).WithStep(list)
	}
	return nil, fail("unsupported", "The app's observer cannot look into a web view.").WithStep(oldKitNext)
}

// webHuman is the answer in words: a text as it is, and everything else as JSON.
func webHuman(reply *object) string {
	var got struct {
		Type  string          `json:"type"`
		Hint  string          `json:"hint"`
		Value json.RawMessage `json:"value"`
		Pages []struct {
			webPage
			Page int `json:"page"`
		} `json:"pages"`
		Lines []webLine `json:"lines"`
		Count int64     `json:"count"`
		Page  int       `json:"page"`
		Cut   bool      `json:"cut"`
	}
	if json.Unmarshal(encode(reply), &got) != nil {
		return ""
	}
	out := []string{}
	plain := func(text string) { // line by line: a page's text has many
		for line := range strings.SplitSeq(text, "\n") {
			out = append(out, observe.TerminalText(line))
		}
	}
	var text string
	switch {
	case got.Page == 0:
		for _, one := range got.Pages {
			line := fmt.Sprintf("%d  %q  %s", one.Page, one.Title, one.URL)
			if one.Loading {
				line += "  (loads)"
			}
			out = append(out, line)
		}
	case got.Type == "":
		for _, one := range got.Lines {
			plain(one.Level + "  " + one.Text)
		}
		if missing := got.Count - int64(len(got.Lines)); missing > 0 {
			out = append(out, fmt.Sprintf("(%d older lines are not kept)", missing))
		} else if len(got.Lines) == 0 && got.Hint == "" {
			out = append(out, "(the page wrote nothing)")
		}
	case json.Unmarshal(got.Value, &text) == nil && string(got.Value) != "null":
		plain(text)
	case got.Type != "undefined":
		plain(string(got.Value))
	}
	if got.Cut {
		out = append(out, "(cut: ask for a part of it)")
	}
	if got.Hint != "" && (got.Page != 0 || len(got.Pages) == 0) {
		out = append(out, got.Hint)
	}
	return strings.Join(out, "\n")
}
