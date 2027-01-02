// Package remote carries the front's calls to a member's serve over HTTPS: the contexts that name a box, the login that
// saves one, and the caller that sends a call's inputs by content and runs the call over one stream.
//
// Design: inbox/go-core/DESIGN-w2-serve.md §1, §2 and §4. A context is a box address, the SPKI pin of its serve key, a token
// in its own 0600 file and an optional default device, kept under ~/.config/frostline/contexts/.
package remote

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"net"
	"net/netip"
	"net/url"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"syscall"
	"time"

	"frostline/api/https"
	"frostline/domain/lazyre"
	"frostline/internal/strictjson"
	"frostline/render"
)

var (
	// ErrContext reports a context that is missing, malformed or kept with loose permissions.
	ErrContext = errors.New("remote context")
	// ErrNoContext is returned for a name that no saved context has.
	ErrNoContext = fmt.Errorf("%w: no such context", ErrContext)
)

const (
	maxFile   = 16 << 10
	maxToken  = 4096
	currentFn = "current"
)

var nameRE = lazyre.New(`^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$`)

// ValidName reports a context or device name: letters, digits and . _ -, at most 64.
func ValidName(s string) bool { return nameRE.MatchString(s) }

// Context is one saved box.
type Context struct {
	Name   string `json:"name"`
	URL    string `json:"url"`
	Pin    string `json:"pin"`
	Device string `json:"device,omitempty"`
	// Core is the fingerprint of the box core's manifest-signing key, from the invite; a context without one cannot
	// update the front.
	Core string `json:"core,omitempty"`
	// SSH is set for a context `frostline connect` made: its box is reached through ssh (Link), and URL names the literal
	// address the box's serve listens on there, as the box answered.
	SSH *SSH `json:"ssh,omitempty"`
	// TokenName and Expires are the token's name on the box and its end (Unix seconds), for a context a login by invite or
	// connect made: connect renews a token near its end, and `context rm` revokes it on the box over ssh.
	TokenName string `json:"token_name,omitempty"`
	Expires   int64  `json:"expires,omitempty"`
	V         int    `json:"v"`
}

// Resolved is a context with its token read.
type Resolved struct {
	Token string
	dir   string // the config directory the context was read from: where its ssh master's socket and moves are kept
	Context
}

// Store keeps contexts in one private directory. Every file is 0600 and every name is checked without following a link, as
// the serve identity and token files are.
type Store struct {
	root *os.Root
	dir  string
}

// ConfigDir is where the front keeps its contexts: FROSTLINE_CONFIG, else $XDG_CONFIG_HOME/frostline, else
// ~/.config/frostline.
func ConfigDir(getenv func(string) string) (string, error) {
	if d := getenv("FROSTLINE_CONFIG"); d != "" {
		return filepath.Clean(d), nil
	}
	if d := getenv("XDG_CONFIG_HOME"); filepath.IsAbs(d) {
		return filepath.Join(d, "frostline"), nil
	}
	home, err := os.UserHomeDir()
	if err != nil {
		return "", fmt.Errorf("%w: %w", ErrContext, err)
	}
	return filepath.Join(home, ".config", "frostline"), nil
}

// OpenStore opens dir's contexts directory, creating it (0700) when create is set. A directory that does not exist and is
// not created is an empty store (Empty reports it): nothing is saved, nothing can be read, nothing is created.
func OpenStore(dir string, create bool) (*Store, error) {
	contexts := filepath.Join(dir, "contexts")
	if create {
		if err := os.MkdirAll(contexts, 0o700); err != nil {
			return nil, fmt.Errorf("%w: %w", ErrContext, err)
		}
	}
	info, err := os.Lstat(contexts)
	if errors.Is(err, fs.ErrNotExist) && !create {
		return &Store{dir: contexts}, nil
	}
	if err != nil {
		return nil, fmt.Errorf("%w: %w", ErrContext, err)
	}
	if verr := privateInfo(contexts, info, true); verr != nil {
		return nil, verr
	}
	root, err := os.OpenRoot(contexts)
	if err != nil {
		return nil, fmt.Errorf("%w: %w", ErrContext, err)
	}
	// The directory actually opened is checked too: a swap after the path check is refused.
	if opened, serr := root.Stat("."); serr != nil || privateInfo(contexts, opened, true) != nil {
		_ = root.Close()
		return nil, fmt.Errorf("%w: %s is not a private directory", ErrContext, contexts)
	}
	return &Store{root: root, dir: contexts}, nil
}

