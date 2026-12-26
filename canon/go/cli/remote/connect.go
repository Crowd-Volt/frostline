package remote

import (
	"context"
	"errors"
	"fmt"
	"io"
	"net"
	"net/netip"
	"strings"
	"time"

	"frostline/api/https"
	"frostline/domain/nextstep"
	"frostline/internal/sampler"
	"frostline/render"
)

// renewWithin is how near its end a connected context's token is renewed by the next `frostline connect`.
const renewWithin = 7 * 24 * time.Hour

// warmWaits are the pauses between redemptions while a box that has just been installed opens its token store (#3320): the
// invite is unused after each such refusal, so trying again is safe.
var warmWaits = []time.Duration{2 * time.Second, 4 * time.Second, 8 * time.Second, 15 * time.Second, 30 * time.Second}

// ConnectInput is one `frostline connect` on the laptop.
type ConnectInput struct {
	Say       io.Writer // what connect waits for is said here
	ConfigDir string
	Args      []string // the words after `connect`
	Build     https.Build
	Installer bool // the installer ran it: the box the client came from becomes the front's update origin
}

// Connected is what a connect did.
type Connected struct {
	Name    string
	Already bool // the saved context of this destination works and is not near its end: nothing was asked
	Stale   bool // this client is not the build the box pins: the next call updates it
}

// Connect connects this machine to the box the words name. It opens an ssh master (ssh asks what it needs on the terminal),
// asks the box over it for a one-use invite (`_connect grant`) and redeems it at once through `ssh -W`, so the code never
// leaves the ssh pipe; the context it saves reaches the box the same way from then on, and calls go to it. A context of the
// same destination whose token works and is not near its end is kept as it is. A failure that is not the box's answer to a
// login comes back as a *Failure, with the next step.
func Connect(ctx context.Context, in *ConnectInput) (Connected, error) {
	link, rest, err := ParseSSH(in.Args)
	if err != nil {
		return Connected{}, usage(strings.TrimPrefix(err.Error(), ErrContext.Error()+": "))
	}
	var name, device string
	for i := 0; i+1 < len(rest); i += 2 {
		if !ValidName(rest[i+1]) {
			return Connected{}, usage(rest[i] + " takes letters, digits and . _ -")
		}
		if rest[i] == "--name" {
			name = rest[i+1]
		} else {
			device = rest[i+1]
		}
	}
	store, err := OpenStore(in.ConfigDir, true)
	if err != nil {
		return Connected{}, usage(err.Error())
	}
	defer store.Close()
	old, name, problem := store.sameBox(&link, name)
	if problem != "" {
		return Connected{}, usage(problem)
	}
	if device == "" && old != nil {
		device = old.Device
	}
	if old != nil && device == old.Device && time.Until(time.Unix(old.Expires, 0)) > renewWithin {
		if rc, gerr := store.Get(old.Name); gerr == nil {
			if client, cerr := rc.newClient(rc.dir, rc.Token, in.Build); cerr == nil && client.Check(ctx) == nil {
				return Connected{Name: old.Name, Already: true}, nil
			}
		}
	}
	box, err := NewLink(&link, in.ConfigDir, netip.AddrPort{}, https.Pin{}, nil)
	if err != nil {
		return Connected{}, usage(err.Error())
	}
	onBox := func(words ...string) nextstep.Step { return nextstep.Program("ssh", append(link.Words(), words...)...) }
	if err = box.Master(ctx); err != nil {
		return Connected{}, &Failure{Kind: render.ClientUnreachable, Message: err.Error(), Next: onBox("true").Hint("ssh must log you in by itself"), Code: 1}
	}
	out, err := box.Run(ctx, "_connect", "grant", "--json")
	if err != nil {
		return Connected{}, &Failure{Kind: render.ClientPermission, Message: err.Error(), Next: onBox("frostline", "doctor"), Code: 1}
	}
	answer, where, err := ParseAnswer(out)
	if err != nil {
		return Connected{}, &Failure{Kind: render.ClientUsage, Message: err.Error(), Next: onBox("frostline", "version"), Code: 1}
	}
	inv, err := ParseInvite(answer.Invite)
	if err != nil || inv.Pin != where.Pin || inv.Port != int(where.Addr.Port()) || inv.Host != where.Addr.Addr().String() {
		return Connected{}, &Failure{Kind: render.ClientUsage, Message: "the box's answer does not hold together (its invite names another address or key)",
			Next: onBox("frostline", "doctor"), Code: 1}
	}
	c := &Context{Name: name, Device: device, SSH: &link}
	done, err := redeem(ctx, in.Say, store, c, inv, in.Build, in.Installer)
	if err == nil && in.Installer {
		if err = store.SetOrigin(&Origin{Core: c.Core, Context: c.Name, Seq: done.Seq}); err != nil {
			err = fmt.Errorf("%w: %w", err, ErrInviteSpent)
		}
	}
	if err != nil {
		return Connected{}, err
	}
	if old != nil && old.TokenName != "" && old.TokenName != c.TokenName {
		_, _ = box.Run(ctx, "token", "revoke", old.TokenName) // the token this one replaces; an ended one is gone already
	}
	if cur, _ := store.Current(); cur != c.Name {
		_ = store.Use(c.Name) // the box just connected is where calls go
	}
	return Connected{Name: c.Name, Stale: done.Stale}, nil
}

