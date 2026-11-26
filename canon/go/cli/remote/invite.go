package remote

import (
	"context"
	"encoding/base64"
	"encoding/hex"
	"errors"
	"fmt"
	"net"
	"regexp"
	"strconv"
	"strings"

	"frostline/api/https"
)

// InvitePrefix starts every invite: flinv1:HOST:PORT:SPKI:CODE, where SPKI is the 64 hex digits of the sha256 of the box's
// TLS key (the pin) and CODE is the one-time secret `frostline team invite` printed. HOST may be an IPv6 literal.
const InvitePrefix = "flinv1:"

var inviteCode = regexp.MustCompile(`^[A-Za-z0-9_-]{22,64}$`)

// Invite is a parsed invite.
type Invite struct {
	Host string
	Code string
	Pin  https.Pin
	Port int
}

// String is the invite's one-line spelling.
func (i Invite) String() string {
	return fmt.Sprintf("%s%s:%d:%s:%s", InvitePrefix, i.Host, i.Port, hex.EncodeToString(i.Pin[:]), i.Code)
}

// URL is the box's address.
func (i Invite) URL() string { return "https://" + net.JoinHostPort(i.Host, strconv.Itoa(i.Port)) }

// PinString is the pin in the curl spelling a context stores.
func (i Invite) PinString() string { return "sha256//" + base64.StdEncoding.EncodeToString(i.Pin[:]) }

// ParseInvite reads an invite. It reads from the right so a host with colons (IPv6) is kept whole.
func ParseInvite(s string) (Invite, error) {
	var inv Invite
	rest, ok := strings.CutPrefix(strings.TrimSpace(s), InvitePrefix)
	if !ok {
		return inv, fmt.Errorf("%w: an invite starts with %s", ErrContext, InvitePrefix)
	}
	parts := strings.Split(rest, ":")
	if len(parts) < 4 {
		return inv, fmt.Errorf("%w: an invite is flinv1:HOST:PORT:SPKI:CODE", ErrContext)
	}
	n := len(parts)
	inv.Code = parts[n-1]
	pin, err := hex.DecodeString(parts[n-2])
	port, perr := strconv.Atoi(parts[n-3])
	inv.Host = strings.Join(parts[:n-3], ":")
	inv.Port = port
	if !inviteCode.MatchString(inv.Code) || err != nil || len(pin) != len(inv.Pin) || perr != nil || port < 1 || port > 65535 ||
		inv.Host == "" || strings.ContainsAny(inv.Host, "/@?#[] \t") {
		return Invite{}, fmt.Errorf("%w: this invite is damaged; ask your admin for another", ErrContext)
	}
	copy(inv.Pin[:], pin)
	return inv, nil
}

// LoginInvite redeems an invite, then checks the token it issued with one authenticated request and saves the context. The
// invite's pin is the only trust anchor. A build the kit does not pin gets update_required before the token is looked at;
// the token was just issued and the code is spent, so the context is saved anyway and stale reports it: the caller says
// so, and the next remote call updates the client.
func LoginInvite(ctx context.Context, store *Store, c *Context, inv Invite, build https.Build) (stale bool, err error) {
	client, err := https.NewClient(inv.URL(), inv.Pin, "", build, "")
	if err != nil {
		return false, fmt.Errorf("%w: %w", ErrContext, err)
	}
	got, err := client.Enroll(ctx, inv.Code)
	if err != nil {
		return false, fmt.Errorf("login to %s: %w", inv.URL(), err)
	}
	c.V, c.URL, c.Pin = 1, inv.URL(), inv.PinString()
	if verr := c.Validate(); verr != nil {
		return false, verr
	}
	if !ValidToken(got.Token) {
		return false, fmt.Errorf("%w: the box issued a token this client cannot keep", ErrContext)
	}
	checked, err := https.NewClient(c.URL, inv.Pin, got.Token, build, "")
	if err != nil {
		return false, fmt.Errorf("%w: %w", ErrContext, err)
	}
	var update *https.UpdateRequired
	if err = checked.Check(ctx); errors.As(err, &update) {
		stale, err = true, nil
	}
	if err != nil {
		return false, fmt.Errorf("login to %s: %w", c.URL, err)
	}
	return stale, store.Save(c, got.Token)
}
