package https

import (
	"context"
	"crypto/sha256"
	"crypto/subtle"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"strconv"
	"strings"

	"frostline/api/invitecode"
	"frostline/api/signedmanifest"
)

// Manifest is /v1/client/manifest, signed by the box core (see package signedmanifest).
type Manifest = signedmanifest.Manifest

// ClientKit is what a box offers a new or stale laptop: the installer script and the kit's front binary for each target.
// Serve checks every binary against its pin as it opens it, so a kit file that no longer matches its pin is never sent.
type ClientKit interface {
	// Installer is the kit's installer script with inv written into it, answered at GET /i/CODE. An error means inv cannot be
	// written into a script (a host that is not a plain name or address).
	Installer(inv *InstallInvite) ([]byte, error)
	// Manifest is the core-signed manifest for the kit's pins now, as the core sent it (the same bytes are relayed).
	Manifest(ctx context.Context) ([]byte, error)
	// Open returns the front binary the kit ships for target, or an error wrapping ErrNoClientBuild.
	Open(target Target) (io.ReadSeekCloser, error)
}

// ErrNoClientBuild is a target the kit has no build for.
var ErrNoClientBuild = errors.New("https: the kit has no client build for this target")

// InstallInvite is what GET /i/CODE writes into the installer: where the laptop reached this box, the key it pinned to get
// here, the anchors the member's core vouched for and the code. Everything the installer does next is pinned to Pin.
type InstallInvite struct {
	Host string
	Code string
	InviteAnchors
	Port int
	Pin  Pin
}

// clientRoutes registers the install and client routes. GET /i/{code} is the one fetch of the install line: it shows the code
// in its path (the line has nothing else to carry it) and answers the installer with this box's invite written into it. The
// manifest and the binaries need a valid token or an unused invite (guardClient), because the pinned digests fingerprint the
// box's kit; they skip the client-build check, since a stale client is exactly who downloads them. Without an Enroller there
// are no codes, so there is no installer either.
func (s *Server) clientRoutes(mux *http.ServeMux) {
	if s.cfg.Enroller != nil {
		mux.HandleFunc("GET /i/{code}", s.invitePage)
	}
	mux.Handle("GET /v1/client/manifest", s.guardClient(s.clientManifest))
	mux.Handle("GET /v1/client/{name}", s.guardClient(s.clientBinary))
}

// invitePage is GET /i/{code}. The code is read as a person types it (invitecode.Normalize) and checked under the enroll
// gate, so a refused one counts against its source exactly as at /v2/enroll; nothing is spent. The host and port written
// into the installer are the ones the laptop used to get here (the Host header, which the laptop's curl wrote): through an
// ssh tunnel that is the tunnel's end. The path is never logged or audited: it holds the code.
func (s *Server) invitePage(w http.ResponseWriter, r *http.Request) {
	if r.ProtoMajor != 2 {
		s.noteRefusal(r, "", KindProtocol)
		refuse(w, KindProtocol, "HTTP/2 is required")
		return
	}
	if !s.acquireTotal() {
		s.noteRefusal(r, "", KindLimit)
		refuse(w, KindLimit, "serve is at its request limit")
		return
	}
	defer s.releaseTotal()
	host, port, ok := requestHost(r.Host)
	if !ok {
		s.noteRefusal(r, "", KindProtocol)
		refuse(w, KindProtocol, "the request names no host this box can write into an installer")
		return
	}
	code, _ := invitecode.Normalize(r.PathValue("code"))
	anchors, kind, message := s.checkInvite(r, code)
	if kind != "" {
		s.noteRefusal(r, "", kind)
		refuse(w, kind, message)
		return
	}
	if !hexDigest(anchors.Core) || !hexDigest(anchors.PinSet) || anchors.Seq == 0 {
		s.cfg.Log.ErrorContext(r.Context(), "the core vouched for no client manifest key; no installer answered")
		refuse(w, KindUnavailable, "the box signs no client manifest, so it cannot answer an installer")
		return
	}
	body, err := s.cfg.ClientKit.Installer(&InstallInvite{Host: host, Port: port, Pin: s.cfg.Pin, Code: code, InviteAnchors: anchors})
	if err != nil {
		s.noteRefusal(r, inviteGrant, KindProtocol)
		refuse(w, KindProtocol, "the request names no host this box can write into an installer")
		return
	}
	s.auditClient("installer", Grant{Name: inviteGrant})
	w.Header().Set("Content-Type", "text/x-shellscript; charset=utf-8")
	w.Header().Set("Cache-Control", "no-store")
	w.Header().Set("Content-Length", strconv.Itoa(len(body)))
	_, _ = w.Write(body)
}

