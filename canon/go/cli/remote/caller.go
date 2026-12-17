package remote

import (
	"context"
	"crypto/rand"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"runtime"
	"strings"
	"sync"

	"frostline/api/https"
	"frostline/api/wire"
	"frostline/cli/callerio"
	"frostline/cli/local"
)

// SelfBuild names the running front for the box: its target and the sha256 of its own executable, which serve compares
// with the build its kit pins before it reads a call.
func SelfBuild() (https.Build, error) {
	path, err := os.Executable()
	if err != nil {
		return https.Build{}, fmt.Errorf("%w: %w", ErrContext, err)
	}
	f, err := os.Open(path) // #nosec G304 -- the running binary
	if err != nil {
		return https.Build{}, fmt.Errorf("%w: %w", ErrContext, err)
	}
	defer func() { _ = f.Close() }()
	h := sha256.New()
	if _, err = io.Copy(h, f); err != nil {
		return https.Build{}, fmt.Errorf("%w: hash %s: %w", ErrContext, path, err)
	}
	var b https.Build
	b.Target = https.Target(runtime.GOOS + "-" + runtime.GOARCH)
	h.Sum(b.Digest[:0])
	return b, nil
}

// Caller runs calls on a member's serve. It is local.Client's twin for a remote context: the same call, streams, interrupts
// and artifact sink, with the inputs sent by content.
type Caller struct {
	client *https.Client
	link   *Link // a connected box's ssh link; nil for a direct context
}

// Dial prepares a caller for a resolved context. tempDir holds unlinked artifact copies while they are published.
func Dial(rc *Resolved, build https.Build, tempDir string) (*Caller, error) {
	client, link, err := rc.newClientLink(rc.dir, rc.Token, build, tempDir)
	if err != nil {
		return nil, err
	}
	return &Caller{client: client, link: link}, nil
}

// CloseSSH ends a connected box's ssh master. A long caller (frostline mcp) runs it when it ends, so the box shell that master
// holds does not outlive it; a later call opens a new one.
func (c *Caller) CloseSSH(ctx context.Context) {
	if c.link != nil {
		c.link.Close(ctx)
	}
}

// Check proves the box, the token and this build with one authenticated request.
func (c *Caller) Check(ctx context.Context) error { return c.client.Check(ctx) } //nolint:wrapcheck // the client's own error

// Call sends the transfer's inputs (a directory as a bundle, a file as a blob, at most https.MaxUploads at once), then
// runs the call over one stream. In a terminal a large upload is shown on stderr (progress.go). A first interrupt cancels
// the call; a second ends the connection with local.ErrInterrupted.
func (c *Caller) Call(ctx context.Context, call *wire.Call, t *callerio.Transfer, streams local.Streams, interrupts <-chan os.Signal, artifacts local.ArtifactSink) (wire.Exit, error) {
	term := terminalOf(call, streams.Stderr)
	inputs, err := c.inputs(ctx, t, interrupts, term)
	if err != nil {
		return wire.Exit{}, mapErr(err)
	}
	var events func(wire.Event)
	if streams.Event != nil {
		events = func(e wire.Event) { _ = streams.Event(e) }
	}
	// CallInputs uploads the file inputs (an .ipa or an archive) before the call starts, so their line is gone by then.
	files := term.upload(fileInputs(t, inputs))
	defer files.erase()
	exit, err := c.client.CallInputs(files.count(ctx), call, inputs, https.Streams{Stdin: streams.Stdin, Stdout: streams.Stdout, Stderr: streams.Stderr, Events: events}, interrupts, https.ArtifactSink(artifacts))
	return exit, mapErr(err)
}

func mapErr(err error) error {
	if errors.Is(err, https.ErrInterrupted) {
		return local.ErrInterrupted
	}
	return err
}

