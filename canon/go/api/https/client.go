package https

import (
	"bytes"
	"compress/gzip"
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"os"
	"strconv"
	"sync"
	"sync/atomic"
	"time"

	"frostline/api/wire"
	"frostline/internal/sampler"
)

// Streams holds caller-side standard streams and the event hook for a call.
//
// Stdin is nil when the verb reads none. Call owns it until Call returns. When Stdin has a working SetReadDeadline (an
// *os.File on a pipe, a socket or a non-blocking terminal), Call wakes a blocked read when the call ends, waits for its
// reader to stop and clears the deadline, so the caller can reuse the source. Any other reader may still be blocked in
// one Read after Call returns. A read error other than io.EOF cancels the call and is what Call returns.
type Streams struct {
	Stdin  io.Reader
	Stdout io.Writer
	Stderr io.Writer
	// Events receives the call's progress and structured stream events in order; nil drops them.
	Events func(wire.Event)
}

// ArtifactSink publishes one artifact. The file is a private, unlinked copy positioned at its start; the client closes it
// when the sink returns. The sink runs only once the next frame shows the artifact ended (no further chunk), so a verb that
// sends an artifact and then waits delivers it when its next frame or its exit arrives. The call holds one of the Client's
// MaxStreams slots while its sink runs: a sink (or an Events hook, or a Stdout/Stderr writer) must not make its own
// request on the same Client and wait for it, or MaxStreams such calls deadlock. Fetch large outputs after the call.
type ArtifactSink func(context.Context, wire.Artifact, *os.File) error

// Client calls one member's serve. One Client may run several calls at once, and keeps at most MaxStreams requests open:
// a further call waits for a slot (saying so on its Stderr after slotNotice), and nothing that runs inside a call may
// wait on another request of the same Client (see ArtifactSink).
type Client struct {
	base       *url.URL
	http       *http.Client
	streams    chan struct{}
	uploads    chan struct{}
	token      string
	tempDir    string
	retry      []time.Duration
	build      Build
	inline     int64
	perCall    int64
	hashChunk  int
	outIdle    time.Duration
	exitGrace  time.Duration
	slotNotice time.Duration
	refusals   atomic.Int64
	plain      bool
}

// NewClient pins the server key and sends the token and the running build with every request. tempDir holds unlinked
// artifact copies while they are published ("" is the system default).
func NewClient(base string, pin Pin, token string, build Build, tempDir string) (*Client, error) {
	u, err := url.Parse(base)
	if err != nil || u.Scheme != "https" || u.Host == "" || u.Path != "" || u.User != nil {
		return nil, fmt.Errorf("%w: %q: want https://HOST:PORT", ErrEndpoint, base)
	}
	transport := clientTransport(pin, 30*time.Second, 15*time.Second)
	return newClient(u, &http.Client{Transport: transport, CheckRedirect: noRedirect}, token, build, tempDir), nil
}

// DialTLS opens a connection to the box that has finished its TLS handshake with the pinned key (ClientTLS) and offered h2.
type DialTLS func(ctx context.Context) (net.Conn, error)

// NewClientVia is NewClient over a transport of the caller's: every connection comes from dial, which must check the pin
// itself (an ssh-carried context: cli/remote). base still names the box in requests; nothing dials it.
func NewClientVia(base string, dial DialTLS, token string, build Build, tempDir string) (*Client, error) {
	u, err := url.Parse(base)
	if err != nil || u.Scheme != "https" || u.Host == "" || u.Path != "" || u.User != nil || dial == nil {
		return nil, fmt.Errorf("%w: %q: want https://HOST:PORT", ErrEndpoint, base)
	}
	transport := clientTransport(Pin{}, 30*time.Second, 15*time.Second)
	transport.TLSClientConfig = nil
	transport.DialContext = nil
	transport.DialTLSContext = func(ctx context.Context, _, _ string) (net.Conn, error) { return dial(ctx) }
	return newClient(u, &http.Client{Transport: transport, CheckRedirect: noRedirect}, token, build, tempDir), nil
}

// neverConnected reports a request whose connection did not open.
func neverConnected(err error) bool {
	var op *net.OpError
	if !errors.As(err, &op) {
		return false
	}
	return op.Op == "dial"
}

// dialTimeout is how long a connection to the box may take to open.
const dialTimeout = 15 * time.Second

// clientTransport is the pinned HTTP/2 transport. Pings on a quiet connection end a call whose server died silently or
// whose path dropped, instead of waiting for the caller's context.
func clientTransport(pin Pin, pingEvery, pingTimeout time.Duration) *http.Transport {
	protocols := new(http.Protocols)
	protocols.SetHTTP2(true)
	return &http.Transport{
		TLSClientConfig:     ClientTLS(pin),
		Protocols:           protocols,
		ForceAttemptHTTP2:   true,
		DialContext:         (&net.Dialer{Timeout: dialTimeout}).DialContext, // the system's own gives up after 75 s on a Mac
		TLSHandshakeTimeout: 15 * time.Second,
		IdleConnTimeout:     90 * time.Second,
		HTTP2:               &http.HTTP2Config{SendPingTimeout: pingEvery, PingTimeout: pingTimeout},
		Proxy:               nil, // a pinned direct connection: an HTTP proxy would only see opaque TLS anyway
	}
}

