package observeverbs

import (
	"context"
	"fmt"
	"io"
	"slices"
	"strings"
	"time"

	"frostline/api/wire"
	"frostline/domain/netcalls"
	"frostline/domain/nextstep"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// netRecord captures the running app's recorded HTTP responses into a deterministic cassette file
// (`frostline.cassette/1`) for `frostline net replay`.
func (v *Verbs) netRecord(ctx context.Context, c *service.Request) (service.Reply, error) {
	r := v.begin(c, "net record")
	args, ok := service.TypedArguments(c.Args).(*schema.NetRecordArgs)
	if !ok {
		return r.failed(fail("usage", "invalid net record arguments")), nil
	}
	usage := func(message string) service.Reply {
		return r.failed(fail("usage", "net record: "+message).WithStep(nextstep.Help("net record")))
	}
	outPath := strings.TrimSpace(said(args.Out))
	if outPath == "" {
		return usage("give the output cassette path (or - for stdout)"), nil
	}
	opts := netcalls.RecordOptions{
		URL:              said(args.Url),
		Match:            said(args.Match),
		IncludeMutations: args.IncludeMutations != nil && *args.IncludeMutations,
		IncludeErrors:    args.IncludeErrors != nil && *args.IncludeErrors,
	}
	if _, err := netcalls.NormalizeMatch(opts.Match); err != nil {
		return usage(err.Error()), nil
	}
	if opts.URL != "" {
		if _, err := (&netcalls.Ask{URL: opts.URL, Status: 200}).Fake(); err != nil {
			return usage("--url: " + err.Error()), nil
		}
	}

	defer v.Waiting.turn(c)()
	phone, refused := v.netOpen(ctx, c, r, "net record")
	if refused != nil {
		return r.failed(refused), nil
	}
	defer phone.close()
	switch {
	case phone.device == nil:
		if f := v.noneOpen(ctx, c, &ports.ReadError{Kind: ports.ReadNoSession}); f != nil {
			return r.failed(f), nil
		}
		return r.failed(readFailure(&ports.ReadError{Kind: ports.ReadNoSession})), nil
	case phone.ended:
		_, record := phone.device.AppExited(ctx)
		session := phone.device.Session()
		return r.failed(urlAppGone(&session, record)), nil
	}
	book, err := phone.book(ctx)
	if err != nil {
		return r.failed(hostFailure(err)), nil
	}
	if raw, readErr := phone.device.NetBook(ctx); readErr == nil && (raw == nil || book.Off) {
		book.Off = false
		if err = phone.save(ctx, &book); err != nil {
			return r.failed(hostFailure(err)), nil
		}
	}
	if phone.joined {
		if _, refused = phone.ask(ctx, "net-load", ""); refused != nil {
			return r.failed(refused), nil
		}
	}

	seen, refused := phone.ask(ctx, "net-calls", "")
	if refused != nil {
		return r.failed(refused), nil
	}
	full := make([]netcalls.Full, 0, len(seen.Calls))
	for i := range seen.Calls {
		call := &seen.Calls[i]
		if !call.Done || call.URL == "" {
			full = append(full, netcalls.Full{Call: *call})
			continue
		}
		one, wrong := phone.ask(ctx, "net-call", fmt.Sprintf("%d %d", call.N, call.Leg))
		if wrong != nil {
			return r.failed(wrong), nil
		}
		if one.Call != nil {
			full = append(full, *one.Call)
		}
	}

	now := time.Now
	if v.Clock.Now != nil {
		now = v.Clock.Now
	}
	cassette, summary, err := netcalls.BuildCassette(full, opts, now())
	if err != nil {
		return usage(err.Error()), nil
	}
	encoded, err := cassette.Encode()
	if err != nil {
		return r.failed(fail("device-failed", err.Error())), nil
	}
	if outPath == "-" {
		if c.Stdout == nil {
			return r.failed(fail("device-failed", "net record: cannot stream cassette to stdout")), nil
		}
		if _, err = c.Stdout.Write(encoded); err != nil {
			return r.failed(fail("device-failed", "net record: "+err.Error())), nil
		}
	} else {
		if c.Artifact == nil {
			return r.failed(fail("device-failed", "net record: cannot deliver the cassette file")), nil
		}
		file, terr := temp(encoded)
		if terr != nil {
			return r.failed(fail("device-failed", "net record: "+terr.Error())), nil
		}
		defer func() { _ = file.Close() }()
		if _, serr := file.Seek(0, io.SeekStart); serr != nil {
			return r.failed(fail("device-failed", "net record: "+serr.Error())), nil
		}
		if aerr := c.Artifact(wire.Artifact{Name: "out", Kind: wire.ArtifactFile, Size: int64(len(encoded)), Mode: 0o600}, file); aerr != nil {
			return r.failed(fail("device-failed", "net record: "+aerr.Error())), nil
		}
	}

	out := newObject().
		set("ok", true).
		set("out", outPath).
		set("format", netcalls.CassetteFormat).
		set("recorded", summary.Recorded).
		set("bytes", len(encoded)).
		set("match", summary.Match)
	skipped := summary.SkippedIncomplete + summary.SkippedError + summary.SkippedMutation +
		summary.SkippedFiltered + summary.SkippedTruncated + summary.SkippedLimit
	if skipped > 0 {
		out.set("skipped", skipped)
	}
	if summary.Replaced > 0 {
		out.set("deduplicated", summary.Replaced)
	}
	veil := netcalls.NewVeil(nil)
	if not := seen.NotSeen(veil); len(not) != 0 {
		out.set("not_seen", not)
	}
	if summary.Recorded == 0 && !seen.FromStart {
		r.way(out, nextstep.Frostline("relaunch").Hint("recording just began; relaunch the app, walk its screens, then run net record again"))
	} else if summary.Recorded > 0 && outPath != "-" {
		r.way(out, nextstep.Frostline("net", "replay", outPath, "--strict").Hint("replay this snapshot deterministically with unmatched requests blocked"))
	}
	return r.finish(out), nil
}

// netReplay installs a recorded cassette (`frostline.cassette/1`) into the device's fake book.
func (v *Verbs) netReplay(ctx context.Context, c *service.Request) (service.Reply, error) {
	r := v.begin(c, "net replay")
	args, ok := service.TypedArguments(c.Args).(*schema.NetReplayArgs)
	if !ok {
		return r.failed(fail("usage", "invalid net replay arguments")), nil
	}
	usage := func(message string) service.Reply {
		return r.failed(fail("usage", "net replay: "+message).WithStep(nextstep.Help("net replay")))
	}
	opts := netcalls.ReplayOptions{
		Match:  said(args.Match),
		Strict: args.Strict != nil && *args.Strict,
		Keep:   args.Keep != nil && *args.Keep,
	}
	if opts.Match != "" {
		if _, err := netcalls.NormalizeMatch(opts.Match); err != nil {
			return usage(err.Error()), nil
		}
	}
	if c.InputFile == nil {
		return usage("the cassette file was not sent with the call"), nil
	}
	raw, err := io.ReadAll(io.LimitReader(c.InputFile, netcalls.CassetteMaxBytes+1))
	if err != nil {
		return usage("the cassette file could not be read"), nil
	}
	if len(raw) > netcalls.CassetteMaxBytes {
		return usage(fmt.Sprintf("cassette file exceeds %d MiB", netcalls.CassetteMaxBytes>>20)), nil
	}
	cassette, err := netcalls.ParseCassette(raw)
	if err != nil {
		return usage(err.Error()), nil
	}

	defer v.Waiting.turn(c)()
	phone, refused := v.netOpen(ctx, c, r, "net replay")
	if refused != nil {
		return r.failed(refused), nil
	}
	defer phone.close()
	book, err := phone.book(ctx)
	if err != nil {
		return r.failed(hostFailure(err)), nil
	}
	prev := book
	prev.Fakes = slices.Clone(book.Fakes)
	applied, err := netcalls.ApplyCassette(&book, cassette, opts)
	if err != nil {
		return r.failed(fail("usage", "net replay: "+err.Error()).WithStep(nextstep.Frostline("net", "clear"))), nil
	}
	if err = phone.save(ctx, &book); err != nil {
		return r.failed(hostFailure(err)), nil
	}

	out := newObject().
		set("ok", true).
		set("loaded", applied.Loaded).
		set("strict", applied.Strict).
		set("match", applied.Match)
	if applied.Cleared > 0 {
		out.set("cleared", applied.Cleared)
	}
	if phone.device == nil {
		return r.finish(r.way(out.set("in_force", "from the app's first call after up"), nextstep.Frostline("up").Hint("the app replays the snapshot from its first call"))), nil
	}
	if phone.ended {
		return r.finish(r.way(out.set("in_force", "from the app's next start"), relaunch)), nil
	}
	seen, refused := phone.ask(ctx, "net-load", "")
	if refused != nil {
		return r.failed(refused), nil
	}
	if !seen.CanFake() {
		return r.failed(fail("unsupported", "This iOS runtime's networking is not the one the fakes were built for, so the app would not meet the cassette.").WithStep(oldKitNext)), nil
	}
	if len(seen.Refused) != 0 {
		if saveErr := phone.save(ctx, &prev); saveErr != nil {
			return r.failed(hostFailure(saveErr)), nil
		}
		return r.failed(fail("usage", "net replay: iOS refused one or more URL patterns from the cassette").WithStep(nextstep.Help("net replay"))), nil
	}
	out.set("in_force", "now")
	return r.finish(r.way(out, nextstep.Frostline("relaunch").
		Hint("the app replays the cassette on every new request; relaunch to reload from the snapshot cleanly"))), nil
}