// inputs turns the transfer's slots into call inputs. Bundles are pushed first. An interrupt while that runs ends the
// call before any device was touched.
func (c *Caller) inputs(ctx context.Context, t *callerio.Transfer, interrupts <-chan os.Signal, term terminal) ([]https.Input, error) {
	inputs := make([]https.Input, len(t.Files))
	var bundled []int
	for i := range t.Files {
		if t.Bundles[i] == nil {
			inputs[i] = https.Input{File: t.Files[i]}
			continue
		}
		bundled = append(bundled, i)
	}
	if len(bundled) == 0 {
		return inputs, nil
	}
	ctx, cancel := context.WithCancelCause(ctx)
	defer cancel(nil)
	done := make(chan struct{})
	stopped := make(chan struct{})
	go func() {
		defer close(stopped)
		select {
		case <-done:
		case _, ok := <-interrupts:
			if ok {
				cancel(https.ErrInterrupted)
			}
		}
	}()
	defer func() { close(done); <-stopped }()
	for _, i := range bundled {
		d, err := c.pushTree(ctx, t.Bundles[i], t.Name(i), term)
		if err != nil {
			if cause := context.Cause(ctx); errors.Is(cause, https.ErrInterrupted) {
				return nil, cause
			}
			return nil, err
		}
		inputs[i] = https.Input{Blob: &d}
	}
	return inputs, nil
}

// pushRounds bounds how often a push starts over because the box lost a blob (an eviction) between `need` and `assemble`.
const pushRounds = 3

// pushTree puts a bundle on the box and returns the digest of the tar it assembled there. It sends the manifest, asks the
// box which files it lacks, sends those (at most https.MaxUploads at once), and has the box assemble the tree from its
// store, checking every digest. A file that changed since the manifest was built fails the push.
func (c *Caller) pushTree(ctx context.Context, b *callerio.Bundle, name string, term terminal) (https.Digest, error) {
	manifest, err := anonymous(b.Manifest)
	if err != nil {
		return https.Digest{}, err
	}
	defer func() { _ = manifest.Close() }()
	md, err := c.client.Upload(ctx, manifest)
	if err != nil {
		return https.Digest{}, fmt.Errorf("send the bundle manifest: %w", err)
	}
	byEntry := make(map[int]callerio.BundleFile, len(b.Files))
	for _, f := range b.Files {
		byEntry[f.Entry] = f
	}
	var last error
	for range pushRounds {
		var missing struct {
			Missing []int `json:"missing"`
		}
		if err := c.blobCall(ctx, "need", md, &missing); err != nil {
			return https.Digest{}, err
		}
		files := make([]callerio.BundleFile, 0, len(missing.Missing))
		var size int64
		for _, i := range missing.Missing {
			f, ok := byEntry[i]
			if !ok {
				return https.Digest{}, fmt.Errorf("%w: the box asked for entry %d, which is not a file of this bundle", wire.ErrProtocol, i)
			}
			files = append(files, f)
			size += f.Size
		}
		line := term.upload(name, size)
		err := c.sendFiles(line.count(ctx), b, files)
		line.erase()
		if err != nil {
			return https.Digest{}, err
		}
		var out struct {
			SHA  string `json:"sha"`
			Size int64  `json:"size"`
		}
		last = c.blobCall(ctx, "assemble", md, &out)
		switch {
		case last == nil:
			d, perr := https.ParseDigest(out.SHA)
			if perr != nil || out.Size <= 0 || out.Size > https.MaxBlob {
				return https.Digest{}, fmt.Errorf("%w: the box answered a malformed assembly", wire.ErrProtocol)
			}
			return d, nil
		case errors.Is(last, https.ErrBlobMissing):
			// The box dropped a blob between the answer and the assembly: ask again.
		default:
			return https.Digest{}, last
		}
	}
	return https.Digest{}, fmt.Errorf("the box kept losing blobs while assembling the bundle: %w", last)
}

