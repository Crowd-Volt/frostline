package https

import (
	"crypto/sha256"
	"crypto/subtle"
	"crypto/tls"
	"crypto/x509"
	"encoding/base64"
	"encoding/hex"
	"errors"
	"fmt"
	"strings"
)

// Digest is a SHA-256 value: a blob's content address or a client build's hash.
type Digest [sha256.Size]byte

// emptyDigest is the digest of no bytes: an empty file's, which has no blob to send or hold.
var emptyDigest = Digest(sha256.Sum256(nil))

// Pin is the SHA-256 of a server certificate's SubjectPublicKeyInfo.
type Pin [sha256.Size]byte

// Target names a client build, for example "darwin-arm64".
type Target string

var (
	// ErrDigest reports a malformed digest.
	ErrDigest = errors.New("https: malformed sha256")
	// ErrPin reports a server key that does not match the pinned key.
	ErrPin = errors.New("https: server key does not match the pinned key")
)

// ParseDigest reads 64 lowercase hex digits.
func ParseDigest(s string) (Digest, error) {
	var d Digest
	if len(s) != 2*len(d) || strings.ToLower(s) != s {
		return d, ErrDigest
	}
	if _, err := hex.Decode(d[:], []byte(s)); err != nil {
		return d, ErrDigest
	}
	return d, nil
}

// String is the lowercase hex spelling.
func (d Digest) String() string { return hex.EncodeToString(d[:]) }

// PinOf returns the pin of a certificate.
func PinOf(cert *x509.Certificate) Pin { return sha256.Sum256(cert.RawSubjectPublicKeyInfo) }

// ParsePin reads the curl spelling "sha256//BASE64".
func ParsePin(s string) (Pin, error) {
	var p Pin
	raw, ok := strings.CutPrefix(s, "sha256//")
	if !ok {
		return p, fmt.Errorf("%w: pin %q: want sha256//BASE64", ErrConfig, s)
	}
	b, err := base64.StdEncoding.DecodeString(raw)
	if err != nil || len(b) != len(p) {
		return p, fmt.Errorf("%w: pin %q: want 32 bytes of standard base64", ErrConfig, s)
	}
	copy(p[:], b)
	return p, nil
}

// String is the curl spelling, usable with curl --pinnedpubkey.
func (p Pin) String() string { return "sha256//" + base64.StdEncoding.EncodeToString(p[:]) }

// ClientTLS trusts exactly the server key with this pin. Names and certificate authorities are not consulted.
func ClientTLS(pin Pin) *tls.Config {
	return &tls.Config{
		MinVersion: tls.VersionTLS13,
		NextProtos: []string{"h2"},
		// The pin replaces chain verification: VerifyConnection checks the leaf key on every handshake, resumption included.
		InsecureSkipVerify: true, // #nosec G402 -- the server key is pinned in VerifyConnection
		VerifyConnection: func(cs tls.ConnectionState) error {
			if len(cs.PeerCertificates) == 0 {
				return ErrPin
			}
			got := PinOf(cs.PeerCertificates[0])
			if subtle.ConstantTimeCompare(got[:], pin[:]) != 1 {
				return ErrPin
			}
			return nil
		},
	}
}

// ServerTLS serves one certificate over TLS 1.3 with HTTP/2 only.
func ServerTLS(cert *tls.Certificate) *tls.Config {
	return &tls.Config{MinVersion: tls.VersionTLS13, NextProtos: []string{"h2"}, Certificates: []tls.Certificate{*cert}}
}
