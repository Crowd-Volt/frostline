package serve

import (
	"bytes"
	"context"
	"crypto/rand"
	"crypto/sha256"
	"crypto/subtle"
	"encoding/base64"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"regexp"
	"slices"
	"sort"
	"sync"
	"syscall"
	"time"

	"frostline/api/https"
	"frostline/api/wire"
	"frostline/internal/strictjson"
)

// Token scopes (design §6). Admin is everything the member may do.
const (
	ScopeDrive   https.Scope = "drive"
	ScopeInstall https.Scope = "install"
	ScopeForward https.Scope = "forward"
	ScopeAdmin   https.Scope = "admin"
)

const (
	tokensFile   = "tokens.json"
	tokensTemp   = ".tokens.json.tmp" // #nosec G101 -- a file name, not a credential
	tokenPrefix  = "flt_"
	maxTokens    = 256
	maxTokenFile = 1 << 20
	tokenSettle  = 2 * time.Second // a token file younger than this is re-read on every request
	// DefaultTokenTTL is a token's lifetime when its creator names none.
	DefaultTokenTTL = 30 * 24 * time.Hour
	// MaxTokenTTL bounds every token's lifetime.
	MaxTokenTTL = 365 * 24 * time.Hour
)

var (
	// ErrTokenFile reports a token file that is not private to this account or not well formed. Serve refuses every token
	// until it is fixed; it never repairs one.
	ErrTokenFile = errors.New("serve: the token file is not private or not valid")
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

type tokenFile struct {
	Tokens map[string]TokenInfo `json:"tokens"` // sha256 hex of the secret → token
	V      int                  `json:"v"`
}

// fileKey identifies one version of the token file, so Authenticate re-reads it only after a change.
type fileKey struct {
	ino, size, mtime int64
}

// Tokens is the member's token store: dir/tokens.json, mode 0600 in a 0700 directory, both owned by this account. It
// holds sha256 digests of the secrets, never the secrets. Writers take an exclusive lock on dir and replace the file
// atomically; Authenticate re-reads the file whenever it changed, so a revoke applies to the next request.
type Tokens struct {
	now   func() time.Time
	cache map[string]TokenInfo
	dir   string
	key   fileKey
	mu    sync.Mutex
}

// NewTokens returns the store in dir. now is the clock for expiry.
func NewTokens(dir string, now func() time.Time) *Tokens { return &Tokens{dir: dir, now: now} }

// Authenticate maps a secret to its grant. An unknown, malformed or expired secret is https.ErrAuth. Every stored digest
// is compared in constant time.
func (t *Tokens) Authenticate(ctx context.Context, secret string) (https.Grant, error) {
	if !tokenText.MatchString(secret) {
		return https.Grant{}, https.ErrAuth
	}
	tokens, err := t.current(ctx)
	if err != nil {
		return https.Grant{}, err
	}
	sum := sha256.Sum256([]byte(secret))
	want := hex.EncodeToString(sum[:])
	var found *TokenInfo
	for digest, info := range tokens {
		if subtle.ConstantTimeCompare([]byte(digest), []byte(want)) == 1 {
			found = &info
		}
	}
	if found == nil || t.now().Unix() >= found.Expires {
		return https.Grant{}, https.ErrAuth
	}
	return https.Grant{Name: found.Name, Key: grantKey(sum[:]), Devices: found.Devices, Scopes: found.Scopes}, nil
}

// Valid reports whether grant still stands: the token it came from is in the file, under the same name, and has not
// expired. A revoke applies on the next call, since the file is re-read whenever it changed; a token revoked and made
// again under the same name has a new digest, so the old grant is withdrawn. An unreadable store withdraws every grant:
// serve refuses every token in that state too.
func (t *Tokens) Valid(ctx context.Context, grant https.Grant) bool {
	tokens, err := t.current(ctx)
	if err != nil {
		return false
	}
	for digest, info := range tokens {
		raw, err := hex.DecodeString(digest)
		if err == nil && grantKey(raw) == grant.Key && info.Name == grant.Name {
			return t.now().Unix() < info.Expires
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

// current returns the parsed file, re-reading it only when its inode, size or mtime changed. A missing file is an empty
// store.
func (t *Tokens) current(ctx context.Context) (map[string]TokenInfo, error) {
	t.mu.Lock()
	defer t.mu.Unlock()
	if err := ctx.Err(); err != nil {
		return nil, fmt.Errorf("serve: %w", err)
	}
	if err := privateDir(t.dir); err != nil {
		return nil, err
	}
	info, err := os.Lstat(t.dir + "/" + tokensFile)
	if errors.Is(err, fs.ErrNotExist) {
		t.cache, t.key = nil, fileKey{}
		return map[string]TokenInfo{}, nil
	}
	if err != nil {
		return nil, fmt.Errorf("serve: %w", err)
	}
	// A file changed within the last 2 s is re-read even with an unchanged key: two quick rewrites can reuse an inode with
	// the same size inside the filesystem's mtime granularity (REVIEW-1599-r1 N1).
	if key := keyOf(info); t.cache != nil && key == t.key && time.Since(info.ModTime()) > tokenSettle {
		return t.cache, nil
	}
	root, err := os.OpenRoot(t.dir)
	if err != nil {
		return nil, fmt.Errorf("serve: %w", err)
	}
	defer func() { _ = root.Close() }()
	file, key, err := readTokens(root)
	if err != nil {
		return nil, err
	}
	t.cache, t.key = file.Tokens, key
	return t.cache, nil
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
	err = t.update(ctx, func(file *tokenFile) error {
		if len(file.Tokens) >= maxTokens {
			return fmt.Errorf("%w: the store holds %d tokens; revoke one first", ErrTokenRequest, maxTokens)
		}
		for _, other := range file.Tokens {
			if other.Name == info.Name {
				return fmt.Errorf("%w: a token named %s exists", ErrTokenRequest, info.Name)
			}
		}
		file.Tokens[hex.EncodeToString(sum[:])] = info
		return nil
	})
	if err != nil {
		return "", TokenInfo{}, err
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
	return t.update(ctx, func(file *tokenFile) error {
		for digest, info := range file.Tokens {
			if info.Name == name {
				delete(file.Tokens, digest)
				return nil
			}
		}
		return fmt.Errorf("%w: %s", ErrNoToken, name)
	})
}

// List returns the tokens by name, without secrets or digests.
func (t *Tokens) List(ctx context.Context) ([]TokenInfo, error) {
	tokens, err := t.current(ctx)
	if err != nil {
		return nil, err
	}
	out := make([]TokenInfo, 0, len(tokens))
	for _, info := range tokens {
		out = append(out, info)
	}
	sort.Slice(out, func(i, j int) bool { return out[i].Name < out[j].Name })
	return out, nil
}

// update reads, changes and atomically replaces the file under the directory lock.
func (t *Tokens) update(ctx context.Context, change func(*tokenFile) error) error {
	if err := privateDir(t.dir); err != nil {
		return err
	}
	root, err := os.OpenRoot(t.dir)
	if err != nil {
		return fmt.Errorf("serve: %w", err)
	}
	defer func() { _ = root.Close() }()
	if info, serr := root.Stat("."); serr != nil || privateInfo(t.dir, info, true) != nil {
		return fmt.Errorf("%w: %s changed while opening", ErrTokenFile, t.dir)
	}
	lock, err := root.Open(".")
	if err != nil {
		return fmt.Errorf("serve: %w", err)
	}
	defer func() { _ = lock.Close() }() // closing releases the lock
	if lerr := flock(ctx, lock); lerr != nil {
		return lerr
	}
	file, _, err := readTokens(root)
	if errors.Is(err, fs.ErrNotExist) {
		file, err = tokenFile{V: 1, Tokens: map[string]TokenInfo{}}, nil
	}
	if err != nil {
		return err
	}
	if cerr := change(&file); cerr != nil {
		return cerr
	}
	data, err := json.Marshal(file)
	if err != nil {
		return fmt.Errorf("serve: encode tokens: %w", err)
	}
	if werr := replacePrivate(root, lock, data); werr != nil {
		return werr
	}
	t.mu.Lock()
	t.cache = nil // the next Authenticate re-reads the file
	t.mu.Unlock()
	return nil
}

// readTokens opens tokens.json without following a symlink or blocking on a FIFO, checks the descriptor's owner and mode,
// and parses it strictly.
func readTokens(root *os.Root) (tokenFile, fileKey, error) {
	// os.Root follows a relative symlink that stays inside the directory even with O_NOFOLLOW, so check the name first;
	// only this account can change the 0700 directory between the check and the open.
	if link, lerr := root.Lstat(tokensFile); lerr == nil && !link.Mode().IsRegular() {
		return tokenFile{}, fileKey{}, fmt.Errorf("%w: %s is not a regular file", ErrTokenFile, tokensFile)
	}
	f, err := root.OpenFile(tokensFile, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0)
	if err != nil {
		if errors.Is(err, fs.ErrNotExist) {
			return tokenFile{}, fileKey{}, err //nolint:wrapcheck // callers test for fs.ErrNotExist
		}
		return tokenFile{}, fileKey{}, fmt.Errorf("%w: %w", ErrTokenFile, err)
	}
	defer func() { _ = f.Close() }()
	info, err := f.Stat()
	if err != nil {
		return tokenFile{}, fileKey{}, fmt.Errorf("serve: %w", err)
	}
	if perr := privateInfo(tokensFile, info, false); perr != nil {
		return tokenFile{}, fileKey{}, perr
	}
	if info.Size() > maxTokenFile {
		return tokenFile{}, fileKey{}, fmt.Errorf("%w: %s is too large", ErrTokenFile, tokensFile)
	}
	data := make([]byte, info.Size())
	if _, err = f.ReadAt(data, 0); err != nil {
		return tokenFile{}, fileKey{}, fmt.Errorf("serve: read %s: %w", tokensFile, err)
	}
	var file tokenFile
	if err = strictjson.Validate(data); err != nil {
		return tokenFile{}, fileKey{}, fmt.Errorf("%w: %w", ErrTokenFile, err)
	}
	decoder := json.NewDecoder(bytes.NewReader(data))
	decoder.DisallowUnknownFields()
	if err = decoder.Decode(&file); err != nil || file.V != 1 || file.Tokens == nil || !validFile(&file) {
		return tokenFile{}, fileKey{}, fmt.Errorf("%w: %s", ErrTokenFile, tokensFile)
	}
	return file, keyOf(info), nil
}

func validFile(file *tokenFile) bool {
	names := map[https.TokenName]bool{}
	for digest, info := range file.Tokens {
		raw, err := hex.DecodeString(digest)
		if err != nil || len(raw) != sha256.Size || hex.EncodeToString(raw) != digest || names[info.Name] ||
			!tokenName.MatchString(string(info.Name)) || len(info.Scopes) == 0 || info.Expires <= info.Created {
			return false
		}
		names[info.Name] = true
		for _, s := range info.Scopes {
			if !validScope(s) {
				return false
			}
		}
		for _, d := range info.Devices {
			if !deviceRe.MatchString(string(d)) {
				return false
			}
		}
	}
	return len(file.Tokens) <= maxTokens
}

// replacePrivate writes data to a fresh temporary file, syncs it, renames it over tokens.json and syncs the directory.
// The caller holds the directory lock, so a leftover temporary file is a crashed writer's.
func replacePrivate(root *os.Root, dir *os.File, data []byte) error {
	if err := root.Remove(tokensTemp); err != nil && !errors.Is(err, fs.ErrNotExist) {
		return fmt.Errorf("serve: remove %s: %w", tokensTemp, err)
	}
	f, err := root.OpenFile(tokensTemp, os.O_WRONLY|os.O_CREATE|os.O_EXCL|syscall.O_NOFOLLOW, 0o600)
	if err != nil {
		return fmt.Errorf("serve: create %s: %w", tokensTemp, err)
	}
	err = f.Chmod(0o600) // a narrower umask would fail the mode check on the next read
	if err == nil {
		_, err = f.Write(data)
	}
	if err == nil {
		err = f.Sync()
	}
	if cerr := f.Close(); err == nil {
		err = cerr
	}
	if err == nil {
		err = root.Rename(tokensTemp, tokensFile)
	}
	if err != nil {
		_ = root.Remove(tokensTemp)
		return fmt.Errorf("serve: write %s: %w", tokensFile, err)
	}
	if err = dir.Sync(); err != nil {
		return fmt.Errorf("serve: sync the token directory: %w", err)
	}
	return nil
}

func keyOf(info fs.FileInfo) fileKey {
	key := fileKey{size: info.Size(), mtime: info.ModTime().UnixNano()}
	if st, ok := info.Sys().(*syscall.Stat_t); ok {
		key.ino = int64(st.Ino) //nolint:gosec // G115: an inode number fits
	}
	return key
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

// flock takes the directory lock, polling so a writer that hangs cannot outlive ctx.
func flock(ctx context.Context, dir *os.File) error {
	raw, err := dir.SyscallConn()
	if err != nil {
		return fmt.Errorf("serve: lock: %w", err)
	}
	for {
		var lerr error
		if err := raw.Control(func(fd uintptr) {
			lerr = syscall.Flock(int(fd), syscall.LOCK_EX|syscall.LOCK_NB) //nolint:gosec // G115: a descriptor
		}); err != nil {
			return fmt.Errorf("serve: lock: %w", err)
		}
		if lerr == nil {
			return nil
		}
		if !errors.Is(lerr, syscall.EWOULDBLOCK) && !errors.Is(lerr, syscall.EINTR) {
			return fmt.Errorf("serve: lock: %w", lerr)
		}
		select {
		case <-ctx.Done():
			return fmt.Errorf("serve: lock: %w", ctx.Err())
		case <-time.After(20 * time.Millisecond):
		}
	}
}
