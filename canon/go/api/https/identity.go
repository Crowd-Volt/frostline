package https

import (
	"context"
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/tls"
	"crypto/x509"
	"crypto/x509/pkix"
	"encoding/pem"
	"errors"
	"fmt"
	"io/fs"
	"math/big"
	"os"
	"syscall"
	"time"
)

const (
	identityFile = "tls-identity.pem" // the private key and the certificate, written together
	identityTemp = ".tls-identity.pem.tmp"
	maxPEM       = 64 << 10
)

// openRoot opens the key directory; tests replace it to swap the directory after the path check.
var openRoot = os.OpenRoot

// ErrPrivate reports a key directory or file that another account could read, replace or own.
var ErrPrivate = errors.New("https: the TLS key must be private to this account")

// Identity is serve's TLS key and the pin a client checks it against.
type Identity struct {
	Cert tls.Certificate
	Pin  Pin
}

// LoadIdentity reads the key pair in dir, creating it on first use. dir must be a directory of mode 0700 owned by the
// calling account and the identity a regular file of mode 0600 owned by it; anything else is refused, never repaired. The
// caller vouches for dir's ancestors (serve keeps it under the account's own home or state directory).
//
// A first start writes key and certificate as one file, synced and renamed into place under an exclusive lock on dir, so
// a crash or a competing start leaves either no identity or a whole one. An existing identity is never replaced.
func LoadIdentity(ctx context.Context, dir string, now time.Time) (Identity, error) {
	if err := ctx.Err(); err != nil {
		return Identity{}, fmt.Errorf("https: %w", err)
	}
	if err := private(dir, true); err != nil {
		return Identity{}, err
	}
	root, err := openRoot(dir)
	if err != nil {
		return Identity{}, fmt.Errorf("https: open %s: %w", dir, err)
	}
	defer func() { _ = root.Close() }()
	// The check above named a path; check the directory this handle actually holds.
	info, err := root.Stat(".")
	if err != nil {
		return Identity{}, fmt.Errorf("https: %w", err)
	}
	if perr := privateInfo(dir, info, true); perr != nil {
		return Identity{}, perr
	}
	lock, err := root.Open(".")
	if err != nil {
		return Identity{}, fmt.Errorf("https: %w", err)
	}
	defer func() { _ = lock.Close() }() // closing releases the lock
	if lerr := flock(ctx, lock); lerr != nil {
		return Identity{}, lerr
	}
	bundle, err := readPrivate(ctx, root, identityFile)
	if errors.Is(err, fs.ErrNotExist) {
		if bundle, err = generate(now); err == nil {
			err = commitPrivate(ctx, root, lock, bundle)
		}
	}
	if err != nil {
		return Identity{}, err
	}
	cert, err := tls.X509KeyPair(bundle, bundle) // each call takes its own block type from the bundle
	if err != nil {
		return Identity{}, fmt.Errorf("https: key pair in %s: %w", dir, err)
	}
	leaf, err := x509.ParseCertificate(cert.Certificate[0])
	if err != nil {
		return Identity{}, fmt.Errorf("https: certificate in %s: %w", dir, err)
	}
	cert.Leaf = leaf
	return Identity{Cert: cert, Pin: PinOf(leaf)}, nil
}

// flock takes the directory lock, polling so a competing start that hangs cannot outlive ctx.
func flock(ctx context.Context, dir *os.File) error {
	raw, err := dir.SyscallConn()
	if err != nil {
		return fmt.Errorf("https: lock: %w", err)
	}
	for {
		var lerr error
		if err := raw.Control(func(fd uintptr) {
			lerr = syscall.Flock(int(fd), syscall.LOCK_EX|syscall.LOCK_NB) //nolint:gosec // G115: a descriptor
		}); err != nil {
			return fmt.Errorf("https: lock: %w", err)
		}
		if lerr == nil {
			return nil
		}
		if !errors.Is(lerr, syscall.EWOULDBLOCK) && !errors.Is(lerr, syscall.EINTR) {
			return fmt.Errorf("https: lock: %w", lerr)
		}
		select {
		case <-ctx.Done():
			return fmt.Errorf("https: lock: %w", ctx.Err())
		case <-time.After(20 * time.Millisecond):
		}
	}
}

