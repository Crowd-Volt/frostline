package https

import (
	"context"
	"errors"
	"fmt"
	"io"
	"os"
	"strconv"
	"strings"
	"time"

	"frostline/api/wire"
)

// Header names and fixed sizes of the protocol.
const (
	// HeaderClient carries "TARGET SHA256" of the running client binary.
	HeaderClient = "Frostline-Client"
	// HeaderSlots names the committed blob behind each call descriptor: "name=sha256,…" in the call's fds order.
	HeaderSlots = "Frostline-Slots"
	// HeaderBlob is a blob's state: absent, partial or committed.
	HeaderBlob = "Frostline-Blob"
	// HeaderOffset is the durable length of a blob.
	HeaderOffset = "Frostline-Offset"
	// HeaderSize is a blob's declared total size.
	HeaderSize = "Frostline-Size"
	// HeaderError carries the refusal kind on every refusal. A HEAD answer has no body, so the kind travels here and the
	// JSON body only adds a message.
	HeaderError = "Frostline-Error"
	// HeaderUpdateTarget and HeaderUpdateWant carry a client_update refusal: the target named and the digest the kit pins.
	HeaderUpdateTarget = "Frostline-Update-Target"
	HeaderUpdateWant   = "Frostline-Update-Want"

	// MaxStreams is serve's HTTP/2 stream limit per connection, and the most requests one Client keeps open at once. Go's
	// client transport learns the server's limit only from its SETTINGS frame, after a burst on a new connection may
	// already have opened more streams; serve refuses those. The build pin keeps both ends on the same value.
	MaxStreams = 32
	// MaxUploads bounds the blob uploads one Client runs at once (the default per-token request cap of serve).
	MaxUploads = 8
	// MaxBlobRequest bounds one PUT: an interrupted upload resumes at most this far back.
	MaxBlobRequest = 8 << 20
	// MaxBlob bounds one blob: the core's archive cap and its blob store's per-blob cap (design rev 2.4).
	MaxBlob = 4 << 30
	// MaxInlineArtifact bounds an artifact streamed as chunk frames. A larger output is parked by the core and fetched
	// with GET /v2/out and Range (S3, design §2).
	MaxInlineArtifact = wire.MaxInlineArtifact
	// maxCallArtifacts bounds the inline artifact bytes of one call on the client.
	maxCallArtifacts = 64 << 20
	// maxChunk is the largest chunk body the wire accepts.
	maxChunk = 512 << 10
	frames   = "application/x-frostline-frames"
)

// TokenName names a token in limits and audit lines. It is never the secret.
type TokenName string

// Scope names a class of verbs a token may call. The transport only carries scopes to the policy; serve's policy decides.
type Scope string

// Grant is what an authenticated token allows. Devices empty means every device the account itself may use. Scopes are
// read by the policy only.
type Grant struct {
	Name    TokenName
	Devices []wire.DeviceID
	Scopes  []Scope
	// Key identifies the credential this grant came from (a prefix of its digest, never the secret), so a Revalidator can
	// tell a token that was revoked and made again under the same name from the one a stream authenticated with.
	Key uint64
}

// BlobState is what the server holds of one blob.
type BlobState struct {
	Offset    int64
	Size      int64
	Committed bool
}

// Authenticator maps a bearer token to its grant. It returns ErrAuth for an unknown, expired or revoked token.
type Authenticator interface {
	Authenticate(ctx context.Context, token string) (Grant, error)
}

// Revalidator is implemented by an Authenticator whose grants can be withdrawn while a request runs (revoke, expiry). The
// server asks it about every live request at least every Limits.Revalidate and cuts the request when it answers false. An
// authenticator that does not implement it never withdraws a grant.
type Revalidator interface {
	Valid(ctx context.Context, grant Grant) bool
}

// Waker is implemented by a Revalidator that can say when its grants may have changed (a token file replaced by another
// process). Changed returns a channel that is closed when something changed since the call; the server asks again after each
// wake. Without it a revoke is seen at the next Limits.Revalidate; with it, at once, and Revalidate is only the net under it.
type Waker interface {
	Changed() <-chan struct{}
}

// Event is one finished request, as an Auditor records it. It carries names and numbers only: never arguments, typed
// text, file names or the token secret.
type Event struct {
	At      time.Time
	Token   TokenName
	Verb    wire.VerbName
	Device  wire.DeviceID
	Route   string
	Outcome string
	Sha     string
	Range   string
	Elapsed time.Duration
	Exit    int
	Bytes   int64
	// Repeats is, on a refusal's summary line, how many identical refusals followed the first line inside its window.
	Repeats int
}

// Auditor records finished requests. Record must not block for long: it runs on the request's goroutine.
type Auditor interface {
	Record(ev *Event)
}

