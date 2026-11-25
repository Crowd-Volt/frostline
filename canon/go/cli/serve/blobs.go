// Package serve is a member's box-side personality behind api/https (design W2-serve §1, §2, §6): it reaches the core
// as the member over core.sock, keeps the member's uploads in the core's blob store through the internal _blob verb, and
// authenticates the member's bearer tokens. It holds no store, spool or ledger of its own: the core charges every byte to
// the one archive ledger and checks every call as an ordinary member call.
package serve

import (
	"context"
	"crypto/rand"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"os"
	"strings"
	"syscall"

	"frostline/api/https"
	"frostline/api/wire"
	"frostline/cli/local"
)

// ErrCore reports an answer from the core that is not a well-formed _blob result.
var ErrCore = errors.New("serve: unexpected answer from the box service")

// Core reaches frostline-core as the serving account.
type Core struct {
	Socket string
}

// Dial connects to core.sock. The core identifies the member by the socket's peer credentials.
func (c Core) Dial(ctx context.Context) (*wire.Conn, error) {
	var dialer net.Dialer
	conn, err := dialer.DialContext(ctx, "unix", c.Socket)
	if err != nil {
		return nil, fmt.Errorf("serve: connect to the box service: %w", err)
	}
	socket, ok := conn.(*net.UnixConn)
	if !ok {
		_ = conn.Close()
		return nil, fmt.Errorf("%w: dial returned a non-Unix connection", wire.ErrProtocol)
	}
	return wire.NewClientConn(socket), nil
}

// Blobs is the member's blob store, held by the core (core-io/<uid>/blobs) and reached through _blob calls on
// core.sock. Every answer is the core's; serve never opens a store file itself, so a member's serve can only touch that
// member's store.
type Blobs struct {
	core local.Client
}

// NewBlobs returns the store behind the core socket at path.
func NewBlobs(socket string) *Blobs { return &Blobs{core: local.Client{Socket: socket}} }

type blobAnswer struct {
	State  string `json:"state"`
	Offset int64  `json:"offset"`
	Size   int64  `json:"size"`
}

// Stat reports the durable state of a blob (_blob stat).
func (b *Blobs) Stat(ctx context.Context, d https.Digest) (https.BlobState, error) {
	exit, err := b.call(ctx, blobArgs{Action: "stat", SHA: d.String()}, nil, nil)
	if err != nil {
		return https.BlobState{}, err
	}
	return blobState(exit)
}

// Write appends body at offset (_blob put, the bytes as the call's stdin frames). The core verifies and commits on the
// last byte, and a refusal keeps its kind so serve answers it with the matching HTTP refusal.
func (b *Blobs) Write(ctx context.Context, d https.Digest, size, offset int64, body io.Reader) (https.BlobState, error) {
	exit, err := b.call(ctx, blobArgs{Action: "put", SHA: d.String(), Size: &size, Offset: &offset}, body, nil)
	if err != nil {
		return https.BlobState{}, err
	}
	return blobState(exit)
}

// Open returns a committed blob read-only (_blob get, the core's artifact descriptor).
func (b *Blobs) Open(ctx context.Context, d https.Digest) (*os.File, error) {
	var opened *os.File
	sink := func(_ context.Context, a wire.Artifact, f *os.File) error {
		if opened != nil || a.Name != "blob" || a.Kind != wire.ArtifactFile {
			return fmt.Errorf("%w: artifact %q", ErrCore, a.Name)
		}
		kept, err := duplicate(f) // the transport closes f when the sink returns
		if err != nil {
			return err
		}
		opened = kept
		return nil
	}
	_, err := b.call(ctx, blobArgs{Action: "get", SHA: d.String()}, nil, sink)
	if err == nil && opened == nil {
		err = fmt.Errorf("%w: get returned no descriptor", ErrCore)
	}
	if err != nil {
		if opened != nil {
			_ = opened.Close()
		}
		return nil, err
	}
	return opened, nil
}

type blobArgs struct {
	Size   *int64 `json:"size,omitempty"`
	Offset *int64 `json:"offset,omitempty"`
	Action string `json:"action"`
	SHA    string `json:"sha"`
}