// Empty reports a store whose directory does not exist.
func (s *Store) Empty() bool { return s.root == nil }

// Close releases the directory.
func (s *Store) Close() {
	if s.root != nil {
		_ = s.root.Close()
	}
}

func privateInfo(path string, info fs.FileInfo, dir bool) error {
	want := fs.FileMode(0o600)
	if dir {
		want = fs.ModeDir | 0o700
	}
	st, ok := info.Sys().(*syscall.Stat_t)
	if !ok || int(st.Uid) != os.Geteuid() || info.Mode() != want {
		return fmt.Errorf("%w: %s must be %v and yours (it is %v)", ErrContext, path, want, info.Mode())
	}
	return nil
}

// Validate checks a context before it is saved.
func (c *Context) Validate() error {
	if !nameRE.MatchString(c.Name) {
		return fmt.Errorf("%w: a context name is letters, digits, . _ - (got %q)", ErrContext, truncate(c.Name))
	}
	u, err := url.Parse(c.URL)
	if err != nil || u.Scheme != "https" || u.Hostname() == "" || u.Port() == "" || u.Path != "" || u.User != nil || u.RawQuery != "" || u.Fragment != "" {
		return fmt.Errorf("%w: want https://HOST:PORT, got %q", ErrContext, truncate(c.URL))
	}
	if _, err = https.ParsePin(c.Pin); err != nil {
		return fmt.Errorf("%w: %w", ErrContext, err)
	}
	if c.Core != "" && !ValidCoreKey(c.Core) {
		return fmt.Errorf("%w: the core key fingerprint is 64 hex digits", ErrContext)
	}
	if c.Device != "" && !nameRE.MatchString(c.Device) {
		return fmt.Errorf("%w: a device name is letters, digits, . _ - (got %q)", ErrContext, truncate(c.Device))
	}
	if c.TokenName != "" && !nameRE.MatchString(c.TokenName) || c.Expires < 0 {
		return fmt.Errorf("%w: the token's name or end is malformed", ErrContext)
	}
	if c.SSH != nil {
		if err := c.SSH.Validate(); err != nil {
			return err
		}
		if _, err := c.serveAddr(); err != nil {
			return err
		}
	}
	return nil
}

// serveAddr is the literal address of an ssh context's URL.
func (c *Context) serveAddr() (netip.AddrPort, error) {
	u, err := url.Parse(c.URL)
	if err == nil {
		if a, perr := netip.ParseAddrPort(u.Host); perr == nil && a.Port() != 0 {
			return a, nil
		}
	}
	return netip.AddrPort{}, fmt.Errorf("%w: a connected context names its serve by IP and port (got %q)", ErrContext, truncate(c.URL))
}

// newClient is the context's https.Client: pinned TLS straight to its URL, or, for a context connect made, through ssh.
// configDir is where the ssh master's socket is kept.
func (c *Context) newClient(configDir, token string, build https.Build) (*https.Client, error) {
	client, _, err := c.newClientLink(configDir, token, build, "")
	return client, err
}

// newClientLink is newClient with the ssh link a connected context's calls go through (nil for a direct one).
func (c *Context) newClientLink(configDir, token string, build https.Build, tempDir string) (*https.Client, *Link, error) {
	pin, err := https.ParsePin(c.Pin)
	if err != nil {
		return nil, nil, fmt.Errorf("%w: %w", ErrContext, err)
	}
	if c.SSH == nil {
		client, cerr := https.NewClient(c.URL, pin, token, build, tempDir)
		if cerr != nil {
			return nil, nil, fmt.Errorf("%w: %w", ErrContext, cerr)
		}
		return client, nil, nil
	}
	if configDir == "" {
		return nil, nil, fmt.Errorf("%w: a connected context is read from a store", ErrContext)
	}
	addr, err := c.serveAddr()
	if err != nil {
		return nil, nil, err
	}
	name, old := c.Name, c.URL
	link, err := NewLink(c.SSH, configDir, addr, pin, func(to netip.AddrPort) error { return saveMoved(configDir, name, old, to) })
	if err != nil {
		return nil, nil, err
	}
	client, err := https.NewClientVia(c.URL, link.DialTLS, token, build, tempDir)
	if err != nil {
		return nil, nil, fmt.Errorf("%w: %w", ErrContext, err)
	}
	return client, link, nil
}

