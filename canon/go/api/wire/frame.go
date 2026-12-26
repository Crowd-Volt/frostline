package wire

import (
	"bytes"
	"encoding/json"
	"fmt"
	"regexp"
	"strings"

	"frostline/private"
)

// Version is the wire version this build speaks. A server accepts Version and Version-1 for one release (design §9).
const (
	Version    = 1
	MinVersion = 1
)

// Caps (design §3, §4). Sizes are payload bytes, excluding the 4-byte length prefix.
const (
	MaxRequest = 64 << 10 // the call frame
	MaxFrame   = 1 << 20  // every other frame, both directions
	MaxChunk   = 512 << 10
	// MaxInlineArtifact is the largest artifact a remote call streams as chunk frames; a larger one is parked (Artifact.Out).
	MaxInlineArtifact = 4 << 20
	MaxFDs            = 16
	MaxEnv            = 64
	MaxEnvValue       = 4096
	MaxFlowEnvJSON    = 32 << 10 // encoded value of either typed secret map
	MaxPath           = 4096
	MaxDeadline       = 24 * 60 * 60 * 1000 // ms
	MaxMessage        = 64 << 10
)

// Type names a frame. Every frame is a JSON object whose "t" member is its type.
type Type string

// The frame types.
const (
	TCall     Type = "call"      // client → server, first frame, fds attached
	TStdin    Type = "stdin"     // client → server
	TStdinEOF Type = "stdin_eof" // client → server
	TCancel   Type = "cancel"    // client → server
	TAccepted Type = "accepted"  // server → client
	TOut      Type = "out"       // server → client, stdout bytes
	TErr      Type = "err"       // server → client, stderr bytes
	TEvent    Type = "event"     // server → client
	TArtifact Type = "artifact"  // server → client, one fd attached (local) or followed by chunk frames (HTTPS)
	TChunk    Type = "chunk"     // server → client, HTTPS artifact body
	TExit     Type = "exit"      // server → client, last frame
)

// Frame is the closed union of wire frames. Only this package implements it.
//
//sumtype:decl
type Frame interface {
	Type() Type
	check() error
	sealed()
}

// ReplyMode selects rendered bytes (CLI) or a typed result (MCP, Code Mode).
type ReplyMode string

// The reply modes.
const (
	ReplyText  ReplyMode = "text"
	ReplyTyped ReplyMode = "typed"
)

// OutputMode is the requested rendering of a text reply.
type OutputMode string

// The output modes.
const (
	OutputJSON  OutputMode = "json"
	OutputHuman OutputMode = "human"
)

// FDKind is the declared kind of an input descriptor. The core never receives a descriptor it could write through.
type FDKind string

// The input descriptor kinds.
const (
	FDInFile  FDKind = "in-file"  // a regular file opened for reading
	FDInDir   FDKind = "in-dir"   // a tar stream (pipe, socket or regular file) of a directory the caller can read
	FDEnvFile FDKind = "env-file" // a regular file opened for reading, parsed as KEY=VALUE lines
)

// ArtifactKind is what an artifact frame carries back for the front to write as the caller.
type ArtifactKind string

// The artifact kinds.
const (
	ArtifactFile ArtifactKind = "out-file"
	ArtifactDir  ArtifactKind = "out-dir" // tar stream
)

// TTY says which of the caller's streams are terminals and how wide stdout is.
type TTY struct {
	Stdout bool `json:"stdout"`
	Stderr bool `json:"stderr"`
	Cols   int  `json:"cols"`
}

// FDSpec declares one descriptor attached to a call, in attachment order.
type FDSpec struct {
	Name SlotName `json:"name"`
	Kind FDKind   `json:"kind"`
}

// CallID names a call: chosen by the client in a call frame, by the service in accepted.
type CallID string

// DeviceID names a device.
type DeviceID string

// VerbName names a top-level verb of the public schema.
type VerbName string