// sendFiles uploads each file under the digest the manifest named, from a pool of at most MaxUploads workers: a file is
// opened only when a worker takes it, so a push of 50,000 files holds MaxUploads descriptors, not 50,000. The first
// failure ends the rest and is returned.
func (c *Caller) sendFiles(ctx context.Context, b *callerio.Bundle, files []callerio.BundleFile) error {
	ctx, cancel := context.WithCancelCause(ctx)
	defer cancel(nil)
	var wg sync.WaitGroup
	errs := make([]error, len(files))
	next := make(chan int)
	workers := min(https.MaxUploads, len(files))
	for range workers {
		wg.Add(1)
		go func() {
			defer wg.Done()
			for i := range next {
				if ctx.Err() != nil {
					continue // drain: the producer stops at the first failure
				}
				f := files[i]
				file, err := b.Open(ctx, f)
				if err == nil {
					err = c.client.UploadAs(ctx, file, https.Digest(f.SHA256))
					_ = file.Close()
				}
				if err != nil {
					errs[i] = fmt.Errorf("send %s: %w", f.Path, err)
					cancel(errs[i])
				}
			}
		}()
	}
feed:
	for i := range files {
		select {
		case next <- i:
		case <-ctx.Done():
			break feed
		}
	}
	close(next)
	wg.Wait()
	if cause := context.Cause(ctx); cause != nil && !errors.Is(cause, context.Canceled) {
		return cause
	}
	return errors.Join(errs...)
}

// blobCall runs one `_blob` call (need or assemble) through the member's serve and decodes its result into out.
func (c *Caller) blobCall(ctx context.Context, action string, md https.Digest, out any) error {
	args, err := json.Marshal(struct {
		Action string `json:"action"`
		SHA    string `json:"sha"`
	}{action, md.String()})
	if err != nil {
		return fmt.Errorf("encode _blob arguments: %w", err)
	}
	call := &wire.Call{V: wire.Version, ID: wire.CallID(rand.Text()), Verb: "_blob", Args: args, Reply: wire.ReplyText,
		Output: wire.OutputJSON, Cwd: "/", Env: map[string]string{}, FDs: []wire.FDSpec{}}
	var stderr strings.Builder
	exit, err := c.client.CallInputs(ctx, call, nil, https.Streams{Stdout: io.Discard, Stderr: &capped{w: &stderr, n: 2 << 10}}, nil, nil)
	if err != nil {
		return fmt.Errorf("_blob %s: %w", action, err)
	}
	if exit.Error != nil || exit.Code != 0 {
		return blobRefusal(action, &exit, stderr.String())
	}
	if err = json.Unmarshal(exit.Result, out); err != nil {
		return fmt.Errorf("%w: _blob %s answered %q", wire.ErrProtocol, action, truncate(string(exit.Result)))
	}
	return nil
}

// blobRefusal maps a refused `_blob` call to the https blob errors by its data.blob kind.
func blobRefusal(action string, exit *wire.Exit, stderr string) error {
	if exit.Error == nil {
		return fmt.Errorf("_blob %s exited %d: %s", action, exit.Code, strings.TrimSpace(stderr))
	}
	var data struct {
		Blob wire.BlobRefusal `json:"blob"`
	}
	if len(exit.Error.Data) > 0 && json.Unmarshal(exit.Error.Data, &data) == nil {
		switch data.Blob {
		case wire.BlobMissing, wire.BlobMismatch, wire.BlobRange, wire.BlobInput, wire.BlobSpace, wire.BlobInterrupted, wire.BlobStore:
			return fmt.Errorf("_blob %s: %w", action, &https.BlobError{Refusal: data.Blob, Message: exit.Error.Message})
		}
	}
	return fmt.Errorf("_blob %s refused (%s): %s", action, exit.Error.Code, exit.Error.Message)
}

// anonymous returns an unlinked temporary file holding data, positioned at its start.
func anonymous(data []byte) (*os.File, error) {
	f, err := os.CreateTemp("", "frostline-manifest-*")
	if err != nil {
		return nil, fmt.Errorf("stage the bundle manifest: %w", err)
	}
	_ = os.Remove(f.Name())
	if _, err = f.Write(data); err != nil {
		_ = f.Close()
		return nil, fmt.Errorf("stage the bundle manifest: %w", err)
	}
	return f, nil
}

// capped keeps the first n bytes written and drops the rest.
type capped struct {
	w io.Writer
	n int
}

func (c *capped) Write(p []byte) (int, error) {
	if keep := min(len(p), c.n); keep > 0 {
		_, _ = c.w.Write(p[:keep])
		c.n -= keep
	}
	return len(p), nil
}