// call runs one _blob call and turns a refusal into an https.BlobError (or a plain error for a non-blob failure).
func (b *Blobs) call(ctx context.Context, args blobArgs, stdin io.Reader, sink local.ArtifactSink) (wire.Exit, error) {
	encoded, err := json.Marshal(args)
	if err != nil {
		return wire.Exit{}, fmt.Errorf("serve: encode _blob arguments: %w", err)
	}
	call := &wire.Call{V: wire.Version, ID: wire.CallID(rand.Text()), Verb: "_blob", Args: encoded,
		Reply: wire.ReplyText, Output: wire.OutputJSON, Origin: wire.OriginServe, Cwd: "/", Env: map[string]string{},
		FDs: []wire.FDSpec{}}
	var stderr strings.Builder
	streams := local.Streams{Stdout: io.Discard, Stderr: &limited{w: &stderr, n: 4 << 10}}
	if args.Action == "put" {
		streams.Stdin = stdin
		if stdin == nil {
			streams.Stdin = strings.NewReader("")
		}
	}
	exit, err := b.core.Call(ctx, call, nil, streams, nil, sink)
	if err != nil {
		return wire.Exit{}, fmt.Errorf("serve: _blob %s: %w", args.Action, err)
	}
	if exit.Error != nil || exit.Code != 0 {
		return wire.Exit{}, blobRefusal(&exit, stderr.String())
	}
	return exit, nil
}

// blobRefusal reads data.blob of a refused _blob call. A refusal without one (an authorization or admission refusal of
// the call itself) is a store failure: serve logs it and answers unavailable.
func blobRefusal(exit *wire.Exit, stderr string) error {
	if exit.Error == nil {
		return fmt.Errorf("%w: _blob exited %d without an error: %s", ErrCore, exit.Code, stderr)
	}
	var data struct {
		Blob wire.BlobRefusal `json:"blob"`
	}
	if len(exit.Error.Data) > 0 && json.Unmarshal(exit.Error.Data, &data) == nil {
		switch data.Blob {
		case wire.BlobMissing, wire.BlobMismatch, wire.BlobRange, wire.BlobInput, wire.BlobSpace, wire.BlobInterrupted,
			wire.BlobStore:
			return &https.BlobError{Refusal: data.Blob, Message: exit.Error.Message}
		}
	}
	if exit.Error.Code == wire.CodeDenied {
		// The core refused the call itself (authorization), not the blob: a scope refusal, never retried (REVIEW-1599-r1 N3).
		return fmt.Errorf("%w: %w: %s", https.ErrScope, ErrCore, exit.Error.Message)
	}
	return fmt.Errorf("%w: _blob refused (%s): %s", ErrCore, exit.Error.Code, exit.Error.Message)
}

// blobState checks a _blob state answer: a known state, 0 <= offset <= size, committed only when whole.
func blobState(exit wire.Exit) (https.BlobState, error) {
	var a blobAnswer
	if err := json.Unmarshal(exit.Result, &a); err != nil {
		return https.BlobState{}, fmt.Errorf("%w: %w", ErrCore, err)
	}
	st := https.BlobState{Offset: a.Offset, Size: a.Size, Committed: a.State == "committed"}
	valid := a.Offset >= 0 && a.Size >= 0 && a.Offset <= a.Size && a.Size <= https.MaxBlob
	switch a.State {
	case "absent":
		valid = valid && a.Offset == 0 && a.Size == 0
	case "partial":
		valid = valid && a.Offset < a.Size
	case "committed":
		valid = valid && a.Offset == a.Size
	default:
		valid = false
	}
	if !valid {
		return https.BlobState{}, fmt.Errorf("%w: blob state %+v", ErrCore, a)
	}
	return st, nil
}

// limited keeps the first n bytes written and drops the rest.
type limited struct {
	w io.Writer
	n int
}

func (l *limited) Write(p []byte) (int, error) {
	if keep := min(len(p), l.n); keep > 0 {
		if _, err := l.w.Write(p[:keep]); err != nil {
			return 0, err //nolint:wrapcheck // a strings.Builder never fails
		}
		l.n -= keep
	}
	return len(p), nil
}

// duplicate returns a close-on-exec duplicate of f.
func duplicate(f *os.File) (*os.File, error) {
	raw, err := f.SyscallConn()
	if err != nil {
		return nil, fmt.Errorf("serve: keep the blob descriptor: %w", err)
	}
	fd, derr := -1, error(nil)
	if err = raw.Control(func(old uintptr) {
		syscall.ForkLock.RLock() // no child may inherit the duplicate before it is close-on-exec
		defer syscall.ForkLock.RUnlock()
		fd, derr = syscall.Dup(int(old)) //nolint:gosec // G115: a descriptor fits in an int
		if derr == nil {
			syscall.CloseOnExec(fd)
		}
	}); err != nil {
		return nil, fmt.Errorf("serve: keep the blob descriptor: %w", err)
	}
	if derr != nil {
		return nil, fmt.Errorf("serve: keep the blob descriptor: %w", derr)
	}
	return os.NewFile(uintptr(fd), f.Name()), nil //nolint:gosec // G115: a valid descriptor is non-negative
}