// requestHost splits a Host header into the host and port the client dialed: 443 when it names none, brackets dropped from
// an IPv6 literal. Only a plain name or address is taken (the installer's own check is stricter still).
func requestHost(h string) (string, int, bool) {
	host, portText, err := net.SplitHostPort(h)
	if err != nil {
		host, portText = h, "443"
	}
	port, perr := strconv.Atoi(portText)
	if perr != nil || port < 1 || port > 65535 || host == "" || len(host) > 253 {
		return "", 0, false
	}
	for i := range len(host) {
		c := host[i]
		if (c < 'a' || c > 'z') && (c < 'A' || c > 'Z') && (c < '0' || c > '9') && c != '.' && c != ':' && c != '-' && c != '_' {
			return "", 0, false
		}
	}
	return host, port, true
}

// hexDigest reports whether s is 64 lowercase hex digits (a key fingerprint or a pin-set digest).
func hexDigest(s string) bool {
	if len(s) != 64 {
		return false
	}
	for i := range len(s) {
		if c := s[i]; (c < '0' || c > '9') && (c < 'a' || c > 'f') {
			return false
		}
	}
	return true
}

// clientManifest relays the core's signed manifest. Serve cannot sign (its key is the member's, which the member's other
// processes can read), so it checks only that the core's pins are the ones it serves and passes the bytes through.
func (s *Server) clientManifest(w http.ResponseWriter, r *http.Request, grant Grant) {
	raw, err := s.cfg.ClientKit.Manifest(r.Context())
	var m Manifest
	if err == nil {
		err = json.Unmarshal(raw, &m)
	}
	if err != nil || m.V != 1 || len(m.Targets) != len(s.cfg.Builds) {
		s.cfg.Log.ErrorContext(r.Context(), "signed client manifest unavailable", "err", err)
		refuse(w, KindUnavailable, "the box cannot produce its signed client manifest")
		return
	}
	for t, d := range s.cfg.Builds {
		if m.Targets[string(t)] != d.String() {
			s.cfg.Log.ErrorContext(r.Context(), "the core's client pins differ from serve's", "target", string(t))
			refuse(w, KindUnavailable, "the box's kit changed since serve started; restart frostline-serve")
			return
		}
	}
	s.auditClient("manifest", grant)
	w.Header().Set("Content-Type", "application/json")
	w.Header().Set("Cache-Control", "no-store")
	_, _ = w.Write(raw)
}

// clientBinary serves GET /v1/client/<target> (the front binary) and GET /v1/client/<target>.sha256 (its pinned digest as
// one line of hex, for the installer script, which has no JSON parser). The binary is hashed through the descriptor it is
// then sent from, so a kit file replaced after the check is not what is sent (the kit replaces files by rename).
func (s *Server) clientBinary(w http.ResponseWriter, r *http.Request, grant Grant) {
	name, sumOnly := strings.CutSuffix(r.PathValue("name"), ".sha256")
	target := Target(name)
	want, pinned := s.cfg.Builds[target]
	if !validTarget(name) || !pinned {
		refuse(w, KindNotFound, "no client build for "+name)
		return
	}
	w.Header().Set("Cache-Control", "no-store")
	if sumOnly {
		s.auditClient("sha256 "+name, grant)
		w.Header().Set("Content-Type", "text/plain; charset=utf-8")
		_, _ = io.WriteString(w, want.String()+"\n")
		return
	}
	f, err := s.cfg.ClientKit.Open(target)
	if err != nil {
		s.cfg.Log.ErrorContext(r.Context(), "client build unreadable", "target", name, "err", err)
		refuse(w, KindUnavailable, "the box cannot read its client build for "+name)
		return
	}
	defer func() { _ = f.Close() }()
	h := sha256.New()
	size, err := io.Copy(h, f)
	if err == nil {
		_, err = f.Seek(0, io.SeekStart)
	}
	var got Digest
	h.Sum(got[:0])
	if err != nil || subtle.ConstantTimeCompare(got[:], want[:]) != 1 {
		s.cfg.Log.ErrorContext(r.Context(), "client build does not match its pin", "target", name, "err", err)
		refuse(w, KindUnavailable, "the box's client build for "+name+" does not match its kit pin")
		return
	}
	s.auditClient("binary "+name, grant)
	w.Header().Set("Content-Type", "application/octet-stream")
	w.Header().Set("Content-Length", strconv.FormatInt(size, 10))
	w.Header().Set("Content-Disposition", fmt.Sprintf("attachment; filename=%q", "frostline-"+name))
	_, _ = io.Copy(w, f)
}