func generate(now time.Time) ([]byte, error) {
	key, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		return nil, fmt.Errorf("https: generate key: %w", err)
	}
	serial, err := rand.Int(rand.Reader, new(big.Int).Lsh(big.NewInt(1), 127))
	if err != nil {
		return nil, fmt.Errorf("https: serial: %w", err)
	}
	template := &x509.Certificate{
		SerialNumber: serial,
		Subject:      pkix.Name{CommonName: "frostline serve"},
		NotBefore:    now.Add(-time.Hour),
		NotAfter:     now.AddDate(20, 0, 0),
		KeyUsage:     x509.KeyUsageDigitalSignature,
		ExtKeyUsage:  []x509.ExtKeyUsage{x509.ExtKeyUsageServerAuth},
	}
	der, err := x509.CreateCertificate(rand.Reader, template, template, &key.PublicKey, key)
	if err != nil {
		return nil, fmt.Errorf("https: self-sign: %w", err)
	}
	keyDER, err := x509.MarshalPKCS8PrivateKey(key)
	if err != nil {
		return nil, fmt.Errorf("https: encode key: %w", err)
	}
	bundle := pem.EncodeToMemory(&pem.Block{Type: "PRIVATE KEY", Bytes: keyDER})
	return append(bundle, pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: der})...), nil
}

// private checks owner and mode without following a final symlink.
func private(path string, dir bool) error {
	info, err := os.Lstat(path)
	if err != nil {
		return fmt.Errorf("https: %w", err)
	}
	return privateInfo(path, info, dir)
}

func privateInfo(path string, info fs.FileInfo, dir bool) error {
	st, ok := info.Sys().(*syscall.Stat_t)
	want := fs.FileMode(0o600)
	if dir {
		want = fs.ModeDir | 0o700
	}
	if !ok || int(st.Uid) != os.Geteuid() || info.Mode() != want {
		return fmt.Errorf("%w: %s is %v", ErrPrivate, path, info.Mode())
	}
	return nil
}

// readPrivate opens without following a symlink and without blocking on a FIFO, then checks the opened descriptor.
func readPrivate(ctx context.Context, root *os.Root, name string) ([]byte, error) {
	if err := ctx.Err(); err != nil {
		return nil, fmt.Errorf("https: %w", err)
	}
	// os.Root follows a relative symlink that stays inside the directory even with O_NOFOLLOW, so check the name first; only
	// this account can change the 0700 directory between the check and the open. A name that is not there is the open's to report.
	if link, lerr := root.Lstat(name); lerr == nil && !link.Mode().IsRegular() {
		return nil, fmt.Errorf("%w: %s is not a regular file", ErrPrivate, name)
	}
	f, err := root.OpenFile(name, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0)
	if err != nil {
		return nil, fmt.Errorf("https: %w", err)
	}
	defer func() { _ = f.Close() }()
	info, err := f.Stat()
	if err != nil {
		return nil, fmt.Errorf("https: %w", err)
	}
	if err := privateInfo(name, info, false); err != nil {
		return nil, err
	}
	if info.Size() > maxPEM {
		return nil, fmt.Errorf("%w: %s is too large", ErrPrivate, name)
	}
	b := make([]byte, info.Size())
	if _, err := f.ReadAt(b, 0); err != nil {
		return nil, fmt.Errorf("https: read %s: %w", name, err)
	}
	return b, nil
}

// commitPrivate installs data as the identity: a fresh temporary file, synced, linked to the identity name (never over an
// existing one), then the directory synced. The caller holds the directory lock, so a leftover temporary file is a crashed start's and is replaced.
func commitPrivate(ctx context.Context, root *os.Root, dir *os.File, data []byte) error {
	if err := ctx.Err(); err != nil {
		return fmt.Errorf("https: %w", err)
	}
	if err := root.Remove(identityTemp); err != nil && !errors.Is(err, fs.ErrNotExist) {
		return fmt.Errorf("https: remove %s: %w", identityTemp, err)
	}
	f, err := root.OpenFile(identityTemp, os.O_WRONLY|os.O_CREATE|os.O_EXCL|syscall.O_NOFOLLOW, 0o600)
	if err != nil {
		return fmt.Errorf("https: create %s: %w", identityTemp, err)
	}
	err = writeSynced(f, data)
	if cerr := f.Close(); err == nil && cerr != nil {
		err = fmt.Errorf("https: %w", cerr)
	}
	if err == nil {
		// A link never replaces: an identity that appeared meanwhile, by any writer, is kept and this start fails.
		if err = root.Link(identityTemp, identityFile); err != nil {
			err = fmt.Errorf("https: install %s: %w", identityFile, err)
		}
	}
	_ = root.Remove(identityTemp)
	if err != nil {
		return err
	}
	if err := dir.Sync(); err != nil {
		return fmt.Errorf("https: sync the key directory: %w", err)
	}
	return nil
}

func writeSynced(f *os.File, data []byte) error {
	if err := f.Chmod(0o600); err != nil { // the umask cannot widen 0600, but a narrower one would break the mode check
		return fmt.Errorf("https: %w", err)
	}
	if _, err := f.Write(data); err != nil {
		return fmt.Errorf("https: write %s: %w", f.Name(), err)
	}
	if err := f.Sync(); err != nil {
		return fmt.Errorf("https: sync %s: %w", f.Name(), err)
	}
	return nil
}
