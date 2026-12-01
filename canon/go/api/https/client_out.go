package https

import (
	"context"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"strconv"
	"time"

	"frostline/api/wire"
)

// Parked outputs (design W2-serve §2, rev 2.2). A call's artifact over MaxInlineArtifact arrives as an artifact frame that
// names its sha256 and no chunks. The client notes it and fetches it with GET /v2/out only after the call's stream has
// ended, because a call holds one of MaxStreams slots for as long as it runs and a fetch inside it could deadlock them.
const (
	// maxParkedPerCall and maxParkedBytes bound what one call may announce; the announcement is checked before anything is
	// fetched, so a hostile box cannot make the client plan an unbounded download.
	maxParkedPerCall = 16
	maxParkedBytes   = MaxBlob
	outIdle          = 60 * time.Second
)

// parkedList is the parked artifacts one call announced.
type parkedList struct {
	items []wire.Artifact
	bytes int64
}

func (p *parkedList) add(a wire.Artifact) error {
	if _, err := ParseDigest(a.Out); err != nil || a.Size <= 0 || a.Size > MaxBlob {
		return fmt.Errorf("%w: parked artifact %s is malformed", wire.ErrProtocol, a.Name)
	}
	if len(p.items) >= maxParkedPerCall || a.Size > maxParkedBytes-p.bytes {
		return fmt.Errorf("%w: parked artifact %s is %d bytes", ErrArtifact, a.Name, a.Size)
	}
	p.items = append(p.items, a)
	p.bytes += a.Size
	return nil
}

// publishParked fetches each parked artifact in announcement order and hands it to the sink as an inline one would be.
func (c *Client) publishParked(ctx context.Context, parked []wire.Artifact, sink ArtifactSink) error {
	for _, a := range parked {
		d, err := ParseDigest(a.Out)
		if err != nil {
			return fmt.Errorf("%w: parked artifact %s is malformed", wire.ErrProtocol, a.Name)
		}
		f, err := c.fetchOut(ctx, d, a.Size)
		if err != nil {
			return fmt.Errorf("https: output %s: %w", a.Name, err)
		}
		a.Out = ""
		err = sink(ctx, a, f)
		_ = f.Close()
		if err != nil {
			return err
		}
	}
	return nil
}

// fetchOut downloads a parked output into a private unlinked file and returns it positioned at its start. An interrupted
// transfer resumes with a Range from the bytes already written; one retry budget covers the whole fetch and refills
// whenever bytes arrive. The digest is checked over the whole file before it is returned.
func (c *Client) fetchOut(ctx context.Context, d Digest, size int64) (*os.File, error) {
	f, err := os.CreateTemp(c.tempDir, ".frostline-artifact-*")
	if err != nil {
		return nil, fmt.Errorf("https: output copy: %w", err)
	}
	if rerr := os.Remove(f.Name()); rerr != nil {
		_ = f.Close()
		return nil, fmt.Errorf("https: output copy: %w", rerr)
	}
	fail := func(err error) (*os.File, error) { _ = f.Close(); return nil, err }
	budget := c.retries()
	for got := int64(0); got < size; {
		n, gerr := c.getRange(ctx, d, f, got, size)
		if n > 0 {
			got += n
			budget = c.retries()
		}
		if gerr == nil || (n > 0 && got < size && isTransient(gerr)) {
			continue
		}
		if !isTransient(gerr) {
			return fail(gerr)
		}
		if werr := budget.spend(ctx, gerr); werr != nil {
			return fail(werr)
		}
	}
	sum, err := c.hash(ctx, f, size)
	if err != nil {
		return fail(err)
	}
	if sum != d {
		return fail(ErrOutMismatch)
	}
	if _, err := f.Seek(0, io.SeekStart); err != nil {
		return fail(fmt.Errorf("https: output copy: %w", err))
	}
	return f, nil
}

// getRange requests bytes from `from` to the end and writes what arrives at that offset of dst. It returns the bytes
// written, which stay valid when the transfer fails part way.
func (c *Client) getRange(ctx context.Context, d Digest, dst *os.File, from, size int64) (int64, error) {
	rctx, cancel := context.WithCancel(ctx)
	defer cancel()
	req, err := c.request(rctx, http.MethodGet, "/v2/out/"+d.String(), http.NoBody)
	if err != nil {
		return 0, err
	}
	req.Header.Set("Range", "bytes="+strconv.FormatInt(from, 10)+"-")
	resp, err := c.do(req)
	if err != nil {
		if errors.Is(err, ErrPin) {
			return 0, err
		}
		return 0, transient{err}
	}
	defer func() { _ = resp.Body.Close() }()
	if resp.StatusCode != http.StatusPartialContent {
		err := refused(resp)
		if resp.StatusCode >= 500 && resp.StatusCode != http.StatusInsufficientStorage {
			return 0, transient{err}
		}
		return 0, err
	}
	want := fmt.Sprintf("bytes %d-%d/%d", from, size-1, size)
	if resp.Header.Get("Content-Range") != want || resp.ContentLength != size-from {
		return 0, &RemoteError{Kind: KindProtocol, Status: resp.StatusCode, Message: "the box answered another range"}
	}
	idle := time.AfterFunc(c.outIdle, cancel) // a body that stops arriving ends this attempt; the next one resumes
	defer idle.Stop()
	buf := make([]byte, 256<<10)
	var wrote int64
	for wrote < size-from {
		m, rerr := resp.Body.Read(buf[:min(int64(len(buf)), size-from-wrote)])
		if m > 0 {
			idle.Reset(c.outIdle)
			if _, werr := dst.WriteAt(buf[:m], from+wrote); werr != nil {
				return wrote, fmt.Errorf("https: output copy: %w", werr)
			}
			wrote += int64(m)
		}
		if rerr != nil {
			if errors.Is(rerr, io.EOF) && wrote == size-from {
				break
			}
			if cerr := context.Cause(ctx); cerr != nil {
				return wrote, fmt.Errorf("https: %w", cerr)
			}
			return wrote, transient{fmt.Errorf("https: output body: %w", rerr)}
		}
	}
	var probe [1]byte
	if m, _ := resp.Body.Read(probe[:]); m != 0 {
		return wrote, &RemoteError{Kind: KindProtocol, Status: resp.StatusCode, Message: "the box sent more than the range"}
	}
	return wrote, nil
}