// saveMoved records a connected box's serve at its new address, when the saved context still names the old one.
func saveMoved(configDir, name, old string, to netip.AddrPort) error {
	store, err := OpenStore(configDir, false)
	if err != nil {
		return err
	}
	defer store.Close()
	r, err := store.Get(name)
	if err != nil || r.URL != old {
		return err
	}
	r.URL = "https://" + to.String()
	if verr := r.Validate(); verr != nil {
		return verr
	}
	data, err := json.Marshal(&r.Context)
	if err != nil {
		return fmt.Errorf("%w: %w", ErrContext, err)
	}
	return store.write(name+".json", data)
}

func truncate(s string) string {
	if len(s) > 40 {
		return s[:40] + "…"
	}
	return s
}

// ValidToken reports whether s can be a token: one line of visible ASCII.
func ValidToken(s string) bool {
	if s == "" || len(s) > maxToken {
		return false
	}
	for _, r := range s {
		if r <= ' ' || r > '~' {
			return false
		}
	}
	return true
}

// Save writes the context and its token, token first, each by temporary file and rename, and makes it current when no
// context is.
func (s *Store) Save(c *Context, token string) error {
	c.V = 1
	if err := c.Validate(); err != nil {
		return err
	}
	if !ValidToken(token) {
		return fmt.Errorf("%w: the token must be one line of printable characters", ErrContext)
	}
	data, err := json.Marshal(c)
	if err != nil {
		return fmt.Errorf("%w: %w", ErrContext, err)
	}
	if err := s.write(c.Name+".token", []byte(token+"\n")); err != nil {
		return err
	}
	if err := s.write(c.Name+".json", data); err != nil {
		return err
	}
	if cur, cerr := s.Current(); cerr != nil || cur == "" {
		return s.write(currentFn, []byte(c.Name+"\n"))
	}
	return nil
}

func (s *Store) write(name string, data []byte) error {
	if s.root == nil {
		return fmt.Errorf("%w: there is no contexts directory", ErrContext)
	}
	tmp := "." + name + ".tmp"
	if err := s.root.Remove(tmp); err != nil && !errors.Is(err, fs.ErrNotExist) {
		return fmt.Errorf("%w: %w", ErrContext, err)
	}
	f, err := s.root.OpenFile(tmp, os.O_WRONLY|os.O_CREATE|os.O_EXCL|syscall.O_NOFOLLOW, 0o600)
	if err != nil {
		return fmt.Errorf("%w: %w", ErrContext, err)
	}
	if err = f.Chmod(0o600); err == nil {
		_, err = f.Write(data)
	}
	if err == nil {
		err = f.Sync()
	}
	if cerr := f.Close(); err == nil {
		err = cerr
	}
	if err == nil {
		err = s.root.Rename(tmp, name)
	}
	if err != nil {
		_ = s.root.Remove(tmp)
		return fmt.Errorf("%w: write %s: %w", ErrContext, name, err)
	}
	return nil
}

// read returns a private file's bytes: not a link, not a FIFO, mine, 0600, small.
func (s *Store) read(name string) ([]byte, error) {
	if s.root == nil {
		return nil, fs.ErrNotExist
	}
	// os.Root follows a relative symlink that stays inside the directory even with O_NOFOLLOW, so check the name first.
	if link, err := s.root.Lstat(name); err == nil && !link.Mode().IsRegular() {
		return nil, fmt.Errorf("%w: %s is not a regular file", ErrContext, name)
	}
	f, err := s.root.OpenFile(name, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0)
	if err != nil {
		if errors.Is(err, fs.ErrNotExist) {
			return nil, err //nolint:wrapcheck // callers test for fs.ErrNotExist
		}
		return nil, fmt.Errorf("%w: %w", ErrContext, err)
	}
	defer func() { _ = f.Close() }()
	info, err := f.Stat()
	if err != nil {
		return nil, fmt.Errorf("%w: %w", ErrContext, err)
	}
	if verr := privateInfo(filepath.Join(s.dir, name), info, false); verr != nil {
		return nil, verr
	}
	if info.Size() > maxFile+maxToken {
		return nil, fmt.Errorf("%w: %s is too large", ErrContext, name)
	}
	data, err := io.ReadAll(io.LimitReader(f, info.Size()))
	if err != nil {
		return nil, fmt.Errorf("%w: read %s: %w", ErrContext, name, err)
	}
	return data, nil
}