func newClient(u *url.URL, hc *http.Client, token string, build Build, tempDir string) *Client {
	return &Client{base: u, http: hc, token: token, build: build, tempDir: tempDir,
		retry:  []time.Duration{500 * time.Millisecond, time.Second, 2 * time.Second, 4 * time.Second},
		inline: MaxInlineArtifact, perCall: maxCallArtifacts, hashChunk: 1 << 20, outIdle: outIdle, exitGrace: 10 * time.Second, slotNotice: 2 * time.Second,
		streams: make(chan struct{}, MaxStreams), uploads: make(chan struct{}, MaxUploads)}
}

func noRedirect(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }

func (c *Client) request(ctx context.Context, method, path string, body io.Reader) (*http.Request, error) {
	u := *c.base
	u.Path = path
	req, err := http.NewRequestWithContext(ctx, method, u.String(), body)
	if err != nil {
		return nil, fmt.Errorf("https: %w", err)
	}
	req.Header.Set("Authorization", "Bearer "+c.token)
	req.Header.Set(HeaderClient, c.build.header())
	return req, nil
}

// refused decodes a non-200 answer into UpdateRequired or RemoteError. The kind and the update fields come from headers,
// which a HEAD answer carries too; the body only adds a message. An answer whose kind is unknown or does not match its
// status is not trusted as a refusal.
func refused(resp *http.Response) error {
	unexpected := &RemoteError{Kind: KindUnavailable, Status: resp.StatusCode, Message: "unexpected answer " + resp.Status}
	kind := Kind(resp.Header.Get(HeaderError))
	if !kind.known() || status(kind) != resp.StatusCode {
		return unexpected
	}
	if kind == KindClientUpdate {
		target := resp.Header.Get(HeaderUpdateTarget)
		var want Digest
		if v := resp.Header.Get(HeaderUpdateWant); v != "" {
			d, err := ParseDigest(v)
			if err != nil {
				return unexpected
			}
			want = d
		}
		if target != "" && !validTarget(target) {
			return unexpected
		}
		return &UpdateRequired{Target: Target(target), Want: want}
	}
	var r refusal
	body, _ := io.ReadAll(io.LimitReader(resp.Body, 64<<10))
	if json.Unmarshal(body, &r) != nil || r.Error != kind {
		r.Message = ""
	}
	return &RemoteError{Kind: kind, Status: resp.StatusCode, Message: r.Message}
}

// Upload sends a regular file as a content-addressed blob and returns its digest. It resumes from the server's durable
// offset, so an interrupted upload continues where it stopped, across reconnects and serve restarts. After a failed or
// unacknowledged write it re-reads the durable state instead of resending blindly. One retry budget covers every
// reconciliation and write; it is refilled whenever the durable offset advances. At most MaxUploads uploads of one Client
// run at once; the others wait.
func (c *Client) Upload(ctx context.Context, f *os.File) (Digest, error) {
	if err := c.acquireUpload(ctx); err != nil {
		return Digest{}, err
	}
	defer c.releaseUpload()
	info, err := regularSize(f)
	if err != nil {
		return Digest{}, err
	}
	d, err := c.hash(ctx, f, info)
	if err != nil {
		return Digest{}, err
	}
	return d, c.send1(ctx, f, d, info)
}

// UploadAs sends a regular file whose digest the caller already computed (a bundle manifest names every file's digest
// before any upload). The box verifies the digest when the last byte arrives, so a file that changed since it was hashed
// ends the upload with ErrDigestMismatch and leaves nothing committed.
func (c *Client) UploadAs(ctx context.Context, f *os.File, d Digest) error {
	if err := c.acquireUpload(ctx); err != nil {
		return err
	}
	defer c.releaseUpload()
	size, err := regularSize(f)
	if err != nil {
		return err
	}
	return c.send1(ctx, f, d, size)
}

// UploadAll uploads every file, at most MaxUploads at once, and returns their digests in order. The first failure cancels
// the others and is returned.
func (c *Client) UploadAll(ctx context.Context, files []*os.File) ([]Digest, error) {
	ctx, cancel := context.WithCancelCause(ctx)
	defer cancel(nil)
	digests := make([]Digest, len(files))
	errs := make([]error, len(files))
	var wg sync.WaitGroup
	for i, f := range files {
		wg.Add(1)
		go func() {
			defer wg.Done()
			digests[i], errs[i] = c.Upload(ctx, f)
			if errs[i] != nil {
				cancel(errs[i])
			}
		}()
	}
	wg.Wait()
	if cause := context.Cause(ctx); cause != nil && !errors.Is(cause, context.Canceled) {
		return nil, cause
	}
	for _, err := range errs {
		if err != nil {
			return nil, err
		}
	}
	return digests, nil
}

func (c *Client) acquireUpload(ctx context.Context) error {
	select {
	case c.uploads <- struct{}{}:
		return nil
	case <-ctx.Done():
		return fmt.Errorf("https: %w", context.Cause(ctx))
	}
}

