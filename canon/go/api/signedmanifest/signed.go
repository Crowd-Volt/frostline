// Package signedmanifest is the client manifest a box's core signs and a laptop verifies: the sha256 of each front build the
// kit pins, a sequence number that only grows, and an ed25519 signature by a key only the core holds.
package signedmanifest

import (
	"crypto/ed25519"
	"crypto/rand"
	"crypto/sha256"
	"crypto/subtle"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"sync"
	"syscall"
)

// StateDir is where the signer keeps its key and sequence record, under the state directory: the core's other secrets live
// there too (the owner store), and nsguard hides it from every device tree. Device trees run as the service uid, so file
// modes cannot keep them out of the state root (REVIEW-1690b B1).
const StateDir = "control-socket"

// manifestContext starts every signed payload, so a signature over a manifest is never a signature over anything else.
const manifestContext = "frostline-client-manifest-v1\n"

// ErrManifest reports a client manifest a laptop will not trust.
var ErrManifest = errors.New("signedmanifest: client manifest")

// Manifest is /v1/client/manifest: the sha256 the kit pins for each front build, a sequence number that only grows, and the
// box core's ed25519 signature over both. The key is the core's (it runs as the service user, so no member can read it);
// a laptop trusts a manifest only when sha256(key) is the fingerprint its invite carried (REVIEW-1690 B2).
type Manifest struct {
	Targets map[string]string `json:"targets"`
	Key     string            `json:"key"`
	Sig     string            `json:"sig"`
	Seq     uint64            `json:"seq"`
	V       int               `json:"v"`
}

func (m *Manifest) payload() []byte {
	names := make([]string, 0, len(m.Targets))
	for t := range m.Targets {
		names = append(names, t)
	}
	slices.Sort(names)
	var b strings.Builder
	b.WriteString(manifestContext)
	b.WriteString(strconv.FormatUint(m.Seq, 10))
	b.WriteByte('\n')
	for _, n := range names {
		b.WriteString(n + " " + m.Targets[n] + "\n")
	}
	return []byte(b.String())
}

// KeyFingerprint is the 64 hex digits of the sha256 of a core public key: what an invite and a context carry.
func KeyFingerprint(pub ed25519.PublicKey) string {
	sum := sha256.Sum256(pub)
	return hex.EncodeToString(sum[:])
}

// SignManifest signs targets (target to 64 hex digits) at seq.
func SignManifest(priv ed25519.PrivateKey, seq uint64, targets map[string]string) Manifest {
	pub, _ := priv.Public().(ed25519.PublicKey)
	m := Manifest{V: 1, Seq: seq, Targets: targets, Key: base64.StdEncoding.EncodeToString(pub)}
	m.Sig = base64.StdEncoding.EncodeToString(ed25519.Sign(priv, m.payload()))
	return m
}

// Verify checks the manifest against the core fingerprint a context holds: the key must hash to it and must have signed
// exactly these targets and this sequence number.
func (m *Manifest) Verify(fp string) error {
	pub, err := base64.StdEncoding.DecodeString(m.Key)
	sig, serr := base64.StdEncoding.DecodeString(m.Sig)
	if m.V != 1 || err != nil || serr != nil || len(pub) != ed25519.PublicKeySize || len(sig) != ed25519.SignatureSize {
		return fmt.Errorf("%w: unsigned or unreadable", ErrManifest)
	}
	got := KeyFingerprint(pub)
	if len(fp) != len(got) || subtle.ConstantTimeCompare([]byte(fp), []byte(got)) != 1 {
		return fmt.Errorf("%w: signed by a key that is not this box's core key; nothing was installed (ask your admin for a new invite, then run frostline update --context NAME)", ErrManifest)
	}
	if !ed25519.Verify(pub, m.payload(), sig) {
		return fmt.Errorf("%w: the signature does not match", ErrManifest)
	}
	return nil
}

// PinSet is the sha256 of the sorted "target digest" lines of targets: one 64-hex value that names the exact set of front
// builds a kit pins. An invite carries it, so an installer can check the digests it fetches against what the admin's own core
// signed (REVIEW-1690b S2).
func PinSet(targets map[string]string) string {
	names := make([]string, 0, len(targets))
	for t := range targets {
		names = append(names, t)
	}
	slices.Sort(names)
	var b strings.Builder
	for _, n := range names {
		b.WriteString(n + " " + targets[n] + "\n")
	}
	sum := sha256.Sum256([]byte(b.String()))
	return hex.EncodeToString(sum[:])
}

// PinSet is the pin-set digest of this manifest's targets.
func (m *Manifest) PinSet() string { return PinSet(m.Targets) }

