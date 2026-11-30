package main

import (
	"context"
	"crypto/rand"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os/user"
	"regexp"
	"strconv"
	"time"

	"frostline/adapters/sqlite"
	"frostline/api/local"
	"frostline/api/signedmanifest"
	"frostline/api/wire"
	"frostline/domain/principal"
	"frostline/schema"
	"frostline/service"
)

// enrollTTL is how long an invite code stays redeemable (design W2-serve §4).
const enrollTTL = 24 * time.Hour

// enrollStore is the part of the state store _enroll uses.
type enrollStore interface {
	MintEnrollCode(ctx context.Context, uid uint32, code string, ttl time.Duration) (time.Time, error)
	RevokeEnrollCode(ctx context.Context, id string) (int, error)
	CheckEnrollCode(ctx context.Context, uid uint32, code string) error
	RedeemEnrollCode(ctx context.Context, uid uint32, code string) error
}

// enrollAccount names who an invite may be minted for: the account's uid, or an error when NAME is not a member of this
// box (the admin, or an account in frostline-users).
type enrollAccount func(name string) (uint32, error)

var (
	errEnrollTarget = errors.New("that account is not a member of this box")
	enrollNameRE    = regexp.MustCompile(`^[A-Za-z0-9_][A-Za-z0-9._-]{0,63}$`)
	enrollCodeRE    = regexp.MustCompile(`^[A-Za-z0-9_-]{22,64}$`)
)

// boxMember resolves NAME against the passwd file and the caller policy now in force: the recorded admin or an account
// that the live group database lists in users_gid.
func boxMember(policies local.PolicySource, accounts local.Accounts) enrollAccount {
	return func(name string) (uint32, error) {
		if !enrollNameRE.MatchString(name) {
			return 0, errEnrollTarget
		}
		u, err := user.Lookup(name)
		if err != nil {
			return 0, errEnrollTarget
		}
		n, err := strconv.ParseUint(u.Uid, 10, 32)
		if err != nil || n == 0 {
			return 0, errEnrollTarget
		}
		uid := uint32(n)
		pol, err := policies.Current()
		if err != nil {
			return 0, fmt.Errorf("caller policy: %w", err)
		}
		if pol.AdminUID != nil && *pol.AdminUID == uid {
			return uid, nil
		}
		if pol.UsersGID == nil {
			return 0, errEnrollTarget
		}
		gids, err := accounts.GroupIDs(uid)
		if err != nil {
			return 0, errEnrollTarget
		}
		for _, g := range gids {
			if g == *pol.UsersGID {
				return uid, nil
			}
		}
		return 0, errEnrollTarget
	}
}

// newEnrollCode is a fresh 128-bit secret, base64url without padding (22 characters), never starting with "-": a code
// that does is a value some command lines read as an option. The draw is repeated, so the code is still uniform over the
// codes that do not start with "-".
func newEnrollCode() (string, error) { return enrollCodeFrom(rand.Reader) }

func enrollCodeFrom(r io.Reader) (string, error) {
	var b [16]byte
	for {
		if _, err := io.ReadFull(r, b[:]); err != nil {
			return "", fmt.Errorf("enroll code: %w", err)
		}
		if code := base64.RawURLEncoding.EncodeToString(b[:]); code[0] != '-' {
			return code, nil
		}
	}
}

// enrollHandler serves the verb _enroll (design W2-serve §4):
//
//	_enroll mint NAME     → {"name","code","id","expires","core"}  core = fingerprint of the key that signs client manifests
//	_enroll manifest client    → the signed client manifest of the kit this core runs from   an admin or root for any member; a member only for itself
//	_enroll check CODE    → {"account"}                 whether the caller could redeem CODE now; spends nothing
//	_enroll redeem CODE   → {"account"}                 the caller redeems a code minted for ITS OWN uid
//
// A member's serve calls check and redeem as that member, so a code is useless on any other account's serve. A code minted for
// another account, an unknown, expired or used one, are one answer and the code is not burned by a wrong account. The
// service account never mints or redeems.
func enrollHandler(store enrollStore, member enrollAccount, sign manifestSigner) service.Handler {
	return func(ctx context.Context, c *service.Request) (service.Reply, error) {
		args, ok := service.TypedArguments(c.Args).(*schema.InternalEnrollArgs)
		if !ok || args.Action == nil || args.Value == nil {
			return enrollRefusal(wire.CodeUsage, errUsageEnroll), nil
		}
		return enrollServe(ctx, store, member, sign, c.Principal, c.Origin, *args.Action, *args.Value), nil
	}
}

var errUsageEnroll = errors.New("usage: _enroll mint NAME | _enroll check CODE | _enroll redeem CODE | _enroll revoke ID | _enroll manifest client")

// manifestSigner is the core's signing half (api/https ManifestSigner); tests fake it.
type manifestSigner interface {
	Fingerprint() (string, error)
	Signed() (signedmanifest.Manifest, error)
}

