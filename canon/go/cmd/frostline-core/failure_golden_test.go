package main

import (
	"errors"
	"io"
	"testing"

	"frostline/api/wire"
	"frostline/service"
	"frostline/service/authz"
	"frostline/service/servicetest"
)

// TestEveryCoreRefusalAnswersAsItAlwaysDid pins what the refusals built in the core's own package print and return: the read gate's
// denial, the observations' errors, the blob, owner and enroll refusals.
func TestEveryCoreRefusalAnswersAsItAlwaysDid(t *testing.T) {
	t.Parallel()
	g := servicetest.NewGolden(t)
	for _, d := range []*authz.Denial{{Message: "that device belongs to alice"}, {Message: "no app is running", NotStarted: true}} {
		g.Both("gate/"+d.Message, func(c *service.Request) service.Reply { c.Verb = "look"; return service.ReadRefusal(c, d) })
	}
	for _, e := range []struct {
		name    string
		code    wire.Code
		message string
	}{
		{"no-session", wire.CodeNoSession, "no current device session"},
		{"stale", wire.CodeStaleSession, "the device session changed while observing"},
		{"deadline", wire.CodeDeadline, "the observation timed out"},
		{"busy", wire.CodeBusy, "the resident is busy"},
		{"device", wire.CodeDeviceFailure, "the resident could not observe the device"},
	} {
		g.Both("observe/"+e.name, func(c *service.Request) service.Reply {
			c.Verb = "look"
			return renderObservationFailure(c, observeError(e.code, e.message))
		})
	}
	g.Both("observe/next", func(c *service.Request) service.Reply {
		c.Verb = "look"
		return renderObservationFailure(c, observeNext(wire.CodeNoSession, "the device is relaunching", "no-session", "frostline wait-stable   (then try again)"))
	})
	g.Both("observe/evidence", func(c *service.Request) service.Reply {
		c.Verb = "screenshot"
		return renderObservationFailure(c, service.FailCode(wire.CodeEvidenceUnavailable, "the resident could not supply checked evidence").
			WithText("why", evidenceWhy(errors.New("read resident tree: boom"))).Outcome())
	})
	queued := 1500.0
	for _, state := range []string{"no-pickup", "blocked", "queued", "walking"} {
		g.Both("observe/stall-"+state, func(c *service.Request) service.Reply {
			c.Verb = "look"
			return renderObservationFailure(c, observerStallOutcome(&stallReport{ReadState: state, WaitedMS: 4100, QueuedMS: &queued}))
		})
	}
	g.Both("observe/stall-nil", func(c *service.Request) service.Reply {
		c.Verb = "look"
		return renderObservationFailure(c, observerStallOutcome(nil))
	})
	for _, e := range []struct {
		err  error
		name string
		code wire.Code
	}{
		{errors.New("usage: _owner get|set|clear|list KIND [NAME [OWNER]]"), "usage", wire.CodeUsage},
		{errOwnerCaller, "denied", wire.CodeDenied},
		{errors.New("the store failed"), "device", wire.CodeDeviceFailure},
	} {
		g.Both("owner/"+e.name, func(c *service.Request) service.Reply { return ownerRefusal(e.code, e.err) })
		g.Both("enroll/"+e.name, func(c *service.Request) service.Reply { return enrollRefusal(e.code, e.err) })
	}
	for _, blob := range []struct {
		err  error
		name string
	}{{errBlobMissing, "missing"}, {errBlobMismatch, "mismatch"}, {errBlobRange, "range"}, {errBlobBusy, "busy"}, {errBlobInput, "input"},
		{errBlobTooLarge, "toolarge"}, {errArchiveSpace, "space"}, {io.ErrUnexpectedEOF, "eof"}, {errBlobStall, "stall"}, {errBlobStore, "store"},
		{errors.New("boom"), "other"}} {
		g.Both("blob/"+blob.name, func(c *service.Request) service.Reply { return blobRefusal(blob.err) })
	}
	g.Check("failure_golden.json")
}