// Digest is a sha256.
type Digest [sha256.Size]byte

// ParseDigest reads 64 lowercase hex digits.
func ParseDigest(s string) (Digest, error) {
	var d Digest
	raw, err := hex.DecodeString(s)
	if err != nil || len(raw) != len(d) || s != strings.ToLower(s) {
		return d, errors.New("not a sha256 in lowercase hex")
	}
	copy(d[:], raw)
	return d, nil
}

// LoadPins reads the client builds a kit pins: libexec/frostline-client/<target>.sha256, each holding the lowercase hex
// sha256 of that target's front binary. A malformed pin is an error, never skipped.
func LoadPins(kit string) (map[string]Digest, error) {
	dir := filepath.Join(kit, "libexec", "frostline-client")
	entries, err := os.ReadDir(dir)
	if err != nil {
		return nil, fmt.Errorf("signedmanifest: %w", err)
	}
	builds := make(map[string]Digest)
	for _, e := range entries {
		target, ok := strings.CutSuffix(e.Name(), ".sha256")
		if !ok || !e.Type().IsRegular() {
			continue
		}
		data, rerr := os.ReadFile(filepath.Join(dir, e.Name())) // #nosec G304 -- the kit's own pin files
		if rerr != nil {
			return nil, fmt.Errorf("signedmanifest: %w", rerr)
		}
		digest, derr := ParseDigest(strings.TrimSpace(string(data)))
		if derr != nil {
			return nil, fmt.Errorf("signedmanifest: %s: %w", e.Name(), derr)
		}
		builds[target] = digest
	}
	if len(builds) == 0 {
		return nil, fmt.Errorf("signedmanifest: no client build pinned in %s", dir)
	}
	return builds, nil
}

// Signer is the core's half: the signing key and the sequence counter live in State/control-socket (hidden from every device tree), the pins in the kit it runs from. The key is made on first use, 0600, and never leaves the core; the sequence
// number goes up exactly when the set of pinned digests differs from the last one signed.
type Signer struct {
	State string
	Kit   string
	mu    sync.Mutex
}

type seqRecord struct {
	Digest string `json:"digest"`
	Seq    uint64 `json:"seq"`
}

const (
	signerKeyFile = "client-manifest.key"
	signerSeqFile = "client-manifest.seq"
)

// dir is the signer's directory under State, made 0700 when missing.
func (s *Signer) dir() (string, error) {
	dir := filepath.Join(s.State, StateDir)
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return "", fmt.Errorf("signedmanifest: %w", err)
	}
	return dir, nil
}

func (s *Signer) key() (ed25519.PrivateKey, error) {
	dir, err := s.dir()
	if err != nil {
		return nil, err
	}
	path := filepath.Join(dir, signerKeyFile)
	data, err := readSmall(path, true)
	if errors.Is(err, os.ErrNotExist) {
		priv, cerr := createKey(path)
		if cerr == nil {
			return priv, nil
		}
		if !errors.Is(cerr, os.ErrExist) {
			return nil, cerr
		}
		data, err = readSmall(path, true) // another start made it first
	}
	if err != nil {
		return nil, fmt.Errorf("signedmanifest: manifest key: %w", err)
	}
	seed, derr := base64.StdEncoding.DecodeString(strings.TrimSpace(string(data)))
	if derr != nil || len(seed) != ed25519.SeedSize {
		return nil, fmt.Errorf("signedmanifest: %s is damaged", path)
	}
	return ed25519.NewKeyFromSeed(seed), nil
}

// createKey makes the key file exclusively, 0600; an existing file is os.ErrExist.
func createKey(path string) (ed25519.PrivateKey, error) {
	_, priv, err := ed25519.GenerateKey(rand.Reader)
	if err != nil {
		return nil, fmt.Errorf("signedmanifest: manifest key: %w", err)
	}
	f, err := os.OpenFile(path, os.O_WRONLY|os.O_CREATE|os.O_EXCL|syscall.O_NOFOLLOW, 0o600) // #nosec G304 -- the core's state
	if err != nil {
		return nil, fmt.Errorf("signedmanifest: manifest key: %w", err)
	}
	_, werr := f.WriteString(base64.StdEncoding.EncodeToString(priv.Seed()) + "\n")
	if cerr := f.Close(); werr == nil {
		werr = cerr
	}
	if werr != nil {
		_ = os.Remove(path)
		return nil, fmt.Errorf("signedmanifest: manifest key: %w", werr)
	}
	return priv, nil
}

