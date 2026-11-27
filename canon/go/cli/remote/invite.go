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

// InvitePrefix starts every invite: flinv2:HOST:PORT:SPKI:CORE:PINSET:CODE, where SPKI is the 64 hex digits of the sha256 of the
// box's TLS key (the transport pin), CORE is the 64 hex digits of the sha256 of the box core's manifest-signing key (the
// anchor for updates, REVIEW-1690 B2) and CODE is the one-time secret `frostline team invite` printed. HOST may be an IPv6
// literal. An older flinv1 invite carries no core key and is refused.
const InvitePrefix = "flinv2:"

var inviteCode = regexp.MustCompile(`^[A-Za-z0-9_-]{22,64}$`)

// Invite is a parsed invite.
type Invite struct {
	Host string
	Code string
	Core string // fingerprint of the core's manifest-signing key, 64 hex digits
	// PinSet is the digest of the front builds the box's kit pinned when the invite was made (signedmanifest.PinSet): the
	// installer refuses builds that do not hash to it, so an installer never trusts digests only the member's serve vouched for.
	PinSet string
	Pin    https.Pin
	Port   int
}

// String is the invite's one-line spelling.
func (i Invite) String() string {
	return fmt.Sprintf("%s%s:%d:%s:%s:%s:%s", InvitePrefix, i.Host, i.Port, hex.EncodeToString(i.Pin[:]), i.Core, i.PinSet, i.Code)
}

// URL is the box's address.
func (i Invite) URL() string { //nolint:gocritic // hugeParam: a value type, used by value everywhere
	return "https://" + net.JoinHostPort(i.Host, strconv.Itoa(i.Port))
}

// PinString is the pin in the curl spelling a context stores.
func (i Invite) PinString() string { //nolint:gocritic // hugeParam: a value type, used by value everywhere
	return "sha256//" + base64.StdEncoding.EncodeToString(i.Pin[:])
}

// ParseInvite reads an invite. It reads from the right so a host with colons (IPv6) is kept whole.
func ParseInvite(s string) (Invite, error) {
	var inv Invite
	trimmed := strings.TrimSpace(s)
	if strings.HasPrefix(trimmed, "flinv1:") {
		return inv, fmt.Errorf("%w: this invite is from an older box (flinv1) and carries no update key; ask your admin for a new invite", ErrContext)
	}
	rest, ok := strings.CutPrefix(trimmed, InvitePrefix)
	if !ok {
		return inv, fmt.Errorf("%w: an invite starts with %s", ErrContext, InvitePrefix)
	}
	parts := strings.Split(rest, ":")
	if len(parts) < 6 {
		return inv, fmt.Errorf("%w: an invite is flinv2:HOST:PORT:SPKI:CORE:PINSET:CODE", ErrContext)
	}
	n := len(parts)
	inv.Code = parts[n-1]
	inv.PinSet = parts[n-2]
	inv.Core = parts[n-3]
	pin, err := hex.DecodeString(parts[n-4])
	port, perr := strconv.Atoi(parts[n-5])
	inv.Host = strings.Join(parts[:n-5], ":")
	inv.Port = port
	if !inviteCode.MatchString(inv.Code) || !ValidCoreKey(inv.Core) || !ValidCoreKey(inv.PinSet) || err != nil || len(pin) != len(inv.Pin) || perr != nil || port < 1 || port > 65535 ||
		inv.Host == "" || strings.ContainsAny(inv.Host, "/@?#[] \t") {
		return Invite{}, fmt.Errorf("%w: this invite is damaged; ask your admin for another", ErrContext)
	}
	copy(inv.Pin[:], pin)
	return inv, nil
}

// VerifyCore fetches the box's signed client manifest over client's pinned TLS and checks it against the core fingerprint a
// context or invite holds. Nothing is saved by it.
func VerifyCore(ctx context.Context, client *https.Client, core string) error {
	m, err := client.ClientManifest(ctx)
	if err == nil {
		err = m.Verify(core)
	}
	if err != nil {
		return fmt.Errorf("%w: this box's signed manifest does not verify against the core key in the invite (%w); nothing was saved. Ask your admin for a new invite", ErrContext, err)
	}
	return nil
}

// ValidCoreKey reports whether s is 64 lowercase hex digits: a core key fingerprint or a pin-set digest.
func ValidCoreKey(s string) bool {
	if len(s) != 64 {
		return false
	}
	for _, r := range s {
		if (r < '0' || r > '9') && (r < 'a' || r > 'f') {
			return false
		}
	}
	return true
}

// LoginInvite redeems an invite, then checks the token it issued with one authenticated request and saves the context. The
// invite's pin is the only trust anchor. A build the kit does not pin gets update_required before the token is looked at;
// the token was just issued and the code is spent, so the context is saved anyway and stale reports it: the caller says
// so, and the next remote call updates the client.
func LoginInvite(ctx context.Context, store *Store, c *Context, inv Invite, build https.Build) (stale bool, err error) { //nolint:gocritic // hugeParam: the invite is read once
	client, err := https.NewClient(inv.URL(), inv.Pin, "", build, "")
	if err != nil {
		return false, fmt.Errorf("%w: %w", ErrContext, err)
	}
	got, err := client.Enroll(ctx, inv.Code)
	if err != nil {
		return false, fmt.Errorf("login to %s: %w", inv.URL(), err)
	}
	c.V, c.URL, c.Pin, c.Core = 1, inv.URL(), inv.PinString(), inv.Core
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
	// The invite's core key must be the one that signs this box's manifest, checked before anything is saved: an invite whose
	// key was swapped in transit would otherwise make the attacker's key the one this context later trusts to update the
	// front (REVIEW-1690b S1). The code is already spent; the admin mints another.
	if verr := VerifyCore(ctx, checked, c.Core); verr != nil {
		return false, verr
	}
	return stale, store.Save(c, got.Token)
}