// SlotName identifies a schema argument's transfer slot.
type SlotName string

// Origin describes restrictions supplied by the front. It never grants authority.
type Origin string

// Call origins supported by this version of the protocol.
const (
	OriginCLI       Origin = "cli"
	OriginServe     Origin = "serve"
	OriginCodeMode  Origin = "code_mode"
	OriginMCP       Origin = "mcp"
	OriginSSHForced Origin = "ssh_forced"
	OriginJournal   Origin = "journal"
	OriginGated     Origin = "gated"
	OriginExtension Origin = "extension"
)

func (o Origin) valid() bool {
	switch o {
	case "", OriginCLI, OriginServe, OriginCodeMode, OriginMCP, OriginSSHForced, OriginJournal, OriginGated, OriginExtension:
		return true
	default:
		return false
	}
}

// Restricted reports whether direct-shell-only operations must be refused.
func (o Origin) Restricted() bool { return o != "" && o != OriginCLI }

// Call is the request. It carries no identity: the server takes identity from the kernel (design §3).
type Call struct {
	Env           map[string]string `json:"env"`
	FlowEnv       map[string]string `json:"flow_env,omitempty"`
	LaunchSecrets map[string]string `json:"launch_secrets,omitempty"`
	ID            CallID            `json:"id"`
	Verb          VerbName          `json:"verb"`
	Origin        Origin            `json:"origin,omitempty"`
	Device        DeviceID          `json:"device,omitempty"`
	Reply         ReplyMode         `json:"reply"`
	Output        OutputMode        `json:"output"`
	Cwd           string            `json:"cwd"`
	// Session is the agent session the call comes from (FROSTLINE_SESSION, set by the front). The service refuses a Code Mode
	// call that reaches a device another agent session owns (service/custody.go); absent is a call of no agent session.
	Session string `json:"session,omitempty"`
	// DeviceKey is the key of the private devices the caller may reach (frostline up --private; the file FROSTLINE_DEVICE_KEY names,
	// which the front reads). The service refuses a call on a private device without its key (service/custody.go), and puts it in no
	// reply, log or record.
	DeviceKey  string          `json:"device_key,omitempty"`
	Args       json.RawMessage `json:"args"`
	FDs        []FDSpec        `json:"fds"`
	TTY        TTY             `json:"tty"`
	V          int             `json:"v"`
	DeadlineMS int64           `json:"deadline_ms,omitempty"`
	// RunOwnerOnly marks a call a script or an agent makes: the service hides what has no owner (ps leftovers) and the Python
	// steps answer as a run's. Which devices a Code Mode call reaches is decided by Origin and Session (service/custody.go).
	// It can only take authority away, so the service honours it from any caller; absent means false.
	RunOwnerOnly bool `json:"run_owner_only,omitempty"`
	// Pinned marks a call made through a token pinned to a device: Device is then that device, and the call reaches only the
	// saved data recorded as that device's. api/https sets it from the token on every call it relays, whatever the client sent;
	// it can only take authority away, so the service honours it from any caller; absent means false.
	Pinned bool `json:"pinned,omitempty"`
	// Solo names the box's single session (the global --solo) instead of a device. It excludes Device; the service
	// decides which verbs accept it.
	Solo bool `json:"solo,omitempty"`
}

// Stdin carries bytes of the caller's standard input.
type Stdin struct {
	B64 []byte `json:"b64"`
}

// StdinEOF closes the call's standard input.
type StdinEOF struct{}

// Cancel asks the service to cancel the call (closing the connection does the same).
type Cancel struct {
	Reason string `json:"reason"`
}

// Accepted names the service's id for an admitted call.
type Accepted struct {
	Call CallID `json:"call"`
}

// Out carries standard output bytes, copied verbatim by the front.
type Out struct {
	B64 []byte `json:"b64"`
}

// Err carries standard error bytes, copied verbatim by the front.
type Err struct {
	B64 []byte `json:"b64"`
}