func (c *Client) releaseUpload() { <-c.uploads }

func regularSize(f *os.File) (int64, error) {
	info, err := f.Stat()
	if err != nil {
		return 0, fmt.Errorf("https: %w", err)
	}
	if !info.Mode().IsRegular() || info.Size() > MaxBlob {
		return 0, fmt.Errorf("https: %s is not a regular file of at most 4 GiB", f.Name())
	}
	return info.Size(), nil
}

type uploadProgress struct{}

// WithUploadProgress has every upload under ctx report the bytes of its blob the box newly holds, those it already had
// included, so a finished upload has reported the whole size. report is called from several uploads at once.
func WithUploadProgress(ctx context.Context, report func(int64)) context.Context {
	return context.WithValue(ctx, uploadProgress{}, report)
}

// send1 uploads the blob d of size bytes held by f, from whatever the box already has.
func (c *Client) send1(ctx context.Context, f *os.File, d Digest, size int64) error {
	budget := c.retries()
	st, err := c.stat(ctx, d, budget)
	high := st.Offset // the furthest durable offset seen, from any uploader
	advanced := func(s BlobState) {
		// Progress past the high-water mark, by this upload or a concurrent one, refills the budget. The mark only grows and
		// is bounded by the size, so a server that moves the offset back and forth cannot keep the loop alive.
		if s.Committed || s.Offset > high {
			high, budget = max(high, s.Offset), c.retries()
		}
	}
	report, _ := ctx.Value(uploadProgress{}).(func(int64))
	var reported int64
	for err == nil {
		if err = checkProgress(st, size, d); err != nil {
			break
		}
		if report != nil && st.Offset > reported {
			report(st.Offset - reported)
			reported = st.Offset
		}
		if st.Committed {
			break
		}
		var next BlobState
		next, err = c.put(ctx, f, d, size, st.Offset)
		switch {
		case err == nil && (next.Committed || next.Offset > st.Offset):
			advanced(next)
			st = next
		case err == nil:
			err = fmt.Errorf("%w: the box did not advance %s", ErrBlobRange, d)
		case isTransient(err) || errors.Is(err, ErrBlobRange):
			// The write may have landed, or another upload moved the blob on: continue from what is durable.
			if err = budget.spend(ctx, err); err == nil {
				if st, err = c.stat(ctx, d, budget); err == nil {
					advanced(st)
				}
			}
		}
	}
	return err
}

// checkProgress checks a server state against the local file: the same total, an offset inside it.
func checkProgress(st BlobState, size int64, d Digest) error {
	switch {
	case st.Committed && st.Size != size:
		return &RemoteError{Kind: KindProtocol, Message: fmt.Sprintf("the box committed %s at a different size", d)}
	case st.Size != 0 && st.Size != size:
		return fmt.Errorf("%w: the box holds a different size for %s", ErrBlobRange, d)
	case st.Offset > size:
		return &RemoteError{Kind: KindProtocol, Message: fmt.Sprintf("the box holds more of %s than the file has", d)}
	}
	return nil
}

func (c *Client) hash(ctx context.Context, f *os.File, size int64) (Digest, error) {
	h := sha256.New()
	buf := make([]byte, c.hashChunk)
	src := io.NewSectionReader(f, 0, size)
	for {
		if err := ctx.Err(); err != nil {
			return Digest{}, fmt.Errorf("https: %w", err)
		}
		n, err := src.Read(buf)
		h.Write(buf[:n])
		if errors.Is(err, io.EOF) {
			break
		}
		if err != nil {
			return Digest{}, fmt.Errorf("https: hash %s: %w", f.Name(), err)
		}
	}
	var d Digest
	h.Sum(d[:0])
	return d, nil
}

func (c *Client) stat(ctx context.Context, d Digest, budget *retries) (BlobState, error) {
	for {
		req, err := c.request(ctx, http.MethodHead, "/v2/blob/"+d.String(), http.NoBody)
		if err != nil {
			return BlobState{}, err
		}
		st, err := c.blobAnswer(req)
		if err == nil || !isTransient(err) {
			return st, err
		}
		if werr := budget.spend(ctx, err); werr != nil {
			return BlobState{}, werr
		}
	}
}

