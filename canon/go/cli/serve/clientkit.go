package serve

import (
	"bytes"
	"context"
	"crypto/rand"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"time"

	"frostline/api/https"
	"frostline/api/wire"
	"frostline/cli/local"
	"frostline/cli/remote"
)

// InstallScript is the installer's name in libexec/frostline-client.
const InstallScript = "install.sh"

// InviteMarker is what the kit's installer holds where GET /i/CODE writes the invite: the script has it exactly once, inside
// single quotes (inv='@INVITE_FROM_BOX@'), and serve refuses to start with an installer that does not.
const InviteMarker = "@INVITE_FROM_BOX@"

const maxScript = 64 << 10

// Kit is the client side of a box's kit: the installer script (read once, at start) and the front binary of each target,
// opened on demand (the server checks the open file against the kit's pin before it sends a byte).
type Kit struct {
	at     time.Time
	dir    string
	socket string
	script []byte
	signed []byte
	mu     sync.Mutex
}

// manifestFresh is how long a signed manifest from the core is reused; the kit does not change under a running serve.
const manifestFresh = 10 * time.Second

// UseCore tells the kit which core socket signs its manifest.
func (k *Kit) UseCore(socket string) { k.socket = socket }

// Manifest implements https.ClientKit: the core's `_enroll manifest`, asked as the member this serve runs as, kept for a few
// seconds. A member's serve holds no signing key; whatever it relays is only as good as the core's signature.
func (k *Kit) Manifest(ctx context.Context) ([]byte, error) {
	k.mu.Lock()
	defer k.mu.Unlock()
	if k.signed != nil && time.Since(k.at) < manifestFresh {
		return k.signed, nil
	}
	args, err := json.Marshal(map[string]string{"action": "manifest", "value": "client"})
	if err != nil {
		return nil, fmt.Errorf("serve: %w", err)
	}
	call := &wire.Call{V: wire.Version, ID: wire.CallID(rand.Text()), Verb: "_enroll", Args: args, Reply: wire.ReplyText,
		Output: wire.OutputJSON, Origin: wire.OriginServe, Cwd: "/", Env: map[string]string{}, FDs: []wire.FDSpec{}}
	var stderr strings.Builder
	exit, err := (&local.Client{Socket: k.socket}).Call(ctx, call, nil, local.Streams{Stdin: strings.NewReader(""), Stdout: io.Discard, Stderr: &limited{w: &stderr, n: 4 << 10}}, nil, nil)
	if err != nil {
		return nil, fmt.Errorf("serve: ask the core for the signed manifest: %w", err)
	}
	if exit.Error != nil || exit.Code != 0 || len(exit.Result) == 0 {
		return nil, fmt.Errorf("%w: the core refused the signed manifest: %s", ErrCore, stderr.String())
	}
	k.signed, k.at = []byte(exit.Result), time.Now()
	return k.signed, nil
}

// LoadKit reads the installer script of the kit at kit. A kit without one, or with one that has no place for the invite, is an
// error: serve would otherwise answer GET /i/CODE with nothing, or with an installer that knows no box.
func LoadKit(kit string) (*Kit, error) {
	dir := filepath.Join(kit, "libexec", "frostline-client")
	f, err := os.Open(filepath.Join(dir, InstallScript)) // #nosec G304 -- the kit's own installer
	if err != nil {
		return nil, fmt.Errorf("%w: %w", ErrBuilds, err)
	}
	defer func() { _ = f.Close() }()
	script, err := io.ReadAll(io.LimitReader(f, maxScript+1))
	if err != nil || len(script) == 0 || len(script) > maxScript {
		return nil, fmt.Errorf("%w: %s is unreadable or over %d bytes", ErrBuilds, InstallScript, maxScript)
	}
	if bytes.Count(script, []byte("'"+InviteMarker+"'")) != 1 || bytes.Count(script, []byte(InviteMarker)) != 1 {
		return nil, fmt.Errorf("%w: %s has no single place for the invite ('%s')", ErrBuilds, InstallScript, InviteMarker)
	}
	return &Kit{dir: dir, script: script}, nil
}

// Installer implements https.ClientKit: the kit's installer with inv written where its marker is. The invite is spelled by
// remote.Invite and read back by the parser `frostline login` uses, so only an invite that parser takes (and with it the
// installer's own checks: plain characters only, nothing a quote could end) is ever written into a script.
func (k *Kit) Installer(inv *https.InstallInvite) ([]byte, error) {
	invite := remote.Invite{Host: inv.Host, Port: inv.Port, Pin: inv.Pin, Core: inv.Core, PinSet: inv.PinSet, Seq: inv.Seq, Code: inv.Code}
	line := invite.String()
	if back, err := remote.ParseInvite(line); err != nil || back != invite {
		return nil, fmt.Errorf("serve: the invite cannot be written into an installer: %w", err)
	}
	return bytes.Replace(k.script, []byte(InviteMarker), []byte(line), 1), nil
}

// Open implements https.ClientKit. It opens the regular file the kit ships for target and refuses a link or anything else.
func (k *Kit) Open(target https.Target) (io.ReadSeekCloser, error) {
	f, err := os.OpenFile(filepath.Join(k.dir, "frostline-"+string(target)), os.O_RDONLY|noFollow, 0) // #nosec G304 -- a target the server validated
	if errors.Is(err, os.ErrNotExist) {
		return nil, fmt.Errorf("%w: %s", https.ErrNoClientBuild, target)
	}
	if err != nil {
		return nil, err
	}
	if info, serr := f.Stat(); serr != nil || !info.Mode().IsRegular() {
		_ = f.Close()
		return nil, fmt.Errorf("serve: the kit's build for %s is not a regular file", target)
	}
	return f, nil
}