// EventKind identifies an event payload.
type EventKind string

// EventTake names the recording the box keeps for a call that waits for it: {"instance": ...}. The front says it back once the files are
// written (`record DIR --received INSTANCE`), and only then does the box let go of the recording.
const EventTake EventKind = "record.take"

// Event is a progress or stream event (up, record, wait, MCP and Code Mode).
type Event struct {
	Kind EventKind       `json:"kind"`
	Data json.RawMessage `json:"data,omitempty"`
}

// Artifact announces an output the front writes as the caller; locally its descriptor is attached. A remote call's output
// over MaxInlineArtifact is parked in the caller's blob store instead: the frame then names its sha256 in Out and attaches
// no descriptor, and the front fetches the blob after the call.
type Artifact struct {
	Name SlotName     `json:"name"`
	Kind ArtifactKind `json:"kind"`
	Out  string       `json:"out,omitempty"`
	Size int64        `json:"size"`
	Mode uint32       `json:"mode"`
}

// Chunk carries an artifact body over HTTPS, where no descriptor can be attached.
type Chunk struct {
	B64 []byte `json:"b64"`
}

// Timing splits the call's service time: dispatch overhead and time inside device ports.
type Timing struct {
	// StagesNS names the stages of a call that reports them, in host monotonic nanoseconds. Absent for the rest.
	StagesNS   map[string]int64 `json:"stages_ns,omitempty"`
	DispatchNS int64            `json:"dispatch_ns"`
	DeviceNS   int64            `json:"device_ns"`
}

// Exit is the last frame of every call. Code is the process exit status the front exits with.
type Exit struct {
	Error  *Error          `json:"error,omitempty"`
	Result json.RawMessage `json:"result,omitempty"`
	Timing Timing          `json:"timing"`
	Code   int             `json:"code"`
}

// Type returns the frame's "t" value.
func (Call) Type() Type { return TCall }

// Type returns the frame's "t" value.
func (Stdin) Type() Type { return TStdin }

// Type returns the frame's "t" value.
func (StdinEOF) Type() Type { return TStdinEOF }

// Type returns the frame's "t" value.
func (Cancel) Type() Type { return TCancel }

// Type returns the frame's "t" value.
func (Accepted) Type() Type { return TAccepted }

// Type returns the frame's "t" value.
func (Out) Type() Type { return TOut }

// Type returns the frame's "t" value.
func (Err) Type() Type { return TErr }

// Type returns the frame's "t" value.
func (Event) Type() Type { return TEvent }

// Type returns the frame's "t" value.
func (Artifact) Type() Type { return TArtifact }

// Type returns the frame's "t" value.
func (Chunk) Type() Type { return TChunk }

// Type returns the frame's "t" value.
func (Exit) Type() Type { return TExit }

func (Call) sealed()     {}
func (Stdin) sealed()    {}
func (StdinEOF) sealed() {}
func (Cancel) sealed()   {}
func (Accepted) sealed() {}
func (Out) sealed()      {}
func (Err) sealed()      {}
func (Event) sealed()    {}
func (Artifact) sealed() {}
func (Chunk) sealed()    {}
func (Exit) sealed()     {}

