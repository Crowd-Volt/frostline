package main

import (
	"context"
	"os"

	"frostline/adapters/hostfacts"
	"frostline/domain/model"
	"frostline/domain/status"
	"frostline/ports"
	"frostline/service/authz"
)

// statusDeps are the host facts status and the late read gate read (ports.StatusHost). Tests replace them.
type statusDeps struct {
	session  func(ctx context.Context, device, account string) (hostfacts.StatusSession, error)
	liveness func(pid int, id string) status.Liveness
	limits   func(ctx context.Context, run string, appRun, frames model.GuestPath) (hostfacts.RunLimitsResult, error)
	kit      func() *string
	facts    authz.Facts
}

var _ ports.StatusHost = statusDeps{}

func (d statusDeps) Session(ctx context.Context, device, account string) (ports.StatusSession, error) {
	return d.session(ctx, device, account)
}
func (d statusDeps) Liveness(pid int, id string) status.Liveness { return d.liveness(pid, id) }
func (d statusDeps) Limits(ctx context.Context, run string, appRun, frames model.GuestPath) (ports.RunLimitsResult, error) {
	return d.limits(ctx, run, appRun, frames)
}
func (d statusDeps) Kit() *string { return d.kit() }

func newStatusDeps(home, state string, facts hostfacts.Host, sessions hostfacts.SessionBook) statusDeps {
	cache := hostfacts.NewLimitCache() // per run, how far its logs were read (REVIEW-1595 B2)
	uid := uint32(os.Getuid())         //nolint:gosec // the service's own id
	host := facts                      // with its ownership store: ReadStatusSession reads the run owner there
	host.State = state
	return statusDeps{
		session:  (&hostfacts.StatusReads{State: state, Owners: facts.Owners, Sessions: sessions}).ReadStatusSession,
		liveness: hostfacts.SupervisorLiveness,
		limits: func(ctx context.Context, run string, appRun, frames model.GuestPath) (hostfacts.RunLimitsResult, error) {
			return host.RunLimits(ctx, run, appRun, frames, uid, cache)
		},
		kit:   func() *string { return hostfacts.KitRelease(home) },
		facts: facts,
	}
}