// put sends one request of at most MaxBlobRequest bytes from offset, gzipped when that makes it smaller.
func (c *Client) put(ctx context.Context, f *os.File, d Digest, size, offset int64) (BlobState, error) {
	n := min(size-offset, MaxBlobRequest)
	var body io.Reader = io.NewSectionReader(f, offset, n)
	replay := func() (io.ReadCloser, error) { return io.NopCloser(io.NewSectionReader(f, offset, n)), nil }
	length, encoded := n, false
	if n > 0 && !c.plain {
		packed, err := compress(ctx, io.NewSectionReader(f, offset, n), n)
		if err != nil {
			return BlobState{}, err
		}
		if packed != nil {
			body, length, encoded = bytes.NewReader(packed), int64(len(packed)), true
			replay = func() (io.ReadCloser, error) { return io.NopCloser(bytes.NewReader(packed)), nil }
		}
	}
	req, err := c.request(ctx, http.MethodPut, "/v2/blob/"+d.String(), body)
	if err != nil {
		return BlobState{}, err
	}
	// A stream serve refused never reached it: the transport resends the same range.
	req.GetBody = replay
	req.ContentLength = length
	if encoded {
		req.Header.Set("Content-Encoding", encodingGzip)
	}
	if size == 0 {
		req.Body, req.ContentLength = http.NoBody, 0
		req.Header.Set("Content-Range", "bytes */0")
	} else {
		req.Header.Set("Content-Range", fmt.Sprintf("bytes %d-%d/%d", offset, offset+n-1, size))
	}
	return c.blobAnswer(req)
}

// compress gzips n bytes and returns the stream, or nil when it is not enough smaller than the bytes to be worth sending
// (a stream that is no smaller than the bytes it carries only costs the box a decode).
func compress(ctx context.Context, src io.Reader, n int64) ([]byte, error) {
	var out bytes.Buffer
	zw, err := gzip.NewWriterLevel(&out, gzip.BestSpeed)
	if err != nil {
		return nil, fmt.Errorf("https: %w", err)
	}
	buf := make([]byte, 256<<10)
	for {
		if err = ctx.Err(); err != nil {
			return nil, fmt.Errorf("https: %w", err)
		}
		k, rerr := src.Read(buf)
		if _, err = zw.Write(buf[:k]); err != nil {
			return nil, fmt.Errorf("https: gzip: %w", err)
		}
		if int64(out.Len()) >= n-n/16 { // already not worth it: stop spending CPU
			return nil, nil
		}
		if errors.Is(rerr, io.EOF) {
			break
		}
		if rerr != nil {
			return nil, fmt.Errorf("https: read upload: %w", rerr)
		}
	}
	if err = zw.Close(); err != nil {
		return nil, fmt.Errorf("https: gzip: %w", err)
	}
	if int64(out.Len()) >= n-n/16 {
		return nil, nil
	}
	return out.Bytes(), nil
}

func (c *Client) blobAnswer(req *http.Request) (BlobState, error) {
	resp, err := c.do(req)
	if err != nil {
		if errors.Is(err, ErrPin) { // another key answered: retrying reaches the same box
			return BlobState{}, err
		}
		return BlobState{}, transient{err}
	}
	defer func() { _ = resp.Body.Close() }()
	if resp.StatusCode != http.StatusOK {
		err := refused(resp)
		if resp.StatusCode >= 500 && resp.StatusCode != http.StatusInsufficientStorage { // space is not cured by retrying
			return BlobState{}, transient{err}
		}
		return BlobState{}, err
	}
	st, ok := parseBlobState(resp.Header)
	if !ok {
		return BlobState{}, &RemoteError{Kind: KindProtocol, Status: resp.StatusCode, Message: "malformed blob state"}
	}
	return st, nil
}

// parseBlobState accepts only a consistent state: absent is empty, partial is short of its size, committed is whole.
func parseBlobState(h http.Header) (BlobState, bool) {
	offset, err1 := strconv.ParseInt(h.Get(HeaderOffset), 10, 64)
	size, err2 := strconv.ParseInt(h.Get(HeaderSize), 10, 64)
	if err1 != nil || err2 != nil || offset < 0 || size < 0 || size > MaxBlob || offset > size {
		return BlobState{}, false
	}
	st := BlobState{Offset: offset, Size: size}
	switch h.Get(HeaderBlob) {
	case stateAbsent:
		return st, offset == 0 && size == 0
	case statePartial:
		return st, offset < size
	case stateCommitted:
		st.Committed = true
		return st, offset == size
	default:
		return BlobState{}, false
	}
}

// transient marks a failure worth retrying: a lost connection or a 5xx.
type transient struct{ error }

func (t transient) Unwrap() error { return t.error }

func isTransient(err error) bool {
	var t transient
	return errors.As(err, &t)
}

// retries is one upload's shared retry budget.
type retries struct {
	giveUp func(error) bool // a failure that is not retried; nil retries every transient one
	waits  []time.Duration
}

func (c *Client) retries() *retries { return &retries{waits: c.retry} }

// spend takes one retry, or returns cause when none is left.
func (r *retries) spend(ctx context.Context, cause error) error {
	if len(r.waits) == 0 || (r.giveUp != nil && r.giveUp(cause)) {
		return cause
	}
	wait := r.waits[0]
	r.waits = r.waits[1:]
	if err := sampler.Pause(ctx, wait); err != nil { // a retry delay
		return fmt.Errorf("https: %w", err)
	}
	return nil
}

// deadliner is a reader whose blocked Read can be woken.
type deadliner interface {
	SetReadDeadline(t time.Time) error
}

// Input is one descriptor of a call: a file to upload, or a blob already committed on the box (a bundle the caller
// assembled there). Exactly one is set.
type Input struct {
	File *os.File
	Blob *Digest
}