func enrollManifest(sign manifestSigner) service.Reply {
	if sign == nil {
		return enrollRefusal(wire.CodeDeviceFailure, errors.New("this core signs no client manifest"))
	}
	m, err := sign.Signed()
	if err != nil {
		return enrollRefusal(wire.CodeDeviceFailure, err)
	}
	return enrollResult(m)
}

func enrollServe(ctx context.Context, store enrollStore, member enrollAccount, sign manifestSigner, p principal.Principal, origin wire.Origin, action, value string) service.Reply {
	if p.Delegated || p.Role != principal.RoleRoot && p.Role != principal.RoleAdmin && p.Role != principal.RoleMember {
		return enrollRefusal(wire.CodeDenied, errors.New("_enroll is for the box's people, not the service"))
	}
	switch action {
	case "mint":
		// A code becomes a 90-day token on the member's serve, so minting is a direct-shell act like forward changes are: a
		// forced-command key, an MCP or Code Mode child, a gated origin or serve itself never mints (REVIEW-1684b B1).
		if origin.Restricted() {
			return enrollRefusal(wire.CodeDenied, errors.New("invites require a direct shell as your Unix account"))
		}
		return enrollMint(ctx, store, member, sign, p, value)
	case "manifest":
		// The core-signed client manifest (REVIEW-1690 B2): any caller the core admits may ask, from any origin; serve relays
		// it to a laptop whose invite carried the fingerprint of the key that signs it.
		return enrollManifest(sign)
	case "revoke":
		return enrollRevoke(ctx, store, p, value)
	case "check", "redeem":
		if !enrollCodeRE.MatchString(value) {
			return enrollRefusal(wire.CodeDenied, sqlite.ErrEnrollCode)
		}
		use := store.CheckEnrollCode
		if action == "redeem" {
			use = store.RedeemEnrollCode
		}
		if err := use(ctx, p.UID, value); err != nil {
			if errors.Is(err, sqlite.ErrEnrollCode) {
				return enrollRefusal(wire.CodeDenied, err)
			}
			return enrollRefusal(wire.CodeDeviceFailure, err)
		}
		return enrollResult(map[string]string{"account": p.Account})
	default:
		return enrollRefusal(wire.CodeUsage, errUsageEnroll)
	}
}

func enrollMint(ctx context.Context, store enrollStore, member enrollAccount, sign manifestSigner, p principal.Principal, name string) service.Reply {
	if p.Role == principal.RoleMember && name != p.Account {
		return enrollRefusal(wire.CodeDenied, errors.New("a member may invite only itself; an admin invites others"))
	}
	uid, err := member(name)
	if err != nil {
		if errors.Is(err, errEnrollTarget) {
			return enrollRefusal(wire.CodeUsage, err)
		}
		return enrollRefusal(wire.CodeDeviceFailure, err)
	}
	// The key and the pin set come first: a core that cannot sign mints no code (REVIEW-1690b S2).
	fingerprint, pinset, seq := "", "", uint64(0)
	if sign != nil {
		if fingerprint, err = sign.Fingerprint(); err != nil {
			return enrollRefusal(wire.CodeDeviceFailure, err)
		}
		signed, serr := sign.Signed()
		if serr != nil {
			return enrollRefusal(wire.CodeDeviceFailure, serr)
		}
		pinset, seq = signed.PinSet(), signed.Seq
	}
	code, err := newEnrollCode()
	if err != nil {
		return enrollRefusal(wire.CodeDeviceFailure, err)
	}
	expires, err := store.MintEnrollCode(ctx, uid, code, enrollTTL)
	if errors.Is(err, sqlite.ErrEnrollLimit) {
		return enrollRefusal(wire.CodeDenied, err)
	}
	if err != nil {
		return enrollRefusal(wire.CodeDeviceFailure, err)
	}
	return enrollResult(map[string]any{"name": name, "code": code, "id": sqlite.EnrollID(code), "expires": expires.Unix(), "core": fingerprint, "pinset": pinset, "seq": seq})
}

// enrollRevoke withdraws an unused code by the id its mint printed. Only an administrator does: a member who lost a code asks
// its admin, and a withdrawn code is one the box no longer knows (redeem says what it says for any unknown code).
func enrollRevoke(ctx context.Context, store enrollStore, p principal.Principal, id string) service.Reply {
	if p.Role != principal.RoleRoot && p.Role != principal.RoleAdmin {
		return enrollRefusal(wire.CodeDenied, errors.New("only an administrator withdraws an invite"))
	}
	if !sqlite.ValidEnrollID(id) {
		return enrollRefusal(wire.CodeUsage, errUsageEnroll)
	}
	n, err := store.RevokeEnrollCode(ctx, id)
	if err != nil {
		return enrollRefusal(wire.CodeDeviceFailure, err)
	}
	return enrollResult(map[string]any{"id": id, "revoked": n})
}

func enrollResult(v any) service.Reply {
	body, err := json.Marshal(v)
	if err != nil {
		return enrollRefusal(wire.CodeDeviceFailure, err)
	}
	return service.Reply{Code: 0, Started: true, Result: body}
}

func enrollRefusal(code wire.Code, err error) service.Reply {
	return ownerRefusal(code, err)
}
