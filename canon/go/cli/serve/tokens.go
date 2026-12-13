package serve

import (
	"context"
	"crypto/rand"
	"crypto/sha256"
	"crypto/subtle"
	"encoding/base64"
	"encoding/binary"
	"encoding/hex"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"sync"
	"syscall"
	"time"

	"frostline/api/https"
	"frostline/api/wire"
	"frostline/ports"
)

// Token scopes (design §6). Admin is everything the member may do.
const (
	ScopeDrive   https.Scope = "drive"
	ScopeInstall https.Scope = "install"
	ScopeForward https.Scope = "forward"
	ScopeAdmin   https.Scope = "admin"
)

const (
	tokensStore = "serve.sqlite" // #nosec G101 -- a file name, not a credential
	tokenPrefix = "flt_"
	maxTokens   = ports.MaxServeTokens
	// DefaultTokenTTL is a token's lifetime when its creator names none.
	DefaultTokenTTL = 30 * 24 * time.Hour
	// MaxTokenTTL bounds every token's lifetime.
	MaxTokenTTL = 365 * 24 * time.Hour
)

var (
	// ErrTokenFile reports a token store that is not private to this account or not well formed. Serve refuses every token
	// until it is fixed; it never repairs one.
	ErrTokenFile = errors.New("serve: the token store is not private or not valid")
	// ErrTokenRequest reports an invalid token name, scope, device list or lifetime, or a name already in use.
	ErrTokenRequest = errors.New("serve: invalid token request")
	// ErrNoToken reports a revoke of a name the store does not hold.
	ErrNoToken = errors.New("serve: no such token")

	tokenName = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$`)
	tokenText = regexp.MustCompile(`^flt_[A-Za-z0-9_-]{43}$`)
	deviceRe  = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$`)
)

// TokenInfo is a token without its secret: what the member sees in token ls and what a grant is built from.
type TokenInfo struct {
	Name    https.TokenName `json:"name"`
	Scopes  []https.Scope   `json:"scopes"`
	Devices []wire.DeviceID `json:"devices,omitempty"`
	Created int64           `json:"created"`
	Expires int64           `json:"expires"`
}

// Tokens is the member's token store: dir/serve.sqlite (adapters/sqlite, table serve_tokens), mode 0600 in a 0700 directory,
// both owned by this account. It holds sha256 digests of the secrets, never the secrets. Every call reads the database, so a
// revoke from another process applies to the next request; the store is opened on first use and checked again on every call.
type Tokens struct {
	now     func() time.Time
	backend TokenBackend
	store   ports.ServeTokenBook
	// fileInfo is the database file as it was opened.
	fileInfo fs.FileInfo
	dir      string
	mu       sync.Mutex
}

// TokenBackend opens the token table of the database file at path (adapters/sqlite: only cmd wires an adapter in).
type TokenBackend func(ctx context.Context, path string) (ports.ServeTokenBook, error)

// NewTokens returns the store in dir. now is the clock for expiry; backend opens the database.
func NewTokens(dir string, now func() time.Time, backend TokenBackend) *Tokens {
	return &Tokens{dir: dir, now: now, backend: backend}
}

// Close closes the database if it was opened.
func (t *Tokens) Close() error {
	t.mu.Lock()
	defer t.mu.Unlock()
	if t.store == nil {
		return nil
	}
	store := t.store
	t.store = nil
	if err := store.Close(); err != nil {
		return fmt.Errorf("serve: %w", err)
	}
	return nil
}