func (f *Failure) Error() string { return f.Message }

func usage(message string) *Failure {
	return &Failure{Kind: render.ClientUsage, Message: message, Next: nextstep.Help("connect"), Code: 2}
}

// redeem logs in with the invite, and tries again while a box that is still starting refuses it as unavailable: the invite is
// unused after such a refusal (#3320).
func redeem(ctx context.Context, say io.Writer, store *Store, c *Context, inv Invite, build https.Build, origin bool) (Enrolled, error) { //nolint:gocritic // hugeParam: the invite is read once
	backoff := sampler.Steps(sampler.Retry, warmWaits...)
	for try := 0; ; try++ {
		done, err := LoginInvite(ctx, store, c, inv, build, origin)
		var refused *https.RemoteError
		if err == nil || errors.Is(err, ErrInviteSpent) || !errors.As(err, &refused) || refused.Kind != https.KindUnavailable || try == len(warmWaits) {
			return done, err
		}
		if say != nil {
			_, _ = fmt.Fprintf(say, "the box is still starting (it could not open its token store yet); trying again in %s\n", warmWaits[try])
		}
		if werr := backoff.Wait(ctx); werr != nil {
			return done, err
		}
	}
}

// sameBox finds the saved context connect made for this destination (to keep or renew), and the name to save under: --name,
// else that context's, else the destination's host. A name another box already has is refused.
func (s *Store) sameBox(link *SSH, name string) (*Context, string, string) {
	list, _, err := s.List()
	if err != nil {
		return nil, "", err.Error()
	}
	var old *Context
	for i := range list {
		if list[i].SSH != nil && *list[i].SSH == *link && (name == "" || list[i].Name == name) {
			old = &list[i]
			break
		}
	}
	if name == "" && old != nil {
		name = old.Name
	}
	if name == "" {
		name = connectName(link.Dest)
	}
	for i := range list {
		if strings.EqualFold(list[i].Name, name) && (old == nil || list[i].Name != old.Name) {
			return nil, "", fmt.Sprintf("this machine already has a box named %s; pass --name NAME", name)
		}
	}
	return old, name, ""
}

// connectName is the host part of the destination, lowercased; "box" for an IPv6 literal, which is no name.
func connectName(dest string) string {
	host := dest
	if _, h, ok := strings.Cut(dest, "@"); ok {
		host = h
	}
	host = strings.ToLower(host)
	if ip := net.ParseIP(host); (ip != nil && ip.To4() == nil) || !ValidName(host) {
		return "box"
	}
	return host
}

// Forget removes a context. For a context connect made it first revokes the context's token on the box over ssh (when ssh
// gets in without asking anything) and ends its ssh master; revoked says whether the box took the revoke.
func (s *Store) Forget(ctx context.Context, name string) (Forgot, error) {
	rc, err := s.Get(name)
	if err != nil {
		return Forgot{}, err
	}
	var f Forgot
	if rc.SSH != nil {
		f.Connected = true
		if link, lerr := NewLink(rc.SSH, rc.dir, netip.AddrPort{}, https.Pin{}, nil); lerr == nil {
			if rc.TokenName != "" && link.Master(ctx) == nil {
				_, rerr := link.Run(ctx, "token", "revoke", rc.TokenName)
				f.Revoked = rerr == nil
			}
			link.Close(ctx)
		}
		if !f.Revoked {
			f.Left = stillValid(rc)
		}
	}
	return f, s.Remove(name)
}

// Forgot is what `context rm` did on the box: a connected context's token revoked there, or, when that could not happen (no
// network, a key that needs a terminal, a token with no name), what is still valid and the command that ends it.
type Forgot struct {
	Left      string // the sentence to show when a connected context's token was not revoked
	Connected bool
	Revoked   bool
}

// Removed is `context rm NAME`'s JSON answer.
type Removed struct {
	Revoked    *bool  `json:"revoked,omitempty"`
	Command    string `json:"cmd"`
	Name       string `json:"name"`
	NotRevoked string `json:"not_revoked,omitempty"`
	OK         bool   `json:"ok"`
}

// Answer is `context rm NAME`'s answer: the JSON and the line for a person.
func (f Forgot) Answer(name string) (answer Removed, said string) {
	said = "removed context " + name
	switch {
	case f.Revoked:
		said += " (its token on the box is revoked)"
	case f.Left != "":
		said += "; " + f.Left
	}
	var revoked *bool
	if f.Connected {
		revoked = &f.Revoked
	}
	return Removed{Revoked: revoked, Command: "context rm", Name: name, NotRevoked: f.Left, OK: true}, said
}

// stillValid names a connected context's token that is still valid on the box, until when, and the line that revokes it.
func stillValid(rc *Resolved) string {
	ssh := "ssh " + strings.Join(rc.SSH.Words(), " ")
	until := ""
	if rc.Expires > 0 {
		until = " until " + time.Unix(rc.Expires, 0).UTC().Format("2006-01-02")
	}
	if rc.TokenName == "" {
		return "its token on the box could NOT be revoked and is still valid" + until + ": run " + ssh +
			" frostline token ls, then frostline token revoke NAME for this laptop's token"
	}
	return "its token " + rc.TokenName + " on the box could NOT be revoked and is still valid" + until + ": run " + ssh +
		" frostline token revoke " + rc.TokenName
}