var (
	reID        = regexp.MustCompile(`^[A-Za-z0-9_-]{1,64}$`)
	reDevice    = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$`)
	reSession   = regexp.MustCompile(`^[0-9A-Za-z][0-9A-Za-z-]{0,13}$`) // session.Valid: a-ID is a device name
	reEnv       = regexp.MustCompile(`^[A-Z_][A-Z0-9_]{0,63}$`)
	reFlowEnv   = regexp.MustCompile(`^[A-Za-z_][A-Za-z0-9_]*$`)
	reName      = regexp.MustCompile(`^[a-z][a-z0-9_-]{0,31}$`)
	reKind      = regexp.MustCompile(`^[a-z][a-z0-9_.-]{0,31}$`)
	reOutDigest = regexp.MustCompile(`^[0-9a-f]{64}$`)
	rePhase     = regexp.MustCompile(`^[a-z][a-z0-9_]{0,31}$`)
)

func isObject(raw json.RawMessage) bool {
	t := bytes.TrimLeft(raw, " \t\r\n")
	return len(t) > 0 && t[0] == '{'
}

func (c Call) check() error { //nolint:gocritic // a value receiver keeps Call a value member of the sealed union
	switch {
	case c.V < MinVersion || c.V > Version:
		return refuse(fmt.Sprintf("unsupported wire version %d", c.V))
	case !reID.MatchString(string(c.ID)):
		return refuse("invalid call id")
	case !validVerb(string(c.Verb)):
		return refuse("invalid verb name")
	case !c.Origin.valid():
		return refuse("invalid call origin")
	case !isObject(c.Args):
		return refuse("args must be an object")
	case c.Device != "" && !reDevice.MatchString(string(c.Device)):
		return refuse("invalid device name")
	case c.Solo && c.Device != "":
		return refuse("solo excludes a device")
	case c.Session != "" && !reSession.MatchString(c.Session):
		return refuse("invalid session id")
	case c.DeviceKey != "" && private.KeyProblem(c.DeviceKey) != "":
		return refuse("invalid device key")
	case c.DeadlineMS < 0 || c.DeadlineMS > MaxDeadline:
		return refuse("deadline_ms out of range")
	case c.Reply != ReplyText && c.Reply != ReplyTyped:
		return refuse("invalid reply mode")
	case c.Output != OutputJSON && c.Output != OutputHuman:
		return refuse("invalid output mode")
	case c.TTY.Cols < 0 || c.TTY.Cols > 1000:
		return refuse("tty cols out of range")
	case len(c.Env) > MaxEnv:
		return refuse("too many env entries")
	case !strings.HasPrefix(c.Cwd, "/") || len(c.Cwd) > MaxPath || strings.ContainsRune(c.Cwd, 0):
		return refuse("cwd must be an absolute path")
	case len(c.FDs) > MaxFDs:
		return refuse("too many descriptors")
	}
	for k, v := range c.Env {
		if !reEnv.MatchString(k) || len(v) > MaxEnvValue || strings.ContainsRune(v, 0) {
			return refuse("invalid env entry")
		}
	}
	if len(c.FlowEnv) > 0 {
		if c.Verb != "test" {
			return refuse("flow_env is only valid for test flow")
		}
		if err := ValidateFlowEnv(c.FlowEnv); err != nil {
			return err
		}
	}
	if len(c.LaunchSecrets) > 0 {
		if c.Verb != "up" {
			return refuse("launch_secrets is only valid for up")
		}
		if err := ValidateLaunchSecrets(c.LaunchSecrets); err != nil {
			return err
		}
	}
	names := map[SlotName]bool{}
	for _, f := range c.FDs {
		if !reName.MatchString(string(f.Name)) || names[f.Name] {
			return refuse("invalid or duplicate descriptor name")
		}
		names[f.Name] = true
		switch f.Kind {
		case FDInFile, FDInDir, FDEnvFile:
		default:
			return refuse("invalid descriptor kind")
		}
	}
	return nil
}

// ValidateFlowEnv checks the legacy stdin grammar and per-call secret work budget.
func ValidateFlowEnv(values map[string]string) error {
	return validateSecretMap("flow_env", values, func(key, value string) bool {
		// The legacy env-file reader uses Python str.splitlines.
		return reFlowEnv.MatchString(key) && !strings.ContainsAny(value, "\x00\n\r\v\f\x1c\x1d\x1e\u0085\u2028\u2029")
	})
}

// ValidateLaunchSecrets checks resolved launch values at both sides of the
// wire. Launch references may contain dots and are not shell variable names.
func ValidateLaunchSecrets(values map[string]string) error {
	if len(values) == 0 {
		return refuse("launch_secrets must not be empty")
	}
	return validateSecretMap("launch_secrets", values, func(key, value string) bool {
		return len(value) <= MaxEnvValue && !strings.ContainsRune(key, 0) && !strings.ContainsRune(value, 0)
	})
}

func validateSecretMap(field string, values map[string]string, validEntry func(string, string) bool) error {
	if len(values) > 128 {
		return refuse(field + " has too many entries")
	}
	for key, value := range values {
		if len(key) < 1 || len(key) > 128 || !validEntry(key, value) {
			return refuse("invalid " + field + " entry")
		}
	}
	var raw bytes.Buffer
	encoder := json.NewEncoder(&raw)
	encoder.SetEscapeHTML(false)
	err := encoder.Encode(values)
	if err != nil || len(asciiEscape(make([]byte, 0, raw.Len()), bytes.TrimSuffix(raw.Bytes(), []byte("\n")))) > MaxFlowEnvJSON {
		return refuse(field + " exceeds size limit")
	}
	return nil
}

func chunk(b []byte) error {
	if len(b) > MaxChunk {
		return refuse("chunk exceeds size limit")
	}
	return nil
}

func (s Stdin) check() error  { return chunk(s.B64) }
func (StdinEOF) check() error { return nil }
func (c Cancel) check() error {
	if len(c.Reason) > 256 {
		return refuse("cancel reason too long")
	}
	return nil
}
func (a Accepted) check() error {
	if !reID.MatchString(string(a.Call)) {
		return refuse("invalid call id")
	}
	return nil
}
func (o Out) check() error   { return chunk(o.B64) }
func (e Err) check() error   { return chunk(e.B64) }
func (c Chunk) check() error { return chunk(c.B64) }
func (e Event) check() error {
	if !reKind.MatchString(string(e.Kind)) || (e.Data != nil && !isObject(e.Data)) {
		return refuse("invalid event")
	}
	return nil
}
func (a Artifact) check() error {
	switch {
	case a.Name == "" || a.Name == "." || a.Name == ".." || len(a.Name) > 255 || strings.ContainsAny(string(a.Name), "/\x00"):
		return refuse("invalid artifact name")
	case a.Kind != ArtifactFile && a.Kind != ArtifactDir:
		return refuse("invalid artifact kind")
	case a.Size < 0:
		return refuse("invalid artifact size")
	case a.Mode > 0o777:
		return refuse("artifact mode carries more than permission bits")
	case a.Out != "" && !reOutDigest.MatchString(a.Out):
		return refuse("invalid parked artifact digest")
	case a.Out != "" && a.Size <= MaxInlineArtifact:
		return refuse("only an artifact over the inline limit is parked")
	}
	return nil
}
func (e Exit) check() error {
	if e.Code < 0 || e.Code > 255 || e.Timing.DispatchNS < 0 || e.Timing.DeviceNS < 0 {
		return refuse("invalid exit")
	}
	if e.Error != nil {
		return e.Error.check()
	}
	return nil
}

// validVerb is `[a-z_][a-z0-9_-]{0,39}`, or two such words joined by one space for a path verb (`state clear`), the second
// without `_`. Checked by hand: a counted regexp of two words compiles to a program large enough to show in every client's
// start-up allocations (test/budget).
func validVerb(verb string) bool {
	first, second, path := strings.Cut(verb, " ")
	if !verbWord(first, true) {
		return false
	}
	return !path || verbWord(second, false)
}

func verbWord(word string, underscore bool) bool {
	if word == "" || len(word) > 40 {
		return false
	}
	for i := range len(word) {
		c := word[i]
		switch {
		case c >= 'a' && c <= 'z', c == '_' && underscore:
		case i > 0 && (c >= '0' && c <= '9' || c == '-' || c == '_' && underscore):
		default:
			return false
		}
	}
	return true
}