// Current names the current context, or "" when none is chosen.
func (s *Store) Current() (string, error) {
	data, err := s.read(currentFn)
	if errors.Is(err, fs.ErrNotExist) {
		return "", nil
	}
	if err != nil {
		return "", err
	}
	name := strings.TrimSpace(string(data))
	if !nameRE.MatchString(name) {
		return "", fmt.Errorf("%w: %s names no context", ErrContext, currentFn)
	}
	return name, nil
}

// Get reads one context and its token.
func (s *Store) Get(name string) (*Resolved, error) {
	if !nameRE.MatchString(name) {
		return nil, fmt.Errorf("%w: a context name is letters, digits, . _ - (got %q)", ErrContext, truncate(name))
	}
	data, err := s.read(name + ".json")
	if errors.Is(err, fs.ErrNotExist) {
		return nil, fmt.Errorf("%w: %s", ErrNoContext, name)
	}
	if err != nil {
		return nil, err
	}
	var c Context
	if verr := strictjson.Validate(data); verr != nil {
		return nil, fmt.Errorf("%w: %s.json: %w", ErrContext, name, verr)
	}
	dec := json.NewDecoder(bytes.NewReader(data))
	dec.DisallowUnknownFields()
	if err = dec.Decode(&c); err != nil || c.V != 1 || c.Name != name {
		return nil, fmt.Errorf("%w: %s.json is not a context file", ErrContext, name)
	}
	if verr := c.Validate(); verr != nil {
		return nil, verr
	}
	raw, err := s.read(name + ".token")
	if err != nil {
		return nil, fmt.Errorf("%w: the token of %s: %w", ErrContext, name, err)
	}
	token := strings.TrimSuffix(string(raw), "\n")
	if !ValidToken(token) {
		return nil, fmt.Errorf("%w: the token file of %s is malformed", ErrContext, name)
	}
	return &Resolved{Context: c, Token: token, dir: filepath.Dir(s.dir)}, nil
}

// List returns every saved context, in name order, and the current one's name.
func (s *Store) List() ([]Context, string, error) {
	if s.root == nil {
		return nil, "", nil
	}
	entries, err := fs.ReadDir(s.root.FS(), ".")
	if err != nil {
		return nil, "", fmt.Errorf("%w: %w", ErrContext, err)
	}
	var out []Context
	for _, e := range entries {
		name, ok := strings.CutSuffix(e.Name(), ".json")
		if !ok || !nameRE.MatchString(name) {
			continue
		}
		r, gerr := s.Get(name)
		if gerr != nil {
			return nil, "", gerr
		}
		out = append(out, r.Context)
	}
	slices.SortFunc(out, func(a, b Context) int { return strings.Compare(a.Name, b.Name) })
	cur, err := s.Current()
	return out, cur, err
}

// Use makes a saved context current.
func (s *Store) Use(name string) error {
	if _, err := s.Get(name); err != nil {
		return err
	}
	return s.write(currentFn, []byte(name+"\n"))
}

// Remove deletes a context and its token. The current choice goes with it.
func (s *Store) Remove(name string) error {
	if _, err := s.Get(name); err != nil {
		return err
	}
	if cur, _ := s.Current(); cur == name {
		if err := s.root.Remove(currentFn); err != nil && !errors.Is(err, fs.ErrNotExist) {
			return fmt.Errorf("%w: %w", ErrContext, err)
		}
	}
	for _, n := range []string{name + ".json", name + ".token"} {
		if err := s.root.Remove(n); err != nil && !errors.Is(err, fs.ErrNotExist) {
			return fmt.Errorf("%w: %w", ErrContext, err)
		}
	}
	return nil
}

// Resolve picks the context a call uses: the one named (--context or FROSTLINE_CONTEXT), else the current one. It reports
// false when no context is chosen, which means the box's own core.sock. A name that no saved context has is an error.
func (s *Store) Resolve(name string) (Resolved, bool, error) {
	if name == "" {
		var err error
		if name, err = s.Current(); err != nil || name == "" {
			return Resolved{}, false, err
		}
	}
	r, err := s.Get(name)
	if err != nil {
		return Resolved{}, false, err
	}
	return *r, true, nil
}

// HostName is the context name a login uses when none is given: the box's host.
func HostName(rawURL string) string {
	u, err := url.Parse(rawURL)
	if err != nil {
		return ""
	}
	host := u.Hostname()
	if ip := net.ParseIP(host); ip != nil && ip.To4() == nil {
		return "" // an IPv6 literal is not a name
	}
	return host
}