// Files returns one Input per file.
func Files(files []*os.File) []Input {
	inputs := make([]Input, len(files))
	for i, f := range files {
		inputs[i] = Input{File: f}
	}
	return inputs
}

// Call uploads the call's descriptors, then runs the call over one stream and returns its exit frame. The first interrupt
// sends cancel; the second resets the stream and returns ErrInterrupted.
func (c *Client) Call(ctx context.Context, call *wire.Call, files []*os.File, streams Streams, interrupts <-chan os.Signal,
	artifacts ArtifactSink,
) (wire.Exit, error) {
	return c.CallInputs(ctx, call, Files(files), streams, interrupts, artifacts)
}

// CallInputs is Call with inputs that may already be on the box. Files are uploaded at most MaxUploads at once.
func (c *Client) CallInputs(ctx context.Context, call *wire.Call, inputs []Input, streams Streams, interrupts <-chan os.Signal,
	artifacts ArtifactSink,
) (wire.Exit, error) {
	if len(inputs) != len(call.FDs) {
		return wire.Exit{}, errors.New("https: one input per call descriptor is required")
	}
	for _, in := range inputs {
		if (in.File == nil) == (in.Blob == nil) {
			return wire.Exit{}, errors.New("https: an input is a file or a blob")
		}
	}
	first, err := wire.AppendFrame(nil, *call)
	if err != nil {
		return wire.Exit{}, fmt.Errorf("https: encode call: %w", err)
	}
	ctx, cancel := context.WithCancelCause(ctx)
	defer cancel(nil)
	uploaded := make(chan struct{}) // the descriptors are uploaded: an interrupt now cancels the call, not the upload
	done := make(chan struct{})
	defer close(done)
	body := newCallBody(first, &c.refusals)
	defer body.close(nil)
	go watch(done, uploaded, interrupts, body, cancel)
	slots, err := c.uploadInputs(ctx, call, inputs)
	if err != nil {
		if errors.Is(context.Cause(ctx), ErrInterrupted) {
			return wire.Exit{}, ErrInterrupted // nothing was sent to the device
		}
		return wire.Exit{}, err
	}
	// The call's stream slot is taken before the call counts as started, so a first interrupt while it waits behind
	// MaxStreams open calls aborts it here instead of queueing a cancel for a verb that has not run.
	notice := func() {
		if streams.Stderr != nil {
			_, _ = fmt.Fprintf(streams.Stderr, "frostline: waiting for one of the %d open calls to finish\n", MaxStreams)
		}
	}
	if aerr := c.acquire(ctx, notice); aerr != nil {
		if errors.Is(context.Cause(ctx), ErrInterrupted) {
			return wire.Exit{}, ErrInterrupted // nothing was sent to the device
		}
		return wire.Exit{}, aerr
	}
	close(uploaded)
	// The transport reads the request body without watching ctx: only a failed body read resets the stream, so the end of
	// ctx (an interrupt, a deadline, a stdin failure) must fail the body.
	stopBody := context.AfterFunc(ctx, func() { body.close(context.Cause(ctx)) })
	defer stopBody()
	req, err := c.request(ctx, http.MethodPost, "/v2/call", body.attempt())
	if err != nil {
		<-c.streams
		return wire.Exit{}, err
	}
	// GetBody lets the transport resend the call when its stream was refused, which Go judges unprocessed: REFUSED_STREAM,
	// an unprocessed GOAWAY, or a peer's PROTOCOL_ERROR before any response. That serve never ran such a call rests on serve
	// being the direct peer and Go's h2 server, which resets with PROTOCOL_ERROR only on a stream over its limit, before any
	// handler runs. Serve also refuses a call id it already dispatched (duplicate), so even a resend of a call that did
	// reach the core never runs twice.
	req.GetBody = body.retry
	req.Header.Set(HeaderSlots, formatSlots(slots))
	req.Header.Set("Content-Type", frames)
	var parked parkedList
	exit, err := c.exchange(ctx, req, body, streams, artifacts, cancel, &parked)
	if err != nil {
		if cause := context.Cause(ctx); errors.Is(cause, ErrInterrupted) || errors.Is(cause, errStdin) {
			return wire.Exit{}, cause
		}
		return wire.Exit{}, err
	}
	// The call's stream ended and its slot is free: parked outputs are fetched now, never from inside the call.
	if perr := c.publishParked(ctx, parked.items, artifacts); perr != nil {
		if cause := context.Cause(ctx); errors.Is(cause, ErrInterrupted) {
			return wire.Exit{}, cause
		}
		// The call is over and ran: its exit code is real even though the output is not here (REVIEW-1666 item 4).
		return exit, &OutputError{Exit: exit, Err: perr}
	}
	return exit, nil
}

// uploadInputs puts every file input on the box, at most MaxUploads at once, and names each input's blob.
func (c *Client) uploadInputs(ctx context.Context, call *wire.Call, inputs []Input) ([]Slot, error) {
	slots := make([]Slot, len(inputs))
	var files []*os.File
	var at []int
	for i, in := range inputs {
		slots[i].Name = call.FDs[i].Name
		if in.Blob != nil {
			slots[i].Blob = *in.Blob
			continue
		}
		files, at = append(files, in.File), append(at, i)
	}
	digests, err := c.UploadAll(ctx, files)
	if err != nil {
		return nil, err
	}
	for k, i := range at {
		slots[i].Blob = digests[k]
	}
	return slots, nil
}

