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

// InvitePrefix starts every invite: flinv3:HOST:PORT:SPKI:CORE:PINSET:SEQ:CODE, where SPKI is the 64 hex digits of the sha256 of the
// box's TLS key (the transport pin), CORE is the 64 hex digits of the sha256 of the box core's manifest-signing key (the
// anchor for updates, REVIEW-1690 B2), SEQ is the sequence number of the core's signed manifest when the invite was made and
// CODE is the one-time secret `frostline team invite` printed. HOST may be an IPv6 literal. An older invite (flinv1, flinv2)
// is refused.
const InvitePrefix = "flinv3:"

var inviteCode = regexp.MustCompile(`^[A-Za-z0-9_-]{22,64}$`)

// Invite is a parsed invite.
type Invite struct {
	Host string
	Code string
	Core string // fingerprint of the core's manifest-signing key, 64 hex digits
	// PinSet is the digest of the front builds the box's kit pinned when the invite was made (signedmanifest.PinSet): the
	// installer refuses builds that do not hash to it, so an installer never trusts digests only the member's serve vouched for.
	PinSet string
	// Seq is the sequence number of the manifest those builds were signed with. The core's number only grows, so a box that
	// offers a lower one relays an older manifest, also one that names the same builds.
	Seq  uint64
	Pin  https.Pin
	Port int
}

// String is the invite's one-line spelling.
func (i Invite) String() string {
	return fmt.Sprintf("%s%s:%d:%s:%s:%s:%d:%s", InvitePrefix, i.Host, i.Port, hex.EncodeToString(i.Pin[:]), i.Core, i.PinSet, i.Seq, i.Code)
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
	if strings.HasPrefix(trimmed, "flinv1:") || strings.HasPrefix(trimmed, "flinv2:") {
		return inv, fmt.Errorf("%w: this invite is from an older box (%s); ask your admin for a new invite", ErrContext, trimmed[:len("flinv1")])
	}
	rest, ok := strings.CutPrefix(trimmed, InvitePrefix)
	if !ok {
		return inv, fmt.Errorf("%w: an invite starts with %s", ErrContext, InvitePrefix)
	}
	parts := strings.Split(rest, ":")
	if len(parts) < 7 {
		return inv, fmt.Errorf("%w: an invite is flinv3:HOST:PORT:SPKI:CORE:PINSET:SEQ:CODE", ErrContext)
	}
	n := len(parts)
	inv.Code = parts[n-1]
	seq, serr := strconv.ParseUint(parts[n-2], 10, 64)
	inv.Seq = seq
	inv.PinSet = parts[n-3]
	inv.Core = parts[n-4]
	pin, err := hex.DecodeString(parts[n-5])
	port, perr := strconv.Atoi(parts[n-6])
	inv.Host = strings.Join(parts[:n-6], ":")
	inv.Port = port
	if serr != nil || seq == 0 || !inviteCode.MatchString(inv.Code) || !ValidCoreKey(inv.Core) || !ValidCoreKey(inv.PinSet) || err != nil || len(pin) != len(inv.Pin) || perr != nil || port < 1 || port > 65535 ||
		inv.Host == "" || strings.ContainsAny(inv.Host, "/@?#[] \t") {
		return Invite{}, fmt.Errorf("%w: this invite is damaged; ask your admin for another", ErrContext)
	}
	copy(inv.Pin[:], pin)
	return inv, nil
}