// PendingUpload is one credential's upload that was in progress: its own bytes are in the core's partial of Sha.
type PendingUpload struct {
	At    time.Time
	Name  TokenName
	Sha   Digest
	Key   uint64
	Total int64
}

// UploadJournal remembers which credential owns each partial upload across a serve restart (REVIEW-1671 round 11b). The
// core's partial belongs to the member, not to a token, and serve's table of who holds what is memory only; without a
// journal a restarted serve sees every earlier partial as another credential's, and the owner is refused its own blob for
// the partial's hour. A journal is advisory: a lost line only brings back the old refusal. Methods must not block for long.
type UploadJournal interface {
	// Pending lists the uploads recorded and not cleared, oldest first. Serve reads it once, in NewServer.
	Pending() []PendingUpload
	// Begin records that grant started uploading d, of total bytes.
	Begin(grant Grant, d Digest, total int64)
	// End records that the upload of d ended: committed, or discarded.
	End(grant Grant, d Digest)
}

// Policy admits a call after the transport has forced its origin and device. It may narrow fields the transport does not
// check (environment, arguments). It gets its own copy of the grant. The transport re-checks origin, device and
// descriptors after Admit and refuses a call whose policy changed any of them.
type Policy interface {
	Admit(ctx context.Context, grant Grant, call *wire.Call) error
}

// BlobStore holds uploads. It is keyed by the serving account, so one member's blobs are never another's.
type BlobStore interface {
	// Stat reports a blob; an unknown blob is the zero state.
	Stat(ctx context.Context, d Digest) (BlobState, error)
	// Write appends body at offset of a blob of the given total size and returns the durable state. When the last byte
	// arrives the store verifies the digest, commits, and returns ErrDigestMismatch if it differs. An offset other than the
	// durable length, a different total, or a committed blob is ErrBlobRange. A store may keep a durable prefix of body
	// even when Write fails; clients always re-read the state after a failed or unacknowledged write. A mismatch discards
	// the partial at once, so one bad writer cannot block the digest until the partial is reaped.
	//
	// Stat never reports a whole blob that is not committed: a store that finds one (a crash between the last byte and the
	// commit) verifies and commits it, or truncates it, before answering.
	Write(ctx context.Context, d Digest, size, offset int64, body io.Reader) (BlobState, error)
	// Open returns a committed blob read-only.
	Open(ctx context.Context, d Digest) (*os.File, error)
}

// Dialer connects to the box service as the serving account.
type Dialer interface {
	Dial(ctx context.Context) (*wire.Conn, error)
}

// Pipe answers a verb inside serve, in place of the box service. A pipe lasts as long as its client wants it, so it holds
// its own limit: once opened, the request gives back its per-token and per-member slots.
type Pipe interface {
	// Open returns the transport's end of a session for one admitted call of grant. ErrPipeBusy refuses it before
	// anything ran.
	Open(ctx context.Context, grant Grant) (*wire.Conn, error)
}

// ErrPipeBusy is a pipe at its own limit.
var ErrPipeBusy = errors.New("https: too many open sessions")

// Kind classifies a refusal the server sends before any frame.
type Kind string

// Refusal kinds. Each maps to one HTTP status.
const (
	KindAuth         Kind = "auth"
	KindClientUpdate Kind = "client_update"
	KindScope        Kind = "scope"
	KindLimit        Kind = "limit"
	KindProtocol     Kind = "protocol"
	KindBlobMissing  Kind = "blob_missing"
	KindBlobMismatch Kind = "blob_mismatch"
	KindBlobRange    Kind = "blob_range"
	KindSpace        Kind = "space"
	KindUnavailable  Kind = "unavailable"
	KindNotFound     Kind = "not_found"
	// KindDuplicate refuses a call whose id this token already sent: the first one may have run, so its effect is
	// unknown and nothing is run twice.
	KindDuplicate Kind = "duplicate"
)

// Sentinel errors that stores, authenticators and policies return, and that the client's typed errors match.
var (
	ErrAuth           = errors.New("https: token refused")
	ErrScope          = errors.New("https: outside the token's scope")
	ErrDigestMismatch = errors.New("https: blob does not match its sha256")
	ErrBlobMissing    = errors.New("https: blob is not committed")
	ErrBlobRange      = errors.New("https: upload range does not continue the blob")
	ErrInterrupted    = errors.New("https: interrupted")
	ErrStream         = errors.New("https: the call stream ended without an exit")
	// ErrConfig reports invalid server configuration or a malformed pin.
	ErrConfig = errors.New("https: invalid configuration")
	// ErrEndpoint reports a serve address that is not https://HOST:PORT.
	ErrEndpoint = errors.New("https: invalid endpoint")
	// ErrArtifact reports an inline artifact larger than the client accepts.
	ErrArtifact = errors.New("https: artifact over the inline budget")
	// ErrOutMismatch reports a fetched parked output whose bytes do not hash to the digest the call announced.
	ErrOutMismatch = errors.New("https: the fetched output does not match its digest")
	// ErrDuplicate reports a call id the server already received from this token. The first call may have run.
	ErrDuplicate = errors.New("https: the call id was already used; the first call may have run")
)

