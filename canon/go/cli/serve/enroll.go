package serve

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"strings"
	"time"

	"frostline/api/https"
	"frostline/api/wire"
	"frostline/cli/local"
)

// EnrollTTL is how long the token a redeemed invite issues lives: 30 days, since that token is unpinned (drive, install,
// forward). A laptop that outlives it asks its admin for a new invite (`frostline team invite NAME`, or `frostline invite
// --self` from a working context).
const EnrollTTL = 30 * 24 * time.Hour

// Enroller redeems an invite as the member serve runs as: the core's _enroll redeem identifies the caller by the socket's
// peer credentials, so a code minted for another account is refused there, and then issues a token in the member's store
// for a laptop: drive, install and forward, never admin and never pinned to a device (`run` stays an admin token's).
type Enroller struct {
	Tokens *Tokens
	Now    func() time.Time
	Core   local.Client
}

// NewEnroller returns the enroller for the member's core socket and token store.
func NewEnroller(socket string, tokens *Tokens, now func() time.Time) *Enroller {
	return &Enroller{Core: local.Client{Socket: socket}, Tokens: tokens, Now: now}
}

// core asks the box service `_enroll ACTION code` as the member and answers its result: https.ErrEnrollCode when it refuses
// the code.
func (e *Enroller) core(ctx context.Context, action, code string) (json.RawMessage, error) {
	args, err := json.Marshal(map[string]string{"action": action, "value": code})
	if err != nil {
		return nil, fmt.Errorf("serve: encode _enroll arguments: %w", err)
	}
	call := &wire.Call{V: wire.Version, ID: wire.CallID(rand.Text()), Verb: "_enroll", Args: args, Reply: wire.ReplyText,
		Output: wire.OutputJSON, Origin: wire.OriginServe, Cwd: "/", Env: map[string]string{}, FDs: []wire.FDSpec{}}
	var stderr strings.Builder
	exit, err := e.Core.Call(ctx, call, nil, local.Streams{Stdin: strings.NewReader(""), Stdout: io.Discard, Stderr: &limited{w: &stderr, n: 4 << 10}}, nil, nil)
	if err != nil {
		return nil, fmt.Errorf("serve: _enroll %s: %w", action, err)
	}
	if exit.Error != nil && exit.Error.Code == wire.CodeDenied {
		return nil, https.ErrEnrollCode
	}
	if exit.Error != nil || exit.Code != 0 {
		return nil, fmt.Errorf("%w: _enroll %s exited %d: %s", ErrCore, action, exit.Code, stderr.String())
	}
	return json.RawMessage(exit.Result), nil
}

// Check implements https.Enroller: whether code could be redeemed now, and the anchors the core vouches for (a core that
// signs no manifest answers none, and serve then answers no installer). It spends nothing.
func (e *Enroller) Check(ctx context.Context, code string) (https.InviteAnchors, error) {
	var anchors https.InviteAnchors
	raw, err := e.core(ctx, "check", code)
	if err != nil {
		return anchors, err
	}
	if len(raw) > 0 {
		if err = json.Unmarshal(raw, &anchors); err != nil {
			return https.InviteAnchors{}, fmt.Errorf("%w: _enroll check answered something unreadable", ErrCore)
		}
	}
	return anchors, nil
}

// Enroll spends code and issues a token. The code is spent before the token exists: a refused code costs the store nothing.
// If the store then fails, the code is gone and the admin mints another.
func (e *Enroller) Enroll(ctx context.Context, code string) (https.Enrollment, error) {
	if _, err := e.core(ctx, "redeem", code); err != nil {
		return https.Enrollment{}, err
	}
	var suffix [3]byte
	if _, err := rand.Read(suffix[:]); err != nil {
		return https.Enrollment{}, fmt.Errorf("serve: %w", err)
	}
	name := fmt.Sprintf("laptop-%s-%s", e.Now().UTC().Format("20060102"), hex.EncodeToString(suffix[:]))
	scopes := []https.Scope{ScopeDrive, ScopeInstall, ScopeForward}
	secret, info, err := e.Tokens.Create(ctx, CreateRequest{Name: https.TokenName(name), Scopes: scopes, TTL: EnrollTTL})
	if err != nil {
		return https.Enrollment{}, err
	}
	out := https.Enrollment{Token: secret, Name: string(info.Name), Expires: info.Expires}
	for _, s := range info.Scopes {
		out.Scopes = append(out.Scopes, string(s))
	}
	return out, nil
}
