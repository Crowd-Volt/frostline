package hostfacts

import (
	"bytes"
	"crypto/sha256"
	"crypto/x509"
	"encoding/hex"
	"os"
	"path/filepath"
	"slices"

	"frostline/domain/lifecycle"
	"frostline/internal/statelayout"
	"frostline/ports"
)

// maxRootFile bounds the read of one development root (a certificate is a few KiB; trust_roots.MAX_DEVICE_ROOTS bounds how many).
const maxRootFile = 1 << 20

// TrustedRoots reads the development roots a device trusts on its later launches (`frostline device trust CERT` files each as
// SHA256.der under the device's trust/roots folder; trust_roots.device_roots names it): what `status` lists as trusted_roots,
// where `trust list` listed them. A device named "solo" or "" is the box's single session, whose roots sit in the state folder
// itself. A folder that does not exist has no roots; a file that is no certificate is listed with its error.
func TrustedRoots(state string) func(device string) []lifecycle.TrustedRoot {
	return func(device string) []lifecycle.TrustedRoot {
		base := state
		if device != "" && device != ports.SoloDevice {
			base = statelayout.DeviceRoot(state, device)
		}
		dir := filepath.Join(base, "trust", "roots")
		names, err := filepath.Glob(filepath.Join(dir, "*.der"))
		if err != nil {
			return []lifecycle.TrustedRoot{}
		}
		slices.Sort(names)
		out := []lifecycle.TrustedRoot{}
		for _, name := range names {
			out = append(out, trustedRoot(name))
		}
		return out
	}
}

func trustedRoot(name string) lifecycle.TrustedRoot {
	info, err := os.Lstat(name)
	if err != nil || info.Mode()&os.ModeSymlink != 0 || !info.Mode().IsRegular() || info.Size() > maxRootFile {
		return lifecycle.TrustedRoot{Path: name, Error: "not a certificate file of its own"}
	}
	der, err := os.ReadFile(name) // #nosec G304 -- a file the glob found in the device's own roots folder
	if err != nil {
		return lifecycle.TrustedRoot{Path: name, Error: "unreadable"}
	}
	cert, err := x509.ParseCertificate(der)
	if err != nil {
		return lifecycle.TrustedRoot{Path: name, Error: "not a certificate"}
	}
	sum := sha256.Sum256(der)
	root := lifecycle.TrustedRoot{SHA256: hex.EncodeToString(sum[:]), Path: name, Bytes: len(der)}
	if cert.Subject.CommonName != "" {
		root.SubjectCN = &cert.Subject.CommonName
	}
	self := bytes.Equal(cert.RawIssuer, cert.RawSubject)
	root.SelfIssued = &self
	return root
}
