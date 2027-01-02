package observeverbs

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"strconv"
	"strings"
	"time"

	"frostline/api/wire"
	"frostline/domain/cpuprofile"
	"frostline/domain/nextstep"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// `device profile [SECONDS|start|stop|status]`: which of the app's functions use the CPU, and what held its main thread up. The observer
// that the runtime loads into every app looks at the threads that run, some times a second, inside the app
// (runtime/linux-ui-observer/cpu_profile.m); nobody asked: no thread looks. So an app needs no change and no build of its own.

const (
	profileSeconds    = 5.0
	profileSecondsMax = 120.0 // of a call that waits for its answer
	profileStartMax   = 600.0 // between start and stop: the sampler ends by itself then and keeps what it saw
	profileRate       = 50
	profileRateMax    = 250
	profileAskWait    = 10 * time.Second
	profileStopWait   = time.Minute      // it finds the names of all functions then
	profileSpare      = 30 * time.Second // that the sampler goes on for when nobody comes to stop it
	profileShown      = 15               // functions of an answer in words
)

// profileAsk is what a call wants.
type profileAsk struct {
	word    string // "" (look for seconds and answer), start, stop or status
	seconds float64
	rate    int64
}

func profileAskOf(args *schema.DeviceProfileArgs) (profileAsk, string) {
	ask := profileAsk{word: said(args.Change), seconds: profileSeconds, rate: profileRate}
	most := profileSecondsMax
	given := args.Seconds
	if number, err := strconv.ParseFloat(ask.word, 64); err == nil {
		if given != nil {
			return profileAsk{}, "give the seconds once"
		}
		ask.word, given = "", &number
	}
	switch ask.word {
	case "":
	case "start":
		ask.seconds, most = profileStartMax, profileStartMax
	case "stop", "status":
		if given != nil || args.Rate != nil {
			return profileAsk{}, "--seconds and --rate belong to the call that begins: device profile start --rate 100"
		}
	default:
		return profileAsk{}, "device profile takes a number of seconds, start, stop or status: device profile 5"
	}
	if given != nil {
		if ask.seconds = *given; !(ask.seconds >= 1 && ask.seconds <= most) {
			return profileAsk{}, fmt.Sprintf("the seconds are 1 to %g here (a longer one: device profile start, at most %g)", most, profileStartMax)
		}
	}
	if args.Rate != nil {
		if ask.rate = *args.Rate; ask.rate < 1 || ask.rate > profileRateMax {
			return profileAsk{}, fmt.Sprintf("--rate is 1 to %d looks a second", profileRateMax)
		}
	}
	if args.Out != nil && (ask.word == "start" || ask.word == "status") {
		return profileAsk{}, "--out belongs to the call that answers: device profile stop --out app.folded"
	}
	return ask, ""
}