// OutputError reports a call that ran to its exit frame but whose parked output could not be fetched afterwards. Exit is the
// call's own answer, so a caller can still show and return its code; Client.Call returns it beside the error.
type OutputError struct {
	Err  error
	Exit wire.Exit
}

func (e *OutputError) Error() string {
	return fmt.Sprintf("the call exited with code %d, but its output could not be fetched: %v", e.Exit.Code, e.Err)
}

func (e *OutputError) Unwrap() error { return e.Err }

// RemoteError is a refusal from serve, before the call reached the core.
type RemoteError struct {
	Kind    Kind
	Message string
	Status  int
}

func (e *RemoteError) Error() string {
	if e.Message == "" {
		return fmt.Sprintf("serve refused the request (%s)", e.Kind)
	}
	return fmt.Sprintf("serve refused the request (%s): %s", e.Kind, e.Message)
}

// known reports a kind this client understands.
func (k Kind) known() bool {
	switch k {
	case KindAuth, KindClientUpdate, KindScope, KindLimit, KindProtocol, KindBlobMissing, KindBlobMismatch, KindBlobRange,
		KindSpace, KindUnavailable, KindNotFound, KindDuplicate:
		return true
	}
	return false
}

// Is matches the sentinel for the kind.
func (e *RemoteError) Is(target error) bool {
	switch e.Kind {
	case KindAuth:
		return target == ErrAuth
	case KindScope:
		return target == ErrScope
	case KindBlobMissing:
		return target == ErrBlobMissing
	case KindBlobMismatch:
		return target == ErrDigestMismatch
	case KindBlobRange:
		return target == ErrBlobRange
	case KindDuplicate:
		return target == ErrDuplicate
	case KindClientUpdate, KindLimit, KindProtocol, KindSpace, KindUnavailable, KindNotFound:
		return false
	}
	return false
}

// UpdateRequired is a client build the box's kit does not pin. Nothing ran.
type UpdateRequired struct {
	Target Target
	Want   Digest
}

func (e *UpdateRequired) Error() string {
	return fmt.Sprintf("this client does not match the box's kit (%s wants %s)", e.Target, e.Want)
}

// Build identifies the running client binary.
type Build struct {
	Target Target
	Digest Digest
}

func (b Build) header() string { return string(b.Target) + " " + b.Digest.String() }

func parseBuild(v string) (Build, bool) {
	target, sum, ok := strings.Cut(v, " ")
	d, err := ParseDigest(sum)
	if !ok || err != nil || !validTarget(target) {
		return Build{}, false
	}
	return Build{Target: Target(target), Digest: d}, true
}

func validTarget(t string) bool {
	switch t {
	case "linux-amd64", "linux-arm64", "darwin-amd64", "darwin-arm64":
		return true
	default:
		return false
	}
}

// Slot binds one call descriptor to a committed blob.
type Slot struct {
	Name wire.SlotName
	Blob Digest
}

func formatSlots(slots []Slot) string {
	parts := make([]string, len(slots))
	for i, s := range slots {
		parts[i] = string(s.Name) + "=" + s.Blob.String()
	}
	return strings.Join(parts, ",")
}

func parseSlots(v string) ([]Slot, error) {
	if v == "" {
		return nil, nil
	}
	parts := strings.Split(v, ",")
	if len(parts) > 16 {
		return nil, errors.New("too many slots")
	}
	slots := make([]Slot, len(parts))
	for i, p := range parts {
		name, sum, ok := strings.Cut(p, "=")
		d, err := ParseDigest(sum)
		if !ok || err != nil || name == "" {
			return nil, fmt.Errorf("malformed slot %q", p)
		}
		slots[i] = Slot{Name: wire.SlotName(name), Blob: d}
	}
	return slots, nil
}

// contentRange reads "bytes START-END/TOTAL".
func contentRange(v string) (start, end, total int64, err error) {
	spec, ok := strings.CutPrefix(v, "bytes ")
	span, size, ok2 := strings.Cut(spec, "/")
	first, last, ok3 := strings.Cut(span, "-")
	if !ok || !ok2 || !ok3 {
		return 0, 0, 0, fmt.Errorf("malformed Content-Range %q", v)
	}
	start, err1 := strconv.ParseInt(first, 10, 64)
	end, err2 := strconv.ParseInt(last, 10, 64)
	total, err3 := strconv.ParseInt(size, 10, 64)
	if err1 != nil || err2 != nil || err3 != nil || start < 0 || end < start || end >= total || total > MaxBlob {
		return 0, 0, 0, fmt.Errorf("malformed Content-Range %q", v)
	}
	return start, end, total, nil
}