// exchange sends the call and relays its stream. stdin is pumped only once the response has started: serve answers
// after the call reached the core, and until then the transport may still retry a stream that serve refused.
func (c *Client) exchange(ctx context.Context, req *http.Request, body *callBody, streams Streams, artifacts ArtifactSink,
	cancel context.CancelCauseFunc, parked *parkedList,
) (wire.Exit, error) {
	resp, err := c.send(req) // Call holds the slot
	body.started()
	if err != nil {
		return wire.Exit{}, err
	}
	defer func() { _ = resp.Body.Close() }()
	if resp.StatusCode != http.StatusOK {
		return wire.Exit{}, refused(resp)
	}
	if streams.Stdin != nil {
		pumped := make(chan struct{})
		go func() {
			defer close(pumped)
			if perr := pumpStdin(ctx, streams.Stdin, body); perr != nil {
				cancel(perr)
			}
		}()
		defer stopPump(streams.Stdin, body, pumped)
	}
	return c.receive(ctx, resp.Body, streams, artifacts, parked)
}

// do sends one request once a stream slot is free and holds the slot until the response body is closed. One Client keeps
// at most MaxStreams requests open, so no connection carries more streams than serve allows (see MaxStreams).
func (c *Client) do(req *http.Request) (*http.Response, error) {
	if err := c.acquire(req.Context(), nil); err != nil {
		return nil, err
	}
	return c.send(req)
}

// acquire takes a stream slot, or stops with ctx. A wait longer than slotNotice calls notice once.
func (c *Client) acquire(ctx context.Context, notice func()) error {
	select {
	case c.streams <- struct{}{}:
		return nil
	default:
	}
	timer := time.NewTimer(c.slotNotice)
	defer timer.Stop()
	for {
		select {
		case c.streams <- struct{}{}:
			return nil
		case <-ctx.Done():
			return fmt.Errorf("https: %w", context.Cause(ctx))
		case <-timer.C:
			if notice != nil {
				notice()
			}
		}
	}
}

// send makes a request on a slot the caller holds, and frees it when the request fails or its response body is closed.
func (c *Client) send(req *http.Request) (*http.Response, error) {
	resp, err := c.http.Do(req)
	if err != nil {
		<-c.streams
		return nil, fmt.Errorf("https: %w", err)
	}
	resp.Body = &slotBody{ReadCloser: resp.Body, release: sync.OnceFunc(func() { <-c.streams })}
	return resp, nil
}

// slotBody frees the request's stream slot when the response body is closed.
type slotBody struct {
	io.ReadCloser
	release func()
}

func (b *slotBody) Close() error {
	err := b.ReadCloser.Close()
	b.release()
	return err //nolint:wrapcheck // the transport's own close error
}

// stopPump ends the request body and, when stdin can be woken, waits for the stdin reader to stop.
func stopPump(stdin io.Reader, body *callBody, pumped <-chan struct{}) {
	body.close(nil)
	d, ok := stdin.(deadliner)
	if !ok || d.SetReadDeadline(time.Unix(1, 0)) != nil {
		return // not interruptible: documented on Streams.Stdin
	}
	<-pumped
	_ = d.SetReadDeadline(time.Time{})
}

// errStdin marks a local stdin failure that cancelled the call.
var errStdin = errors.New("https: read stdin")

// errBodyRetry ends the pipe of a request attempt that the transport is retrying.
var errBodyRetry = errors.New("https: request retried")

// callBody is the request body of one call. Until the response starts, the transport may retry a stream that serve
// refused (REFUSED_STREAM, so serve never saw it) through Request.GetBody. Each attempt reads its own pipe, which first
// replays every frame written so far: the call frame, and a cancel if one was sent. stdin is pumped only after the
// response has started, so no attempt that can be retried has consumed any input.
type callBody struct {
	cur      *bodyAttempt // the attempt the transport reads now; guarded by cmu
	closed   error        // set once the body is closed for good; guarded by cmu
	refusals *atomic.Int64
	log      [][]byte    // frames an attempt replays, kept until the response starts; guarded by mu
	mu       sync.Mutex  // serialises frame writes; held while a write blocks on the transport
	cmu      sync.Mutex  // guards cur and closed; never held across a write
	begun    atomic.Bool // the response started: nothing is retried and frames are no longer kept
	isClosed bool
}

type bodyAttempt struct {
	pr       *io.PipeReader
	pw       *io.PipeWriter
	replayed bool // the replay is written: later frames go straight to the pipe; guarded by callBody.mu
}

func newCallBody(first []byte, refusals *atomic.Int64) *callBody {
	b := &callBody{log: [][]byte{first}, refusals: refusals}
	b.cur = b.newAttempt()
	return b
}

