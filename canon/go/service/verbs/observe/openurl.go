package observeverbs

import (
	"bytes"
	"context"
	"encoding/base64"
	"encoding/json"
	"fmt"
	"image/png"
	"net/netip"
	"slices"
	"strconv"
	"strings"
	"time"

	"frostline/domain/gesture"
	"frostline/domain/model"
	"frostline/domain/nextstep"
	"frostline/domain/observe"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// Browser is what `open-url` asks of the lifecycle verbs when a web link needs Safari: the foreground app stopped and Safari
// started on the same device. It is the core's own `down` and `up`, so what they check (the owner, the slot) they check.
type Browser interface {
	// Provided says the runtime has a Safari to start. known is false when the host cannot tell.
	Provided(ctx context.Context) (provided, known bool)
	// Switch stops the session (nothing else) and starts Safari with the webkit variant, and with that session's localhost, on the call's
	// device. It answers the new session's id, or why not: Class and Message are the refusal's own words.
	Switch(ctx context.Context, c *service.Request, session *ports.URLSession) (string, *BrowserRefusal)
}

// BrowserRefusal is a stop or a start of Safari that did not happen. Stopped says the foreground session could not be stopped
// (it was no longer the foreground one, or the stop was refused): the app is still up and nothing was opened.
type BrowserRefusal struct {
	Class, Message string
	Stopped        bool
}

const (
	safariBundle   = "com.apple.mobilesafari"
	urlAskTimeout  = 12 * time.Second
	defaultWait    = 4.0
	minWait        = 0.1
	maxWait        = 20.0
	inlinePNGLimit = 512 * 1024
)

// NetNatives are `open-url` and `net`, ready to register: open-url and `net probe` act on the caller's live device and send the
// app's observer one command; `net status` reads the box's forward records and answers for a device nobody has started. open-url waits for the next frame; a repeat opens the link again, which leaves the app where the first did, and a repeat of a probe asks again and changes nothing.
func (v *Verbs) NetNatives() []service.Native {
	if v.URL == nil {
		return nil
	}
	return []service.Native{
		{Name: "device open-url", Handle: v.openURL, Repeat: service.Converges},
		v.netNative(),
	}
}

// openedURL is a device for a call that passed its checks; when it did not, ok is false and out is the answer.
func (v *Verbs) openedURL(ctx context.Context, c *service.Request, r *run, verb string) (ports.URLDevice, service.Reply, bool) {
	if err := c.Commit(); err != nil {
		return nil, r.failed(fail("permission", verb+" authorization changed")), false
	}
	device, err := v.URL(ctx, model.DeviceID(c.Device))
	if err != nil || device == nil {
		if f := v.noneOpen(ctx, c, err); f != nil {
			return nil, r.failed(f), false
		}
		return nil, r.failed(readFailure(err)), false
	}
	r.scale = device.TimeScale()
	return device, service.Reply{}, true
}

func isWebURL(url string) bool {
	scheme := observe.LinkScheme(url)
	if scheme != "http" && scheme != "https" {
		return false
	}
	_, rest, _ := strings.Cut(url, ":")
	rest, ok := strings.CutPrefix(rest, "//")
	if !ok {
		return false
	}
	authority := rest
	if at := strings.IndexAny(rest, "/?#"); at >= 0 {
		authority = rest[:at]
	}
	_, host, _ := cutAfterLast(authority, "@")
	hostName, port := host, ""
	if strings.HasPrefix(host, "[") {
		end := strings.IndexByte(host, ']')
		if end < 0 {
			return false
		}
		hostName = host[1:end]
		if address, err := netip.ParseAddr(hostName); err != nil || !address.Is6() {
			return false
		}
		if tail := host[end+1:]; strings.HasPrefix(tail, ":") {
			port = tail[1:]
		} else if tail != "" {
			return false
		}
	} else if strings.ContainsAny(host, "[]") {
		return false
	} else if name, p, found := strings.Cut(host, ":"); found {
		hostName, port = name, p
	}
	if hostName == "" {
		return false
	}
	if port != "" {
		n, err := strconv.Atoi(port)
		if err != nil || n < 1 || n > 65535 || strings.ContainsFunc(port, func(r rune) bool { return r < '0' || r > '9' }) {
			return false
		}
	}
	return true
}

func cutAfterLast(s, sep string) (before string, after string, found bool) {
	if i := strings.LastIndex(s, sep); i >= 0 {
		return s[:i], s[i+len(sep):], true
	}
	return "", s, false
}

// loadsPages says that the app is Safari, started so that it loads web pages.
func loadsPages(session *ports.URLSession) bool {
	return session.BundleID == safariBundle && session.WebPages
}

// waitSeconds is --wait as host seconds, refused before anything is opened when it is not 0.1 to 20 s of app time.
func (r *run) waitSeconds(value *string) (float64, *service.Failure) {
	return r.waitWithin(value, defaultWait, maxWait)
}

// waitWithin is --wait as host seconds (fallback when not given), refused when it is not minWait to most s of app time.
func (r *run) waitWithin(value *string, fallback, most float64) (float64, *service.Failure) {
	var given *schema.NumberOrText
	if value != nil && *value != "" {
		given = &schema.NumberOrText{Text: value}
	}
	app, f := r.duration(given, fallback, "--wait", true, false)
	if f != nil {
		return 0, f
	}
	if app < minWait-1e-9 || app > most+1e-9 {
		both := durationWords(app*1000) + " of app time"
		if r.scale != 1 {
			both = fmt.Sprintf("%s of app time = %s on the host at time scale %d", durationWords(app*1000), durationWords(app*1000*float64(r.scale)), r.scale)
		}
		text := "?"
		if value != nil {
			text = *value
		}
		return 0, fail("usage", fmt.Sprintf("--wait must be %s..%s of app time; %s is %s", durationWords(minWait*1000), durationWords(most*1000),
			observe.PyRepr(text), both)).With("limit_app_ms", encode([]float64{minWait * 1000, most * 1000})).With("app_ms", encode(observe.PyFloat(roundMillis(app*1000)))).With("wall_ms", encode(observe.PyFloat(roundMillis(app*1000*float64(r.scale))))).With("time_scale", encode(r.scale)).WithStep(gesture.TimeHelp())
	}
	return app * float64(r.scale), nil
}

// durationWords is frostline_core._dur_text: "%g ms" under a second, else "%g s".
func durationWords(ms float64) string {
	if ms < 1000 {
		return strconv.FormatFloat(roundMillis(ms), 'g', 6, 64) + " ms"
	}
	return strconv.FormatFloat(roundMillis(ms/1000), 'g', 6, 64) + " s"
}

// openURL opens a link in the app on the caller's device (a web link in Safari when the app takes none) and answers with the
// presentation that followed it.
func (v *Verbs) openURL(ctx context.Context, c *service.Request) (service.Reply, error) {
	r := v.begin(c, "device open-url")
	args, ok := service.TypedArguments(c.Args).(*schema.DeviceOpenUrlArgs)
	if !ok || args.Url == nil {
		return r.failed(fail("usage", "invalid device open-url arguments")), nil
	}
	url := *args.Url
	device, refused, ok := v.openedURL(ctx, c, r, "device open-url")
	if !ok {
		return refused, nil
	}
	defer device.Close()
	wait, f := r.waitSeconds(args.Wait) // before anything: a bad --wait opens nothing
	if f != nil {
		return r.failed(f), nil
	}
	web := isWebURL(url)
	live := device.Session()
	session := &live
	var notUniversal string // why an https link is not a universal link of the app, for the reply ("" when it was not asked)
	if web && observe.LinkScheme(url) == "https" && session.BundleID != safariBundle {
		if args.NoUniversal != nil && *args.NoUniversal {
			notUniversal = "--no-universal"
		} else {
			target := v.universalLink(ctx, device, session, url)
			if target.elsewhere != nil {
				return r.failed(target.elsewhere), nil
			}
			if target.why == "" || target.conflict {
				return v.continueActivity(ctx, r, device, session, url, &target, wait, args.InlinePng != nil && *args.InlinePng), nil
			}
			notUniversal = target.why
		}
	}
	if web {
		var switched *service.Failure
		if device, session, switched = v.inSafari(ctx, c, r, device, session, url); switched != nil {
			return r.failed(switched), nil
		}
		defer device.Close()
	}
	if exited, record := device.AppExited(ctx); exited { // no observer left to hand the link to: asking would only time out
		return r.failed(urlAppGone(session, record)), nil
	}
	scheme := observe.LinkScheme(url)
	if scheme == "" {
		return r.failed(fail("usage", "Use a URL with a scheme and no literal whitespace (at most 4096 bytes).").With("delivered", encode(false))), nil
	}
	if !slices.Contains(session.Schemes, scheme) && (!web || !loadsPages(session)) {
		return r.failed(fail("usage", "The installed app does not register this URL scheme.").With("url_schemes", encode(session.Schemes)).With("delivered", encode(false))), nil
	}
	returned, f := inFront(ctx, r.clock, device)
	if f != nil {
		return r.failed(f.With("delivered", encode(false))), nil
	}
	before, haveBefore := device.Presented(ctx)
	reply, err := device.Ask(ctx, "open-url", url, urlAskTimeout, true)
	if err != nil {
		return r.failed(readFailure(err).With("delivered", encode(nil))), nil
	}
	var answer struct {
		Delivered any    `json:"delivered"`
		Status    string `json:"status"`
	}
	_ = json.Unmarshal(reply, &answer)
	if answer.Status != "ok" || answer.Delivered != true {
		declined := answer.Delivered == false
		message, step := "The observer did not acknowledge the URL.", oldKitNext
		var delivered any
		if declined {
			message, step, delivered = "UIKit declined the URL.", nextstep.Frostline("status"), false
		}
		return r.failed(fail("unsupported", message).With("delivered", encode(delivered)).With("url_schemes", encode(session.Schemes)).WithStep(step)), nil
	}
	frame := v.frameAfter(ctx, device, before, haveBefore, web, wait, args.InlinePng != nil && *args.InlinePng)
	if exited, record := device.AppExited(ctx); frame == nil && exited {
		return r.failed(urlAppGone(session, record)), nil
	}
	if err := device.Check(ctx); err != nil {
		return r.failed(readFailure(err)), nil
	}
	out := newObject().set("ok", true).set("delivered", true).set("scheme", scheme)
	if returned {
		out.set("foreground", true)
	}
	if notUniversal != "" {
		out.set("universal_link", false).set("universal_why", notUniversal)
	}
	if frame == nil {
		r.way(out.set("frame", nil), lookFirst("the link was opened"))
	} else {
		out.set("frame", frame)
	}
	return r.finish(out), nil
}

// universalTarget is where an https link goes as a universal link: the app on the screen with the entry that matched, or a
// refusal (only another app claims it), or Safari, and why. conflict says why reports another app's claim on a link the screen's
// app kept, not a missing claim.
type universalTarget struct {
	why       string
	elsewhere *service.Failure
	link      observe.AppLink
	conflict  bool
}

// applinksAnswerMax bounds the observer's applinks answer before it is parsed: AppLinksMax entries of AppLinkEntryMax bytes, their
// quotes and commas, and the status around them.
const applinksAnswerMax = observe.AppLinksMax*(observe.AppLinkEntryMax+8) + 256

// universalLink asks the app's observer for the app's associated domains, records them, and matches the link against them and
// against every installed app whose claim is recorded (observe.UniversalApp). Each list is the app's own unverified word (no site
// association file is fetched), bounded and checked for shape (observe.AppLinks): another app's claim never takes the link from
// the app on the screen, and is only reported.
func (v *Verbs) universalLink(ctx context.Context, device ports.URLDevice, session *ports.URLSession, url string) universalTarget {
	reply, err := device.Ask(ctx, "applinks", "", urlAskTimeout, true)
	var answer struct {
		Status   string   `json:"status"`
		Applinks []string `json:"applinks"`
	}
	if err != nil || len(reply) > applinksAnswerMax || json.Unmarshal(reply, &answer) != nil || answer.Status != "ok" {
		return universalTarget{why: "the app's observer did not report its associated domains (a kit before universal links)"}
	}
	links := observe.AppLinks(answer.Applinks)
	apps := []observe.AppClaim{{Bundle: session.BundleID, Links: links}}
	if v.Claims != nil {
		entries := make([]string, len(links))
		for i, l := range links {
			entries[i] = l.Entry
		}
		_ = v.Claims.Record(ctx, session.BundleID, entries) // unrecorded, this app's claim is only unknown to the next app's link
		installed, listErr := v.Claims.Installed(ctx)
		if listErr != nil {
			installed = nil // the registry cannot be read: the app on the screen decides alone
		}
		for _, app := range installed {
			switch {
			case app.Bundle == session.BundleID:
				apps[0].Installed = app.Installed
			case app.Entries != nil:
				apps = append(apps, observe.AppClaim{Bundle: app.Bundle, Installed: app.Installed, Links: observe.AppLinks(app.Entries)})
			}
		}
	}
	link, claimed, rival, rivalEntry := observe.UniversalApp(url, apps)
	other := ""
	if rival > 0 {
		other = fmt.Sprintf("%s also claims this link (%s), an unverified claim: Frostline trusts each app's own entitlement and "+
			"fetches no site association file", apps[rival].Bundle, rivalEntry.Entry)
	}
	switch {
	case claimed:
		return universalTarget{link: link, why: other, conflict: other != ""}
	case rival > 0:
		return universalTarget{elsewhere: fail("usage", "The app on the screen does not claim this link. "+other+", so it opens in "+
			"no app.").With("delivered", encode(false)).With("universal_link", encode(false)).With("universal_why", encode(other)).
			With("universal_app", encode(apps[rival].Bundle)).With("applink", encode(rivalEntry.Entry)).
			WithStep(inSafariNext(url))}
	case len(links) == 0:
		return universalTarget{why: "the app declares no applinks: associated domain"}
	}
	return universalTarget{why: "no applinks: entry of the app matches this link's host and port"}
}

// continueActivity opens an https link in the app as a universal link: the display host hands the app's scene a browsing-web
// user activity for it, as a device does once it verified the domain (Frostline fetches no apple-app-site-association file,
// trusting the app's own entitlement). The reply is open-url's, with universal_link and the entry that matched.
func (v *Verbs) continueActivity(ctx context.Context, r *run, device ports.URLDevice, session *ports.URLSession, url string, target *universalTarget, wait float64, inline bool) service.Reply {
	link := target.link
	if exited, record := device.AppExited(ctx); exited {
		return r.failed(urlAppGone(session, record))
	}
	returned, f := inFront(ctx, r.clock, device)
	if f != nil {
		return r.failed(f.With("delivered", encode(false)).With("universal_link", encode(true)))
	}
	before, haveBefore := device.Presented(ctx)
	state, err := device.ContinueActivity(ctx, session.BundleID, url, urlAskTimeout)
	if err != nil {
		return r.failed(readFailure(err).With("delivered", encode(nil)).With("universal_link", encode(true)))
	}
	if state.Outcome != "sent" {
		message, step := "The display host did not hand the link to the app ("+state.Outcome+").", inSafariNext(url)
		switch state.Outcome {
		case "unsupported":
			message = "The installed iOS runtime has no activity-continuation action, so a universal link cannot be delivered."
		case "not-running":
			message, step = "The app is not running on the device.", relaunch
		}
		return r.failed(fail("unsupported", message).With("delivered", encode(false)).With("universal_link", encode(true)).
			With("applink", encode(link.Entry)).With("outcome", encode(state.Outcome)).WithStep(step))
	}
	frame := v.frameAfter(ctx, device, before, haveBefore, false, wait, inline)
	if exited, record := device.AppExited(ctx); frame == nil && exited {
		return r.failed(urlAppGone(session, record))
	}
	if err := device.Check(ctx); err != nil {
		return r.failed(readFailure(err))
	}
	out := newObject().set("ok", true).set("delivered", true).set("scheme", "https").set("universal_link", true).set("applink", link.Entry)
	if returned {
		out.set("foreground", true)
	}
	if target.why != "" {
		out.set("universal_why", target.why) // another installed app claims the link too, and this one won it
	}
	if frame == nil {
		r.way(out.set("frame", nil), lookFirst("the link was handed to the app"))
	} else {
		out.set("frame", frame)
	}
	return r.finish(out)
}

// inFront brings an app that `device home` sent to the background to the front before it is handed a link: the system switches to the
// app that opens one, and a link that lands behind the home screen shows nobody anything. returned says that it did. A locked device
// stays locked: the link waits behind the lock, as on a phone.
func inFront(ctx context.Context, clock Clock, device ports.URLDevice) (returned bool, f *service.Failure) {
	if device.Scene(ctx) != ports.SceneHome {
		return false, nil
	}
	_, f = foregroundAndWait(ctx, clock, device)
	return f == nil, f
}

// inSafari moves a web link to Safari when the foreground app is not a browser and registers no web scheme: the foreground
// session is stopped and Safari started on the same device. The device that answers is the one now up.
func (v *Verbs) inSafari(ctx context.Context, c *service.Request, r *run, device ports.URLDevice, session *ports.URLSession, url string) (ports.URLDevice, *ports.URLSession, *service.Failure) {
	safari := session.BundleID == safariBundle
	switch {
	case loadsPages(session):
		return device, session, nil
	case !safari && slices.Contains(session.Schemes, observe.LinkScheme(url)):
		return device, session, nil
	}
	// The call keeps the device it holds until Safari is up: closed only after the switch, so no other call opens one in between.
	if v.Browser == nil {
		return device, session, fail("unsupported", "The installed iOS runtime does not provide Safari.").With("delivered", encode(false))
	}
	if provided, known := v.Browser.Provided(ctx); known && !provided {
		return device, session, fail("unsupported", "The installed iOS runtime does not provide Safari.").With("delivered", encode(false))
	}
	busy := func() *service.Failure {
		return fail("busy", "The foreground app changed while opening the URL.").With("delivered", encode(false))
	}
	// Safari takes the place of the session's launch: a stop that names that launch (its caller's teardown) stops Safari.
	continued := service.Continuing(ctx, service.Continued{Sessions: append([]string{session.ID}, session.Lineage...)})
	started, refusal := v.Browser.Switch(continued, c, session)
	if refusal != nil {
		if refusal.Stopped {
			return device, session, busy()
		}
		class, message := refusal.Class, refusal.Message
		if class == "" {
			class = "launch-failed"
		}
		if message == "" {
			message = "Safari did not start."
		}
		return device, session, service.StepFailure(class, message).With("delivered", encode(false))
	}
	device.Close()
	next, err := v.URL(ctx, model.DeviceID(c.Device))
	if err != nil || next == nil {
		return device, session, busy()
	}
	current := next.Session()
	if current.ID != started || current.BundleID != safariBundle {
		next.Close()
		return device, session, busy()
	}
	r.scale = next.TimeScale()
	return next, &current, nil
}

// urlAppGone is frostline_errors.app_gone: when Frostline itself ended the app the answer says so, and an abort's reason the supervisor
// recorded is the message (density-5), as in Python.
func urlAppGone(session *ports.URLSession, record []byte) *service.Failure {
	name, runText := "the app", "None"
	var run any
	if session.Name != "" {
		name = session.Name
	}
	if session.Run != "" {
		run, runText = session.Run, session.Run
	}
	if end := observe.ReadAppEnd(record); end.KilledBy != "" {
		return fail("gone", fmt.Sprintf("%s is not running: %s (run record %s)", name, end.Text("its process exited while the session stayed up"), runText)).
			With("why", encode("app-exited")).With("killed_by", encode(end.KilledBy)).With("run", encode(run)).WithStep(end.Next)
	}
	if abortReason := observe.AbortReason(record); abortReason != "" {
		return fail("gone", fmt.Sprintf("%s is not running: %s (run record %s)", name, observe.AbortedText(abortReason), runText)).With("why", encode("app-exited")).
			With("abort_reason", encode(abortReason)).With("run", encode(run)).WithStep(afterExit)
	}
	return fail("gone", fmt.Sprintf("%s is not running: its process exited while the session stayed up (run record %s)", name, runText)).With("why", encode("app-exited")).With("run", encode(run)).WithStep(afterExit)
}

// frameAfter waits up to wait host seconds for the display to present a frame after the link was handed over, and describes it.
// A web link counts the page already on screen when the display has presented before: reloading the same page can leave the
// acknowledged display unchanged. nil is no frame in time (a download first, an app busy loading), not a failure.
func (v *Verbs) frameAfter(ctx context.Context, device ports.URLDevice, before ports.Presented, haveBefore, web bool, wait float64, inline bool) *object {
	if !haveBefore {
		return nil
	}
	deadline := v.Clock.Now().Add(time.Duration(wait * float64(time.Second)))
	for {
		now, ok := device.Presented(ctx)
		if ok && (now.Count > before.Count || web && now.Count == before.Count && before.Count > 0) {
			if shot, err := device.PNG(ctx); err == nil {
				if cfg, perr := png.DecodeConfig(bytes.NewReader(shot)); perr == nil {
					frame := newObject().set("present_count", now.Count).set("present_ns", now.AtNS)
					skipped := uint64(0)
					if now.Count > before.Count+1 {
						skipped = now.Count - before.Count - 1
					}
					frame.set("skipped", skipped).set("w", cfg.Width).set("h", cfg.Height)
					if inline {
						if len(shot) <= inlinePNGLimit {
							frame.set("png_b64", base64.StdEncoding.EncodeToString(shot))
						} else {
							frame.set("png_omitted", "size-limit")
						}
					}
					return frame
				}
			}
		}
		left := deadline.Sub(v.Clock.Now())
		if left <= 0 || ctx.Err() != nil {
			return nil
		}
		_ = device.AwaitPresent(ctx, max(before.Count, now.Count), min(left, 250*time.Millisecond))
	}
}

// netNative is `net`: probe acts on the caller's live device, status reads the box's forward records. Each action reads its own
// arguments; the scope of each is the catalog's.
func (v *Verbs) netNative() service.Native {
	forward := &Forward{Host: v.Forwards, Clock: v.Clock}
	handle := func(ctx context.Context, c *service.Request) (service.Reply, error) {
		switch service.TypedArguments(c.Args).(type) {
		case *schema.NetProbeArgs:
			return v.netProbe(ctx, c)
		case *schema.NetStatusArgs:
			if v.Forwards != nil {
				return forward.Status(ctx, c)
			}
		case *schema.NetCallsArgs:
			return v.netCalls(ctx, c)
		case *schema.NetFakeArgs:
			return v.netFake(ctx, c)
		case *schema.NetClearArgs:
			return v.netClear(ctx, c)
		case *schema.NetRecordArgs:
			return v.netRecord(ctx, c)
		case *schema.NetReplayArgs:
			return v.netReplay(ctx, c)
		}
		return v.begin(c, "net").failed(fail("usage", "net takes calls, fake, clear, record, replay, probe URL or status; net forward runs on the machine that holds the backend")), nil
	}
	return service.Native{Name: "net", Handle: handle, Repeat: service.Converges}
}