// readSmall reads a small regular file without following a link. A private file (the key) must also be owned by this uid and
// closed to group and others.
func readSmall(path string, private bool) ([]byte, error) {
	f, err := os.OpenFile(path, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0) // #nosec G304 -- the core's state
	if err != nil {
		return nil, err //nolint:wrapcheck // callers test for ErrNotExist
	}
	defer func() { _ = f.Close() }()
	info, err := f.Stat()
	if err != nil || !info.Mode().IsRegular() || info.Size() > 4096 {
		return nil, fmt.Errorf("%s is not a small regular file", path)
	}
	if st, ok := info.Sys().(*syscall.Stat_t); private && (!ok || int(st.Uid) != os.Geteuid() || info.Mode().Perm()&0o077 != 0) { //nolint:gosec // G115: a uid
		return nil, fmt.Errorf("%s must be owned by the core and closed to everyone else (mode 0600)", path)
	}
	return io.ReadAll(io.LimitReader(f, 4096))
}

// Anchors is what a core vouches for about its box, for an installer to trust: the fingerprint of the key that signs the
// client manifest, the digest of the build set it signed and that manifest's sequence number. The installer of GET /i/CODE
// carries them and trusts nothing the box says later unless it matches them.
type Anchors struct {
	Core   string `json:"core"`
	PinSet string `json:"pinset"`
	Seq    uint64 `json:"seq"`
}

// AnchorsOf reads the anchors from the core's signing half (the zero value when sign is nil: a core that signs nothing).
func AnchorsOf(sign interface {
	Fingerprint() (string, error)
	Signed() (Manifest, error)
}) (Anchors, error) {
	if sign == nil {
		return Anchors{}, nil
	}
	fingerprint, err := sign.Fingerprint()
	if err != nil {
		return Anchors{}, err
	}
	signed, err := sign.Signed()
	if err != nil {
		return Anchors{}, err
	}
	return Anchors{Core: fingerprint, PinSet: signed.PinSet(), Seq: signed.Seq}, nil
}

// Fingerprint is the fingerprint of the core's signing key, made when it does not exist yet.
func (s *Signer) Fingerprint() (string, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	priv, err := s.key()
	if err != nil {
		return "", err
	}
	pub, _ := priv.Public().(ed25519.PublicKey)
	return KeyFingerprint(pub), nil
}

// Signed is the manifest for the kit's pins now.
func (s *Signer) Signed() (Manifest, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	priv, err := s.key()
	if err != nil {
		return Manifest{}, err
	}
	pins, err := LoadPins(s.Kit)
	if err != nil {
		return Manifest{}, err
	}
	targets := make(map[string]string, len(pins))
	for t, d := range pins {
		targets[t] = hex.EncodeToString(d[:])
	}
	probe := Manifest{Targets: targets}
	sum := sha256.Sum256(probe.payload())
	digest := hex.EncodeToString(sum[:])
	rec := seqRecord{Seq: 1, Digest: digest}
	dir, err := s.dir()
	if err != nil {
		return Manifest{}, err
	}
	path := filepath.Join(dir, signerSeqFile)
	changed := true
	switch data, rerr := readSmall(path, false); {
	case rerr == nil:
		var last seqRecord
		if json.Unmarshal(data, &last) != nil {
			return Manifest{}, fmt.Errorf("signedmanifest: %s is damaged", path)
		}
		rec.Seq = last.Seq
		if last.Digest != digest {
			rec.Seq++
		}
		changed = rec != last
	case !errors.Is(rerr, os.ErrNotExist):
		return Manifest{}, fmt.Errorf("signedmanifest: %w", rerr)
	}
	if changed {
		if werr := writeSeq(path, &rec); werr != nil {
			return Manifest{}, werr
		}
	}
	return SignManifest(priv, rec.Seq, targets), nil
}

func writeSeq(path string, rec *seqRecord) error {
	data, err := json.Marshal(rec)
	if err != nil {
		return fmt.Errorf("signedmanifest: %w", err)
	}
	tmp, err := os.CreateTemp(filepath.Dir(path), ".seq.*")
	if err != nil {
		return fmt.Errorf("signedmanifest: manifest sequence: %w", err)
	}
	_, werr := tmp.Write(append(data, '\n'))
	if serr := tmp.Sync(); werr == nil {
		werr = serr
	}
	if cerr := tmp.Close(); werr == nil {
		werr = cerr
	}
	if werr == nil {
		werr = os.Rename(tmp.Name(), path)
	}
	if werr != nil {
		_ = os.Remove(tmp.Name())
		return fmt.Errorf("signedmanifest: manifest sequence: %w", werr)
	}
	return nil
}
