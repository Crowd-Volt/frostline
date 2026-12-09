package main

import (
	"context"
	"crypto/rand"
	"encoding/json"
	"errors"
	"time"

	"frostline/adapters/sqlite"
	"frostline/api/invitecode"
	"frostline/api/signedmanifest"
	"frostline/api/wire"
	"frostline/schema"
	"frostline/service"
)

// enrollTTL is how long an invite code stays redeemable (design W2-serve §4).
const enrollTTL = 24 * time.Hour

// enrollStore is the part of the state store _enroll uses.
type enrollStore interface {
	MintEnrollCode(ctx context.Context, uid uint32, code string, ttl time.Duration) (string, time.Time, error)
	RevokeEnrollCode(ctx context.Context, id string) (int, error)
	CheckEnrollCode(ctx context.Context, uid uint32, code string) error
	RedeemEnrollCode(ctx context.Context, uid uint32, code string) error
}

// enrollAccount names who an invite may be minted for: the account's uid, or an error when NAME is not this core's account.
type enrollAccount func(name string) (uint32, error)

var errEnrollTarget = errors.New("that is not the account this core runs as")

// ownAccount resolves NAME: only the account the core runs as.
func ownAccount(account string, uid uint32) enrollAccount {
	return func(name string) (uint32, error) {
		if name != account {
			return 0, errEnrollTarget
		}
		return uid, nil
	}
}

// enrollDraws is how many codes a mint draws to find one not live already (8 live codes in 2^40: a retry is ~1e-11).
const enrollDraws = 3

// enrollHandler serves the verb _enroll (design W2-serve §4):
//
//	_enroll mint NAME     → {"name","code","id","expires","core","pinset","seq"}  core = fingerprint of the key that signs client manifests
//	_enroll manifest client    → the signed client manifest of the kit this core runs from
//	_enroll check CODE    → {"account","core","pinset","seq"}  whether the caller could redeem CODE now, and the anchors of
//	                        the installer serve answers it with (GET /i/CODE); spends nothing
//	_enroll redeem CODE   → {"account"}                 the caller redeems a code minted for ITS OWN uid
//
// The account's serve calls check and redeem as that account, so a code is useless on any other account's serve. A code minted for
// another account, an unknown, expired or used one, is one answer.
func enrollHandler(store enrollStore, member enrollAccount, sign manifestSigner) service.Handler {
	return func(ctx context.Context, c *service.Request) (service.Reply, error) {
		args, ok := service.TypedArguments(c.Args).(*schema.InternalEnrollArgs)
		if !ok || args.Action == nil || args.Value == nil {
			return enrollRefusal(wire.CodeUsage, errUsageEnroll), nil
		}
		return enrollServe(ctx, store, member, sign, &c.Caller, *args.Action, *args.Value), nil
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

func enrollServe(ctx context.Context, store enrollStore, member enrollAccount, sign manifestSigner, caller *service.Caller, action, value string) service.Reply {
	switch action {
	case "mint":
		// A code becomes a 90-day token on the member's serve, so minting is a direct-shell act like forward changes are: a
		// forced-command key, an MCP or Code Mode child, a gated origin or serve itself never mints (REVIEW-1684b B1).
		if caller.Origin.Restricted() {
			return enrollRefusal(wire.CodeDenied, errors.New("invites require a direct shell as your Unix account"))
		}
		return enrollMint(ctx, store, member, sign, value)
	case "manifest":
		// The core-signed client manifest (REVIEW-1690 B2): any caller the core admits may ask, from any origin; serve relays
		// it to a laptop whose invite carried the fingerprint of the key that signs it.
		return enrollManifest(sign)
	case "revoke":
		return enrollRevoke(ctx, store, value)
	case "check", "redeem":
		if !invitecode.Valid(value) {
			return enrollRefusal(wire.CodeDenied, sqlite.ErrEnrollCode)
		}
		use := store.CheckEnrollCode
		if action == "redeem" {
			use = store.RedeemEnrollCode
		}
		if err := use(ctx, caller.Principal.UID, value); err != nil {
			if errors.Is(err, sqlite.ErrEnrollCode) {
				return enrollRefusal(wire.CodeDenied, err)
			}
			return enrollRefusal(wire.CodeDeviceFailure, err)
		}
		out := map[string]any{"account": caller.Principal.Account}
		if action == "check" {
			if err := enrollAnchors(sign, out); err != nil {
				return enrollRefusal(wire.CodeDeviceFailure, err)
			}
		}
		return enrollResult(out)
	default:
		return enrollRefusal(wire.CodeUsage, errUsageEnroll)
	}
}

func enrollMint(ctx context.Context, store enrollStore, member enrollAccount, sign manifestSigner, name string) service.Reply {
	uid, err := member(name)
	if err != nil {
		if errors.Is(err, errEnrollTarget) {
			return enrollRefusal(wire.CodeUsage, err)
		}
		return enrollRefusal(wire.CodeDeviceFailure, err)
	}
	// The key and the pin set come first: a core that cannot sign mints no code (REVIEW-1690b S2).
	out := map[string]any{"name": name}
	if err = enrollAnchors(sign, out); err != nil {
		return enrollRefusal(wire.CodeDeviceFailure, err)
	}
	var code, id string
	var expires time.Time
	for range enrollDraws {
		if code, err = invitecode.New(rand.Reader); err != nil {
			return enrollRefusal(wire.CodeDeviceFailure, err)
		}
		if id, expires, err = store.MintEnrollCode(ctx, uid, code, enrollTTL); !errors.Is(err, sqlite.ErrEnrollTaken) {
			break
		}
	}
	if err != nil { // a full cap is the caller's to fix; anything else is the box's
		refusal := wire.CodeDeviceFailure
		if errors.Is(err, sqlite.ErrEnrollLimit) {
			refusal = wire.CodeDenied
		}
		return enrollRefusal(refusal, err)
	}
	out["code"], out["id"], out["expires"] = code, id, expires.Unix()
	return enrollResult(out)
}

// enrollAnchors adds signedmanifest.AnchorsOf(sign) to out ("" and 0 when this core signs nothing; serve then answers no installer).
func enrollAnchors(sign manifestSigner, out map[string]any) error {
	a, err := signedmanifest.AnchorsOf(sign)
	out["core"], out["pinset"], out["seq"] = a.Core, a.PinSet, a.Seq
	return err
}

// enrollRevoke withdraws an unused code by the id its mint printed: a withdrawn code is one the core no longer knows (redeem says
// what it says for any unknown code).
func enrollRevoke(ctx context.Context, store enrollStore, id string) service.Reply {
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
	return service.FailCode(code, err.Error()).Outcome()
}
