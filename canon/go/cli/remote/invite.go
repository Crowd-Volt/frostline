package remote

import (
	"bufio"
	"context"
	"encoding/base64"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"net"
	"path/filepath"
	"strconv"
	"strings"

	"frostline/api/https"
	"frostline/api/invitecode"
)

// InvitePrefix starts every invite: flinv4:HOST:PORT:SPKI:CORE:PINSET:SEQ:CODE, where SPKI is the 64 hex digits of the sha256 of the
// box's TLS key (the transport pin), CORE is the 64 hex digits of the sha256 of the box core's manifest-signing key (the
// anchor for updates, REVIEW-1690 B2), SEQ is the sequence number of the core's signed manifest and CODE is the one-time code
// of the install line (invitecode: 8 Crockford symbols). A person never handles one: the box writes it into the installer it
// answers GET /i/CODE with, and the installer hands it to `frostline login -` on stdin, so the code is never in argv. HOST may be an IPv6 literal; only letters,
// digits and . : _ - are taken, so an invite is always safe inside single quotes. An older invite (flinv1 to flinv3) is
// refused.
const InvitePrefix = "flinv4:"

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

// InstallLine is the one line an admin hands a teammate: one fetch of GET /i/CODE, pinned to the member serve's key, piped to
// sh. -q comes first so no ~/.curlrc changes what this curl does. The pin comes before -k, so a line cut short never keeps -k without it; -k only skips the certificate chain the
// serve's self-made certificate cannot have, and curl checks the pin either way. The code is the only secret in the line
// (and so in the laptop's shell history); it is spent by the login at the end of the install, or expires in 24 hours.
//
// A curl that gets no installer (no route, a wrong pin, a used or expired code) would leave `| sh` an empty script, which
// exits 0 in silence. So -w, which curl writes after every transfer, appends lines that say what to do and exit 1. The
// installer exits before reading them, and is one brace group, so a script cut short runs nothing of it.
func (i Invite) InstallLine() string { //nolint:gocritic // hugeParam: a value type, used by value everywhere
	return "curl -q -fsS --connect-timeout 20 --pinnedpubkey " + i.PinString() + " -k " + i.URL() + "/i/" + invitecode.Display(i.Code) +
		` -w '\necho frostline not installed: check your VPN or get a new line >&2;exit 1' | sh`
}

// URL is the box's address.
func (i Invite) URL() string { //nolint:gocritic // hugeParam: a value type, used by value everywhere
	return "https://" + net.JoinHostPort(i.Host, strconv.Itoa(i.Port))
}

// PinString is the pin in the curl spelling a context stores.
func (i Invite) PinString() string { //nolint:gocritic // hugeParam: a value type, used by value everywhere
	return "sha256//" + base64.StdEncoding.EncodeToString(i.Pin[:])
}

// ReadInvite is the invite `frostline login -` takes from in: its first line, at most 1 KiB, so that the code never shows
// in a process list. ParseInvite then reads it.
func ReadInvite(in io.Reader) (string, error) {
	refused := fmt.Errorf("%w: `frostline login -` reads the invite from stdin, one line", ErrContext)
	if in == nil {
		return "", refused
	}
	line, err := bufio.NewReader(io.LimitReader(in, 1<<10)).ReadString('\n')
	if text := strings.TrimSpace(line); (err == nil || errors.Is(err, io.EOF)) && strings.HasPrefix(text, "flinv") {
		return text, nil
	}
	return "", refused
}

// ParseInvite reads an invite. It reads from the right so a host with colons (IPv6) is kept whole.
func ParseInvite(s string) (Invite, error) {
	var inv Invite
	trimmed := strings.TrimSpace(s)
	if strings.HasPrefix(trimmed, "flinv1:") || strings.HasPrefix(trimmed, "flinv2:") || strings.HasPrefix(trimmed, "flinv3:") {
		return inv, fmt.Errorf("%w: this invite is from an older box (%s); ask your admin for a new invite", ErrContext, trimmed[:len("flinv1")])
	}
	rest, ok := strings.CutPrefix(trimmed, InvitePrefix)
	if !ok {
		return inv, fmt.Errorf("%w: an invite starts with %s", ErrContext, InvitePrefix)
	}
	parts := strings.Split(rest, ":")
	if len(parts) < 7 {
		return inv, fmt.Errorf("%w: an invite is flinv4:HOST:PORT:SPKI:CORE:PINSET:SEQ:CODE", ErrContext)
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
	if serr != nil || seq == 0 || !invitecode.Valid(inv.Code) || !ValidCoreKey(inv.Core) || !ValidCoreKey(inv.PinSet) || err != nil || len(pin) != len(inv.Pin) || perr != nil || port < 1 || port > 65535 ||
		!plainHost(inv.Host) {
		return Invite{}, fmt.Errorf("%w: this invite is damaged; ask your admin for another", ErrContext)
	}
	copy(inv.Pin[:], pin)
	return inv, nil
}

// plainHost reports whether h is a name or address of letters, digits and . : _ - only (the installer's own test).
func plainHost(h string) bool {
	if h == "" || len(h) > 253 {
		return false
	}
	for _, c := range h {
		if (c < 'a' || c > 'z') && (c < 'A' || c > 'Z') && (c < '0' || c > '9') && c != '.' && c != ':' && c != '_' && c != '-' {
			return false
		}
	}
	return true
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
	c.V, c.URL, c.Pin, c.Core = 1, inv.URL(), inv.PinString(), inv.Core
	if verr := c.Validate(); verr != nil {
		return done, verr
	}
	configDir := filepath.Dir(store.dir)
	client, err := c.newClient(configDir, "", build)
	if err != nil {
		return done, err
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
	c.TokenName, c.Expires = got.Name, got.Expires
	if c.TokenName != "" && !nameRE.MatchString(c.TokenName) || c.Expires < 0 {
		c.TokenName, c.Expires = "", 0 // kept only to renew and revoke: a box that names its token oddly just does not get those
	}
	checked, err := c.newClient(configDir, got.Token, build)
	if err != nil {
		return done, fmt.Errorf("%w: %w", err, ErrInviteSpent)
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