// open returns the database after the checks every call makes: the directory and the file are this account's and private,
// and the file is the regular file that was opened (a replaced one is refused, never followed).
func (t *Tokens) open(ctx context.Context) (ports.ServeTokenBook, error) {
	t.mu.Lock()
	defer t.mu.Unlock()
	if err := ctx.Err(); err != nil {
		return nil, fmt.Errorf("serve: %w", err)
	}
	if err := privateDir(t.dir); err != nil {
		return nil, err
	}
	path := filepath.Join(t.dir, tokensStore)
	info, err := os.Lstat(path)
	switch {
	case errors.Is(err, fs.ErrNotExist):
		if t.store != nil { // deleted under a running serve: the store it holds is not the one on disk
			return nil, fmt.Errorf("%w: %s is gone", ErrTokenFile, tokensStore)
		}
		if err = createPrivate(path); err != nil && !errors.Is(err, fs.ErrExist) { // another process made it first
			return nil, err
		}
		if info, err = os.Lstat(path); err != nil {
			return nil, fmt.Errorf("serve: %w", err)
		}
		if perr := privateInfo(path, info, false); perr != nil {
			return nil, perr
		}
	case err != nil:
		return nil, fmt.Errorf("serve: %w", err)
	default:
		if perr := privateInfo(path, info, false); perr != nil {
			return nil, perr
		}
		if perr := privateSidecars(path); perr != nil {
			return nil, perr
		}
		if !info.Mode().IsRegular() {
			return nil, fmt.Errorf("%w: %s is not a regular file", ErrTokenFile, tokensStore)
		}
		if t.store != nil && !sameFile(t.fileInfo, info) {
			return nil, fmt.Errorf("%w: %s was replaced", ErrTokenFile, tokensStore)
		}
	}
	if t.store != nil {
		return t.store, nil
	}
	store, err := t.backend(ctx, path)
	if err != nil {
		return nil, fmt.Errorf("%w: %w", ErrTokenFile, err)
	}
	if err = privateSidecars(path); err != nil { // before anything is imported: a store that is not private takes nothing in
		return nil, errors.Join(err, store.Close())
	}
	if err = importLegacyTokens(ctx, t.dir, store); err != nil {
		return nil, errors.Join(err, store.Close())
	}
	if after, serr := os.Lstat(path); serr == nil {
		t.fileInfo = after
	}
	t.store = store
	return store, nil
}

// createPrivate makes the database file mode 0600 before SQLite sees it: SQLite gives its -wal and -shm files the mode of
// the main file, and a narrower umask than the default must not matter.
func createPrivate(path string) error {
	f, err := os.OpenFile(path, os.O_RDWR|os.O_CREATE|os.O_EXCL|syscall.O_NOFOLLOW, 0o600) //nolint:gosec // the member's own private directory, checked by the caller
	if err != nil {
		return fmt.Errorf("serve: create %s: %w", tokensStore, err)
	}
	cerr := f.Chmod(0o600)
	if err = errors.Join(cerr, f.Close()); err != nil {
		_ = os.Remove(path)
		return fmt.Errorf("serve: create %s: %w", tokensStore, err)
	}
	return nil
}

// privateSidecars checks the write-ahead files SQLite keeps beside the database: private and owned by this account.
func privateSidecars(path string) error {
	for _, suffix := range []string{"-wal", "-shm"} {
		info, err := os.Lstat(path + suffix)
		if errors.Is(err, fs.ErrNotExist) {
			continue
		}
		if err != nil {
			return fmt.Errorf("serve: %w", err)
		}
		if perr := privateInfo(path+suffix, info, false); perr != nil {
			return perr
		}
	}
	return nil
}

func sameFile(a, b fs.FileInfo) bool { return a != nil && os.SameFile(a, b) }

// Authenticate maps a secret to its grant. An unknown, malformed or expired secret is https.ErrAuth. Every stored digest
// is compared in constant time.
func (t *Tokens) Authenticate(ctx context.Context, secret string) (https.Grant, error) {
	if !tokenText.MatchString(secret) {
		return https.Grant{}, https.ErrAuth
	}
	rows, err := t.rows(ctx)
	if err != nil {
		return https.Grant{}, err
	}
	sum := sha256.Sum256([]byte(secret))
	want := hex.EncodeToString(sum[:])
	var found *ports.ServeToken
	for i := range rows {
		if subtle.ConstantTimeCompare([]byte(rows[i].Digest), []byte(want)) == 1 {
			found = &rows[i]
		}
	}
	if found == nil || t.now().Unix() >= found.Expires {
		return https.Grant{}, https.ErrAuth
	}
	info := tokenInfo(found)
	return https.Grant{Name: info.Name, Key: grantKey(sum[:]), Devices: info.Devices, Scopes: info.Scopes}, nil
}

// Valid reports whether grant still stands: the token it came from is in the store, under the same name, and has not
// expired. A revoke applies on the next call, since every call reads the database; a token revoked and made again under
// the same name has a new digest, so the old grant is withdrawn. An unreadable store withdraws every grant: serve refuses
// every token in that state too.
func (t *Tokens) Valid(ctx context.Context, grant https.Grant) bool {
	rows, err := t.rows(ctx)
	if err != nil {
		return false
	}
	for i := range rows {
		raw, err := hex.DecodeString(rows[i].Digest)
		if err == nil && grantKey(raw) == grant.Key && https.TokenName(rows[i].Name) == grant.Name {
			return t.now().Unix() < rows[i].Expires
		}
	}
	return false
}