// newAttempt starts a pipe whose first bytes are the frames written so far.
func (b *callBody) newAttempt() *bodyAttempt {
	pr, pw := io.Pipe()
	a := &bodyAttempt{pr: pr, pw: pw}
	go func() {
		b.mu.Lock()
		defer b.mu.Unlock()
		for _, frame := range b.log {
			if _, err := a.pw.Write(frame); err != nil {
				return
			}
		}
		a.replayed = true
	}()
	return a
}

// attempt is the body of the first request.
func (b *callBody) attempt() io.ReadCloser {
	b.cmu.Lock()
	defer b.cmu.Unlock()
	return b.cur.pr
}

// retry is Request.GetBody: a fresh attempt, unless the call already ended or its response started.
func (b *callBody) retry() (io.ReadCloser, error) {
	b.cmu.Lock()
	old := b.cur
	b.cmu.Unlock()
	_ = old.pr.CloseWithError(errBodyRetry) // wakes a write blocked on the refused stream
	if b.begun.Load() {
		return nil, errors.New("https: the call's response started; not retried")
	}
	b.cmu.Lock()
	defer b.cmu.Unlock()
	if b.isClosed {
		return nil, fmt.Errorf("https: the call ended before a retry: %w", b.closedErr())
	}
	b.cur = b.newAttempt()
	b.refusals.Add(1)
	return b.cur.pr, nil
}

func (b *callBody) closedErr() error {
	if b.closed != nil {
		return b.closed
	}
	return io.EOF
}

// started marks the response as begun: no attempt is retried after this, and frames are no longer kept.
func (b *callBody) started() {
	b.begun.Store(true)
}

// close ends the body for good: the current attempt's reader sees err, or io.EOF when err is nil.
func (b *callBody) close(err error) {
	b.cmu.Lock()
	defer b.cmu.Unlock()
	if !b.isClosed {
		b.isClosed, b.closed = true, err
	}
	_ = b.cur.pw.CloseWithError(b.closed)
}

func (b *callBody) raw(frame []byte) error {
	b.mu.Lock()
	defer b.mu.Unlock()
	b.cmu.Lock()
	a := b.cur
	b.cmu.Unlock()
	keep := !b.begun.Load()
	if keep {
		b.log = append(b.log, frame)
		if !a.replayed {
			return nil // the attempt's replay writes it
		}
	} else {
		b.log = nil
	}
	_, err := a.pw.Write(frame)
	if err != nil && keep {
		return nil // kept for the replay if the transport retries; otherwise the call fails anyway
	}
	return err //nolint:wrapcheck // a pipe error only ends the pump
}

func (b *callBody) send(frame wire.Frame) error {
	enc, err := wire.AppendFrame(nil, frame)
	if err != nil {
		return fmt.Errorf("https: encode: %w", err)
	}
	return b.raw(enc)
}

// pumpStdin forwards stdin until io.EOF, which it sends as stdin_eof. Any other read error is returned so the call is
// cancelled: a prefix followed by a failure must never look like a complete input.
func pumpStdin(ctx context.Context, stdin io.Reader, out *callBody) error {
	buf := make([]byte, 64<<10)
	for {
		n, err := stdin.Read(buf)
		if n > 0 {
			if out.send(wire.Stdin{B64: buf[:n]}) != nil {
				return nil //nolint:nilerr // the request body is closed: the call ended, and so does the pump
			}
		}
		switch {
		case err == nil:
		case errors.Is(err, io.EOF):
			_ = out.send(wire.StdinEOF{})
			return nil
		case ctx.Err() != nil:
			return nil //nolint:nilerr // woken because the call ended: not a stdin failure
		default:
			return fmt.Errorf("%w: %w", errStdin, err)
		}
	}
}

// watch handles interrupts. While the descriptors upload, the first interrupt cancels everything: no call frame is sent.
// Once the call is on its way, the first sends cancel (after the call frame, on every attempt) and the second resets the
// stream.
func watch(done, uploaded <-chan struct{}, interrupts <-chan os.Signal, out *callBody, cancel context.CancelCauseFunc) {
	sent := false
	for {
		select {
		case <-done:
			return
		case _, ok := <-interrupts:
			if !ok {
				return
			}
			select {
			case <-uploaded:
			default:
				cancel(ErrInterrupted)
				return
			}
			if sent {
				cancel(ErrInterrupted)
				return
			}
			sent = true
			go func() { _ = out.send(wire.Cancel{Reason: "interrupted"}) }() // the body may block; the call's end frees it
		}
	}
}

// frameReader reads server frames with one frame of lookahead.
type frameReader struct {
	r      io.Reader
	peeked wire.Frame
	err    error
	have   bool
}

func (f *frameReader) peek() (wire.Frame, error) {
	if !f.have {
		f.peeked, f.err = wire.ReadFrame(f.r, wire.FromServer, false)
		f.have = true
	}
	return f.peeked, f.err
}

func (f *frameReader) next() (wire.Frame, error) {
	frame, err := f.peek()
	f.have = false
	return frame, err
}

func streamError(err error) error {
	if errors.Is(err, io.EOF) {
		return ErrStream
	}
	return fmt.Errorf("https: %w", err)
}