// cpuProfile looks at the app's threads.
func (v *Verbs) cpuProfile(ctx context.Context, c *service.Request) (service.Reply, error) {
	r := v.begin(c, "device profile")
	args, ok := service.TypedArguments(c.Args).(*schema.DeviceProfileArgs)
	if !ok {
		return r.failed(fail("usage", "invalid device profile arguments")), nil
	}
	ask, wrong := profileAskOf(args)
	if wrong != "" {
		return r.failed(fail("usage", wrong).WithStep(nextstep.Help("device profile"))), nil
	}
	device, refused, ok := v.openedURL(ctx, c, r, "device profile")
	if !ok {
		return refused, nil
	}
	defer device.Close()
	session := device.Session()
	if session.UnderTest { // the test's runner would answer, not the app that the test drives
		return r.failed(fail("unsupported", "A UI test runs on this device: device profile would look at the test's runner. Start the app with frostline up for it.").
			WithStep(nextstep.Help("device profile"))), nil
	}
	if exited, record := device.AppExited(ctx); exited {
		return r.failed(urlAppGone(&session, record)), nil
	}
	if ask.word == "status" {
		_, running, f := profileSay(ctx, device, "profile-status", "", profileAskWait)
		if f != nil {
			return r.failed(f), nil
		}
		return r.finish(newObject().set("ok", true).set("running", running)), nil
	}
	if ask.word != "stop" {
		limit := ask.seconds
		if ask.word == "" {
			limit += profileSpare.Seconds()
		}
		if _, _, f := profileSay(ctx, device, "profile-start", fmt.Sprintf("%d %g", ask.rate, limit), profileAskWait); f != nil {
			return r.failed(f), nil
		}
		if ask.word == "start" {
			return r.finish(r.way(newObject().set("ok", true).set("running", true).set("rate", ask.rate).set("at_most_s", ask.seconds),
				nextstep.Frostline("device", "profile", "stop").Hint("after what is slow was done"))), nil
		}
		if err := v.Clock.Wait(ctx, time.Duration(ask.seconds*float64(time.Second))); err != nil { // the call was cut off: nobody wants what the sampler sees
			_, _, _ = profileSay(context.WithoutCancel(ctx), device, "profile-stop", "", profileAskWait)
			return r.failed(readFailure(err)), nil
		}
	}
	raw, _, f := profileSay(ctx, device, "profile-stop", "", profileStopWait)
	if f != nil {
		if exited, record := device.AppExited(ctx); exited {
			f = urlAppGone(&session, record)
		}
		return r.failed(f), nil
	}
	return r.profiled(c, raw, said(args.Out)), nil
}

// profileSay sends the app's sampler one command.
func profileSay(ctx context.Context, device ports.URLDevice, verb, argument string, wait time.Duration) (raw json.RawMessage, running bool, f *service.Failure) {
	raw, err := device.Ask(ctx, verb, argument, wait, true) // forget: the names of the app's functions do not stay in the device's folder
	if err != nil {
		return nil, false, readFailure(err)
	}
	var said struct {
		Status  string `json:"status"`
		Running bool   `json:"running"`
	}
	_ = json.Unmarshal(raw, &said)
	stop := nextstep.Frostline("device", "profile", "stop")
	switch said.Status {
	case "ok":
		return raw, said.Running, nil
	case "running":
		return nil, true, fail("busy", "A profile of this app runs already; nothing was done.").WithStep(stop.Hint("its answer"))
	case "not-running":
		return nil, false, fail("not-found", "No profile of this app runs (a relaunch ends one without an answer).").
			WithStep(nextstep.Frostline("device", "profile", "start").Or(nextstep.Frostline("device", "profile")))
	case "threads-unknown", "no-memory", "no-thread":
		return nil, false, fail("device-failed", "The app could not be looked at ("+said.Status+"); nothing was done.")
	default:
		return nil, false, fail("unsupported", "The app's observer cannot profile.").WithStep(oldKitNext)
	}
}

// profiled is the answer, and its chains in the caller's file.
func (r *run) profiled(c *service.Request, raw []byte, out string) service.Reply {
	report, err := cpuprofile.Read(raw)
	if err != nil {
		return r.failed(fail("device-failed", err.Error()))
	}
	reply := newObject().set("ok", true).set("seconds", report.Seconds).set("cpu_seconds", report.CPUSeconds).set("looks", report.Looks).
		set("functions", report.Functions).set("stalls", report.Stalls).set("threads", report.Threads).set("system", report.System).set("inside", report.Inside)
	if report.FrostlineSeconds > 0 {
		reply.set("frostline_seconds", report.FrostlineSeconds)
	}
	if len(report.Notes) != 0 {
		reply.set("notes", report.Notes)
	}
	if out != "" {
		if f := deliver(c, report.Folded()); f != nil {
			return r.failed(f)
		}
		reply.set("out", out)
	}
	return r.finish(reply)
}