// grantKey is the first eight bytes of a token digest: enough to tell tokens apart under one name, small enough that a
// Grant stays a small value.
func grantKey(digest []byte) uint64 {
	if len(digest) < 8 {
		return 0
	}
	return binary.BigEndian.Uint64(digest[:8])
}

func (t *Tokens) rows(ctx context.Context) ([]ports.ServeToken, error) {
	store, err := t.open(ctx)
	if err != nil {
		return nil, err
	}
	rows, err := store.ServeTokens(ctx)
	if err != nil {
		return nil, fmt.Errorf("%w: %w", ErrTokenFile, err)
	}
	for i := range rows {
		if cerr := checkRow(&rows[i]); cerr != nil {
			return nil, cerr
		}
	}
	return rows, nil
}

// checkRow holds a stored token to the rules Create holds a new one to (a hand-edited or damaged row never becomes a grant):
// known scopes, devices of the right shape, and no admin token pinned to devices.
func checkRow(row *ports.ServeToken) error {
	bad := func(what string) error { return fmt.Errorf("%w: token %s: %s", ErrTokenFile, row.Name, what) }
	if !tokenName.MatchString(row.Name) || len(row.Scopes) == 0 {
		return bad("name or scopes")
	}
	admin := false
	for _, s := range row.Scopes {
		if !validScope(https.Scope(s)) {
			return bad("unknown scope " + s)
		}
		admin = admin || https.Scope(s) == ScopeAdmin
	}
	for _, d := range row.Devices {
		if !deviceRe.MatchString(d) {
			return bad("device " + d)
		}
	}
	if admin && len(row.Devices) > 0 {
		return bad("an admin token is pinned to devices")
	}
	return nil
}

func tokenInfo(row *ports.ServeToken) TokenInfo {
	info := TokenInfo{Name: https.TokenName(row.Name), Created: row.Created, Expires: row.Expires}
	for _, s := range row.Scopes {
		info.Scopes = append(info.Scopes, https.Scope(s))
	}
	for _, d := range row.Devices {
		info.Devices = append(info.Devices, wire.DeviceID(d))
	}
	return info
}

// CreateRequest names a new token. TTL zero is DefaultTokenTTL.
type CreateRequest struct {
	Name    https.TokenName
	Scopes  []https.Scope
	Devices []wire.DeviceID
	TTL     time.Duration
}

// Create adds a token and returns its secret, which is shown once and never stored.
func (t *Tokens) Create(ctx context.Context, req CreateRequest) (string, TokenInfo, error) {
	info, err := t.validate(req)
	if err != nil {
		return "", TokenInfo{}, err
	}
	var raw [32]byte
	if _, err = rand.Read(raw[:]); err != nil {
		return "", TokenInfo{}, fmt.Errorf("serve: %w", err)
	}
	secret := tokenPrefix + base64.RawURLEncoding.EncodeToString(raw[:])
	sum := sha256.Sum256([]byte(secret))
	store, err := t.open(ctx)
	if err != nil {
		return "", TokenInfo{}, err
	}
	row := ports.ServeToken{Digest: hex.EncodeToString(sum[:]), Name: string(info.Name), Created: info.Created, Expires: info.Expires}
	for _, s := range info.Scopes {
		row.Scopes = append(row.Scopes, string(s))
	}
	for _, d := range info.Devices {
		row.Devices = append(row.Devices, string(d))
	}
	switch err = store.AddServeToken(ctx, &row); {
	case errors.Is(err, ports.ErrServeTokenLimit):
		return "", TokenInfo{}, fmt.Errorf("%w: the store holds %d tokens; revoke one first", ErrTokenRequest, maxTokens)
	case errors.Is(err, ports.ErrServeTokenName):
		return "", TokenInfo{}, fmt.Errorf("%w: a token named %s exists", ErrTokenRequest, info.Name)
	case err != nil:
		return "", TokenInfo{}, fmt.Errorf("serve: %w", err)
	}
	return secret, info, nil
}