// VerifyCore fetches the box's signed client manifest over client's pinned TLS and checks it against the core fingerprint a
// context holds. Nothing is saved by it.
func VerifyCore(ctx context.Context, client *https.Client, core string) error {
	m, err := client.ClientManifest(ctx)
	if err == nil {
		err = m.Verify(core)
	}
	if err != nil {
		return fmt.Errorf("%w: this box's signed manifest does not verify against the core key (%w); nothing was saved", ErrContext, err)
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

// Enrolled is what a login by invite learned about the box.
type Enrolled struct {
	Seq   uint64 // the sequence number of the core-signed manifest the invite's core key verified
	Stale bool   // this front is not the build the box pins: the next remote call updates it
}

// ErrInviteSpent marks a login that failed after the box redeemed the invite: the admin has to mint another. Every other
// failure leaves the invite unused.
var ErrInviteSpent = errors.New("the invite is used now; ask your admin for a new one")

// LoginInvite verifies the box, redeems an invite, checks the token it issued with one authenticated request and saves the
// context. The invite's pin is the only trust anchor. Everything that can refuse is checked BEFORE the code is redeemed: the
// box must be reachable over the pinned key and its signed manifest, fetched by showing the unused code, must verify
// against the invite's core key (REVIEW-1690b S1: an invite whose key was swapped in transit would otherwise make the
// attacker's key the one this context later trusts to update the front) with a sequence number no lower than the invite's
// (an older manifest would lower the floor of later updates), and the context must be one the store takes. A
// build the kit does not pin gets update_required before the token is looked at; the token was just issued, so the
// context is saved anyway and Stale reports it.
//
// origin is set when the caller will record this box as the front's update origin, with the manifest's sequence number as
// the floor. The signed manifest must then name exactly the front builds the invite was made for (REVIEW-1721 S1): the
// manifest reaches the client through the member's serve, which could relay an older one the core also signed, and the
// floor would then admit the older builds.
func LoginInvite(ctx context.Context, store *Store, c *Context, inv Invite, build https.Build, origin bool) (Enrolled, error) { //nolint:gocritic // hugeParam: the invite is read once
	var done Enrolled
	client, err := https.NewClient(inv.URL(), inv.Pin, "", build, "")
	if err != nil {
		return done, fmt.Errorf("%w: %w", ErrContext, err)
	}
	c.V, c.URL, c.Pin, c.Core = 1, inv.URL(), inv.PinString(), inv.Core
	if verr := c.Validate(); verr != nil {
		return done, verr
	}
	manifest, err := client.InviteManifest(ctx, inv.Code)
	if err != nil {
		return done, fmt.Errorf("login to %s: %w", inv.URL(), err)
	}
	if verr := manifest.Verify(inv.Core); verr != nil {
		return done, fmt.Errorf("%w: this box's signed manifest does not verify against the core key in the invite (%w); nothing was saved and the invite was not used. Ask your admin for a new invite", ErrContext, verr)
	}
	if manifest.Seq < inv.Seq {
		return done, fmt.Errorf("%w: this box's signed manifest is older than your invite (build set %d, the invite was made at %d): something passed on an old manifest, or the box's state was put back; nothing was saved and the invite was not used. Ask your admin for a new invite", ErrContext, manifest.Seq, inv.Seq)
	}
	if origin && manifest.PinSet() != inv.PinSet {
		return done, fmt.Errorf("%w: this box's signed manifest does not name the client builds this invite was made for (the box changed since, or an older manifest was passed on); nothing was saved and the invite was not used. Ask your admin for a new invite", ErrContext)
	}
	done.Seq = manifest.Seq
	got, err := client.Enroll(ctx, inv.Code)
	if err != nil {
		return done, fmt.Errorf("login to %s: %w", inv.URL(), err)
	}
	if !ValidToken(got.Token) {
		return done, fmt.Errorf("%w: the box issued a token this client cannot keep: %w", ErrContext, ErrInviteSpent)
	}
	checked, err := https.NewClient(c.URL, inv.Pin, got.Token, build, "")
	if err != nil {
		return done, fmt.Errorf("%w: %w: %w", ErrContext, err, ErrInviteSpent)
	}
	var update *https.UpdateRequired
	if err = checked.Check(ctx); errors.As(err, &update) {
		done.Stale, err = true, nil
	}
	if err != nil {
		return done, fmt.Errorf("login to %s: %w: %w", c.URL, err, ErrInviteSpent)
	}
	if err = store.Save(c, got.Token); err != nil {
		return done, fmt.Errorf("%w: %w", err, ErrInviteSpent)
	}
	return done, nil
}