// deliver writes body to the file the caller named with --out.
func deliver(c *service.Request, body []byte) *service.Failure {
	if c.Artifact == nil {
		return fail("device-failed", "the file cannot be delivered to this caller")
	}
	file, err := temp(body)
	if err != nil {
		return fail("device-failed", err.Error())
	}
	defer func() { _ = file.Close() }()
	if _, err = file.Seek(0, io.SeekStart); err != nil {
		return fail("device-failed", err.Error())
	}
	if err = c.Artifact(wire.Artifact{Name: "out", Kind: wire.ArtifactFile, Size: int64(len(body)), Mode: 0o600}, file); err != nil {
		return fail("device-failed", err.Error())
	}
	return nil
}

// profileHuman is the answer in words.
func profileHuman(reply *object) string {
	var p cpuprofile.Report
	var out string
	var most float64
	running := false
	for key, into := range map[string]any{"seconds": &p.Seconds, "cpu_seconds": &p.CPUSeconds, "looks": &p.Looks, "functions": &p.Functions, "stalls": &p.Stalls,
		"threads": &p.Threads, "system": &p.System, "notes": &p.Notes, "out": &out, "running": &running, "at_most_s": &most} {
		_ = json.Unmarshal(reply.values[key], into)
	}
	switch {
	case most > 0:
		return fmt.Sprintf("✓ Looking at the app's threads, for %g s at most", most)
	case !reply.has("functions") && running:
		return "✓ A profile runs"
	case !reply.has("functions"):
		return "✓ No profile runs"
	}
	lines := []string{fmt.Sprintf("%g s, in which the app used %g s of CPU (%d looks)", p.Seconds, p.CPUSeconds, p.Looks)}
	if len(p.Functions) != 0 {
		lines = append(lines, "  itself     all  function (in 100 of the app's CPU time)")
	} else {
		lines = append(lines, "  none of the app's own functions was met at work")
	}
	for i := range p.Functions[:min(len(p.Functions), profileShown)] {
		f := &p.Functions[i]
		lines = append(lines, fmt.Sprintf("  %6.1f  %6.1f  %s", f.Itself, f.All, f.Name))
	}
	if more := len(p.Functions) - profileShown; more > 0 {
		lines = append(lines, fmt.Sprintf("  and %d more: --json has them", more))
	}
	for _, part := range []struct {
		name string
		of   []cpuprofile.Share
	}{{"iOS for itself", p.System}, {"threads", p.Threads}} {
		var named []string
		for _, s := range part.of[:min(len(part.of), 5)] {
			named = append(named, fmt.Sprintf("%s %g", s.Name, s.Share))
		}
		if len(named) != 0 {
			lines = append(lines, part.name+": "+strings.Join(named, ", "))
		}
	}
	for i := range p.Stalls {
		s := &p.Stalls[i]
		where := "in iOS's own functions"
		if s.In != "" {
			where = "in " + s.In
		}
		does := "worked"
		if s.Waits {
			does = "waited"
		}
		lines = append(lines, fmt.Sprintf("main thread stuck for %d ms at %.1f s: it %s %s", s.MS, float64(s.AtMS)/1000, does, where))
	}
	for _, note := range p.Notes {
		lines = append(lines, "note: "+note)
	}
	if out != "" {
		lines = append(lines, "every chain of callers: "+out+" (speedscope and flamegraph.pl read it)")
	}
	return strings.Join(lines, "\n")
}

// profileNatives are `device profile`, `device memory` and `device now-playing`.
//
// A press of `next` or `toggle` does not converge, as a shake or a push does not. Nobody of ours sends a call twice: the client sends one again only
// when the core closed the connection unread (cli/local Client.Call), the mailbox hands a command over once, and a core that starts again knows none.
func (v *Verbs) profileNatives() []service.Native {
	return []service.Native{{Name: "device profile", Handle: v.cpuProfile, Repeat: service.Converges}, {Name: "device memory", Handle: v.memory, Repeat: service.Converges},
		{Name: "device now-playing", Handle: v.nowPlaying, Repeat: service.Converges}}
}