func (t *Tokens) validate(req CreateRequest) (TokenInfo, error) {
	if !tokenName.MatchString(string(req.Name)) {
		return TokenInfo{}, fmt.Errorf("%w: name %q", ErrTokenRequest, req.Name)
	}
	if len(req.Scopes) == 0 {
		return TokenInfo{}, fmt.Errorf("%w: a token needs at least one scope", ErrTokenRequest)
	}
	scopes := slices.Clone(req.Scopes)
	slices.Sort(scopes)
	scopes = slices.Compact(scopes)
	for _, s := range scopes {
		if !validScope(s) {
			return TokenInfo{}, fmt.Errorf("%w: scope %q", ErrTokenRequest, s)
		}
	}
	devices := slices.Clone(req.Devices)
	slices.Sort(devices)
	devices = slices.Compact(devices)
	if len(devices) > 32 {
		return TokenInfo{}, fmt.Errorf("%w: at most 32 devices", ErrTokenRequest)
	}
	for _, d := range devices {
		if !deviceRe.MatchString(string(d)) {
			return TokenInfo{}, fmt.Errorf("%w: device %q", ErrTokenRequest, d)
		}
		if unnamedDevice(d) {
			return TokenInfo{}, fmt.Errorf("%w: a token is pinned to a named device, not %q (it names the device started without --device): pass --device NAME", ErrTokenRequest, d)
		}
	}
	if len(devices) > 0 && slices.Contains(scopes, ScopeAdmin) {
		return TokenInfo{}, fmt.Errorf("%w: an admin token is not pinned to devices: drop the --device you gave, or the admin scope", ErrTokenRequest)
	}
	ttl := req.TTL
	if ttl == 0 {
		ttl = DefaultTokenTTL
	}
	if ttl < time.Minute || ttl > MaxTokenTTL {
		return TokenInfo{}, fmt.Errorf("%w: lifetime %v (1 minute to 365 days)", ErrTokenRequest, ttl)
	}
	now := t.now()
	return TokenInfo{Name: req.Name, Scopes: scopes, Devices: devices, Created: now.Unix(), Expires: now.Add(ttl).Unix()}, nil
}

func validScope(s https.Scope) bool {
	switch s {
	case ScopeDrive, ScopeInstall, ScopeForward, ScopeAdmin:
		return true
	default:
		return false
	}
}

// Revoke removes the named token. The next request that presents it is refused.
func (t *Tokens) Revoke(ctx context.Context, name https.TokenName) error {
	store, err := t.open(ctx)
	if err != nil {
		return err
	}
	found, err := store.RevokeServeToken(ctx, string(name))
	if err != nil {
		return fmt.Errorf("serve: %w", err)
	}
	if !found {
		return fmt.Errorf("%w: %s", ErrNoToken, name)
	}
	return nil
}

// List returns the tokens by name, without secrets or digests.
func (t *Tokens) List(ctx context.Context) ([]TokenInfo, error) {
	rows, err := t.rows(ctx)
	if err != nil {
		return nil, err
	}
	out := make([]TokenInfo, 0, len(rows))
	for i := range rows {
		out = append(out, tokenInfo(&rows[i]))
	}
	return out, nil
}

// privateDir checks owner and mode without following a final symlink.
func privateDir(path string) error {
	info, err := os.Lstat(path)
	if err != nil {
		return fmt.Errorf("%w: %w", ErrTokenFile, err)
	}
	return privateInfo(path, info, true)
}

func privateInfo(path string, info fs.FileInfo, dir bool) error {
	st, ok := info.Sys().(*syscall.Stat_t)
	want := fs.FileMode(0o600)
	if dir {
		want = fs.ModeDir | 0o700
	}
	if !ok || int(st.Uid) != os.Geteuid() || info.Mode() != want {
		return fmt.Errorf("%w: %s is %v", ErrTokenFile, path, info.Mode())
	}
	return nil
}

// unnamedDevice reports a device word that names no device of its own, which a token is never pinned to: auto (up --device
// auto makes a new device) and default keep the saved data of the device started without --device (the core's data key
// `default`), and solo is that device itself (ports.SoloDevice: the session the core reads for "solo"), so a pin to any of
// them would reach the person's own device and its snapshots.
func unnamedDevice(d wire.DeviceID) bool {
	return d == "auto" || d == "default" || d == ports.SoloDevice
}