func (c *Client) receive(ctx context.Context, body io.ReadCloser, streams Streams, artifacts ArtifactSink,
	parked *parkedList,
) (wire.Exit, error) {
	in := &frameReader{r: body}
	budget := c.perCall
	for {
		frame, err := in.next()
		if err != nil {
			return wire.Exit{}, streamError(err)
		}
		switch f := frame.(type) {
		case wire.Out:
			if err := write(streams.Stdout, f.B64); err != nil {
				return wire.Exit{}, err
			}
		case wire.Err:
			if err := write(streams.Stderr, f.B64); err != nil {
				return wire.Exit{}, err
			}
		case wire.Artifact:
			if err := c.artifact(ctx, in, f, artifacts, &budget, parked); err != nil {
				return wire.Exit{}, err
			}
		case wire.Event:
			if streams.Events != nil {
				streams.Events(f)
			}
		case wire.Exit:
			// The exit is the last frame: the stream must end cleanly right after it, and soon.
			grace := time.AfterFunc(c.exitGrace, func() { _ = body.Close() })
			extra, err := in.next()
			grace.Stop()
			if !errors.Is(err, io.EOF) {
				if err == nil {
					return wire.Exit{}, fmt.Errorf("%w: a %s frame follows the exit frame", wire.ErrProtocol, extra.Type())
				}
				return wire.Exit{}, fmt.Errorf("%w: the stream did not end after the exit frame: %w", wire.ErrProtocol, err)
			}
			return f, nil
		case wire.Accepted:
		case wire.Chunk, wire.Call, wire.Stdin, wire.StdinEOF, wire.Cancel:
			return wire.Exit{}, fmt.Errorf("%w: unexpected %s frame", wire.ErrProtocol, frame.Type())
		}
	}
}

func write(w io.Writer, b []byte) error {
	if w == nil {
		return nil
	}
	if _, err := w.Write(b); err != nil {
		return fmt.Errorf("https: write output: %w", err)
	}
	return nil
}

// artifact reads exactly the announced size of non-empty chunk frames into a private unlinked file, checks that no chunk
// follows, and only then hands the file to the sink. With no sink an artifact is refused before anything is written
// locally, and so is an inline one over the inline budget. A parked artifact is not: it is fetched after the call (at most
// 4 GiB), so the sink can refuse it by name only after those bytes are on the laptop.
func (c *Client) artifact(ctx context.Context, in *frameReader, a wire.Artifact, sink ArtifactSink, budget *int64,
	parked *parkedList,
) error {
	if sink == nil {
		return fmt.Errorf("%w: unexpected artifact %s", wire.ErrProtocol, a.Name)
	}
	if a.Out != "" {
		return parked.add(a) // fetched after the call
	}
	if a.Size > c.inline || a.Size > *budget {
		return fmt.Errorf("%w: artifact %s is %d bytes", ErrArtifact, a.Name, a.Size)
	}
	*budget -= a.Size
	f, err := os.CreateTemp(c.tempDir, ".frostline-artifact-*")
	if err != nil {
		return fmt.Errorf("https: artifact copy: %w", err)
	}
	defer func() { _ = f.Close() }()
	if rerr := os.Remove(f.Name()); rerr != nil {
		return fmt.Errorf("https: artifact copy: %w", rerr)
	}
	malformed := fmt.Errorf("%w: artifact %s is not followed by exactly its size", wire.ErrProtocol, a.Name)
	for got := int64(0); got < a.Size; {
		frame, ferr := in.next()
		if ferr != nil {
			return fmt.Errorf("https: artifact %s: %w", a.Name, streamError(ferr))
		}
		chunk, ok := frame.(wire.Chunk)
		if !ok || len(chunk.B64) == 0 || int64(len(chunk.B64)) > a.Size-got {
			return malformed
		}
		if _, werr := f.Write(chunk.B64); werr != nil {
			return fmt.Errorf("https: artifact copy: %w", werr)
		}
		got += int64(len(chunk.B64))
	}
	// Look ahead: a further chunk means the artifact was longer than announced, and the sink must not publish a prefix.
	next, err := in.peek()
	if err != nil {
		return fmt.Errorf("https: artifact %s: %w", a.Name, streamError(err))
	}
	if _, ok := next.(wire.Chunk); ok {
		return malformed
	}
	if _, err := f.Seek(0, io.SeekStart); err != nil {
		return fmt.Errorf("https: artifact copy: %w", err)
	}
	return sink(ctx, a, f)
}

// emptyDigest is the digest of no bytes.
var emptyDigest = Digest(sha256.Sum256(nil))

// Check makes the cheapest authenticated request there is, a HEAD of the empty blob, so a login can prove the pinned key,
// the token and this build before it saves anything. The box answers 200 with the blob's state, or the refusal.
func (c *Client) Check(ctx context.Context) error {
	budget := c.retries()
	budget.giveUp = neverConnected // a box that cannot be connected to is said after one try: each waits dialTimeout
	_, err := c.stat(ctx, emptyDigest, budget)
	return err
}