func (s *Server) auditClient(what string, grant Grant) {
	if s.cfg.Audit != nil {
		s.cfg.Audit.Record(&Event{At: s.now(), Token: grant.Name, Route: "client", Outcome: what + " scopes=" + scopeList(grant.Scopes)})
	}
}

func scopeList(scopes []Scope) string {
	names := make([]string, len(scopes))
	for i, sc := range scopes {
		names[i] = string(sc)
	}
	return strings.Join(names, ",")
}

// MaxClientBinary bounds a downloaded front binary (the largest ships near 12 MiB).
const MaxClientBinary = 128 << 20

// ClientManifest fetches the kit's signed build manifest from the box this client is pinned to. It needs a valid token. The
// caller must Verify it against the core fingerprint its context holds before it trusts anything in it.
func (c *Client) ClientManifest(ctx context.Context) (Manifest, error) {
	return c.manifest(ctx, "Bearer "+c.token)
}

// InviteManifest is ClientManifest shown an unused invite code instead of a token. It spends nothing: login verifies the
// box this way before it redeems the code. A refused code is a RemoteError of kind auth.
func (c *Client) InviteManifest(ctx context.Context, code string) (Manifest, error) {
	return c.manifest(ctx, inviteScheme+code)
}

func (c *Client) manifest(ctx context.Context, authorization string) (Manifest, error) {
	resp, err := c.getAs(ctx, "/v1/client/manifest", authorization)
	if err != nil {
		return Manifest{}, err
	}
	defer func() { _ = resp.Body.Close() }()
	var m Manifest
	if err = json.NewDecoder(io.LimitReader(resp.Body, 64<<10)).Decode(&m); err != nil || m.V != 1 {
		return Manifest{}, &RemoteError{Kind: KindUnavailable, Status: resp.StatusCode, Message: "unreadable client manifest"}
	}
	return m, nil
}

// DownloadClient streams the box's front binary for target into dst and returns its sha256 and size. The caller compares
// the digest with the manifest's before it uses a byte of it; nothing here trusts the answer's own headers.
func (c *Client) DownloadClient(ctx context.Context, target Target, dst io.Writer) (Digest, int64, error) {
	if !validTarget(string(target)) {
		return Digest{}, 0, fmt.Errorf("%w: client target %q", ErrConfig, target)
	}
	resp, err := c.get(ctx, "/v1/client/"+string(target))
	if err != nil {
		return Digest{}, 0, err
	}
	defer func() { _ = resp.Body.Close() }()
	h := sha256.New()
	n, err := io.Copy(io.MultiWriter(dst, h), io.LimitReader(resp.Body, MaxClientBinary+1))
	if err != nil || n > MaxClientBinary || (resp.ContentLength >= 0 && n != resp.ContentLength) {
		return Digest{}, 0, &RemoteError{Kind: KindUnavailable, Status: resp.StatusCode, Message: "the client download was cut short or too large"}
	}
	var d Digest
	h.Sum(d[:0])
	return d, n, nil
}

func (c *Client) get(ctx context.Context, path string) (*http.Response, error) {
	return c.getAs(ctx, path, "Bearer "+c.token)
}

func (c *Client) getAs(ctx context.Context, path, authorization string) (*http.Response, error) {
	req, err := c.request(ctx, http.MethodGet, path, nil)
	if err != nil {
		return nil, err
	}
	req.Header.Set("Authorization", authorization)
	resp, err := c.http.Do(req)
	if err != nil {
		return nil, fmt.Errorf("https: %s: %w", path, err)
	}
	if resp.StatusCode != http.StatusOK {
		defer func() { _ = resp.Body.Close() }()
		return nil, refused(resp)
	}
	return resp, nil
}