// lookupAddr is reverse DNS; a test replaces it.
var lookupAddr = net.DefaultResolver.LookupAddr

// BoxName is what to call the box at rawURL: its host when that is a name; for an address, the first label of the name
// reverse DNS gives it (a tailnet's MagicDNS answers 100.x addresses with the machine's name) within half a second; else the
// address itself, or "" for an IPv6 literal, as HostName. The name is lowercased: DNS names ignore case, and so does the
// context store on a Mac. A loopback address (an ssh tunnel) keeps its address.
func BoxName(ctx context.Context, rawURL string) string {
	u, err := url.Parse(rawURL)
	if err != nil {
		return ""
	}
	host := strings.ToLower(HostName(rawURL))
	ip := net.ParseIP(u.Hostname())
	if ip == nil || ip.IsLoopback() || ip.IsUnspecified() {
		return host
	}
	ctx, cancel := context.WithTimeout(ctx, 500*time.Millisecond)
	defer cancel()
	names, err := lookupAddr(ctx, ip.String())
	if err != nil || len(names) == 0 {
		return host
	}
	label, _, _ := strings.Cut(strings.ToLower(strings.TrimSuffix(names[0], ".")), ".")
	if !nameRE.MatchString(label) || net.ParseIP(label) != nil {
		return host
	}
	return label
}

// DisplayName is what the terminal lines call a context's box: the context's name, unless that is only the box's address
// (an invite names a box by its address), then the name BoxName finds for it; without one, the context's name.
func DisplayName(ctx context.Context, c *Context) string {
	if net.ParseIP(c.Name) == nil {
		return c.Name
	}
	if name := BoxName(ctx, c.URL); name != "" && net.ParseIP(name) == nil {
		return name
	}
	return c.Name
}

// DisplayNameSoon starts DisplayName and hands its answer over the channel, so the lookup runs beside a call to the box. For a
// view that shows no name (JSON, the licence) there is no lookup and the answer is the context's name.
func DisplayNameSoon(ctx context.Context, c *Context, view render.VersionView) <-chan string {
	name := make(chan string, 1)
	if view.JSON || view.Licence {
		name <- c.Name
		return name
	}
	go func() { name <- DisplayName(ctx, c) }()
	return name
}

// DefaultName is the name a login gives a context it was not told to name: BoxName's, unless that name came from reverse DNS
// and another box's context already has it in any case (two tailnets can both have a "box", and the store on a Mac ignores
// case); then the address, as HostName. The same box's context keeps the name it has.
func (s *Store) DefaultName(ctx context.Context, rawURL string) string {
	name, host := BoxName(ctx, rawURL), strings.ToLower(HostName(rawURL))
	if name == host {
		return name
	}
	list, _, err := s.List()
	for _, c := range list {
		switch {
		case !strings.EqualFold(c.Name, name): // the store on a Mac ignores case: Box and box are one file
		case c.URL != rawURL:
			return host
		default:
			return c.Name // the same box keeps the name it has, as current names it
		}
	}
	if err != nil {
		return host
	}
	return name
}

// LoginLine is what a login prints in a terminal: the box's name and address, and which box calls go to when it is not this one.
func LoginLine(c *Context, current string) string {
	line := fmt.Sprintf("Logged in to %s (%s).", c.Name, c.URL)
	if current != "" && current != c.Name {
		line += fmt.Sprintf(" Calls still go to %s: frostline context use %s switches.", current, c.Name)
	}
	return line
}

// Login proves a box's pinned key, the token and this build with one authenticated request, and only then saves the
// context.
func Login(ctx context.Context, store *Store, c *Context, token string, build https.Build) error {
	c.V = 1
	if err := c.Validate(); err != nil {
		return err
	}
	if !ValidToken(token) {
		return fmt.Errorf("%w: the token must be one line of printable characters", ErrContext)
	}
	client, err := c.newClient(filepath.Dir(store.dir), token, build)
	if err != nil {
		return err
	}
	if err = client.Check(ctx); err != nil {
		return fmt.Errorf("login to %s: %w", c.URL, err)
	}
	if c.Core != "" {
		// A context that names its core key is saved only when the box's manifest verifies against it (REVIEW-1690b S1).
		if verr := VerifyCore(ctx, client, c.Core); verr != nil {
			return verr
		}
	}
	return store.Save(c, token)
}
