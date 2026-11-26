package serve

import (
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"

	"frostline/api/https"
)

// ErrBuilds reports a kit that pins no client build, or a pin that is not a sha256.
var ErrBuilds = errors.New("serve: the kit pins no client build")

// LoadBuilds reads the client builds a kit pins: libexec/frostline-client/<target>.sha256, each holding the lowercase hex
// sha256 of that target's front binary (the digest go-pins.sh built twice). A client whose build is not one of these is
// told to update before its request is read. A malformed pin is an error, never skipped, so serve cannot start trusting
// fewer builds than the kit ships without saying so.
func LoadBuilds(kit string) (map[https.Target]https.Digest, error) {
	dir := filepath.Join(kit, "libexec", "frostline-client")
	entries, err := os.ReadDir(dir)
	if err != nil {
		return nil, fmt.Errorf("%w: %w", ErrBuilds, err)
	}
	builds := make(map[https.Target]https.Digest)
	for _, e := range entries {
		target, ok := strings.CutSuffix(e.Name(), ".sha256")
		if !ok || !e.Type().IsRegular() {
			continue
		}
		data, rerr := os.ReadFile(filepath.Join(dir, e.Name())) // #nosec G304 -- the kit's own pin files
		if rerr != nil {
			return nil, fmt.Errorf("%w: %w", ErrBuilds, rerr)
		}
		digest, derr := https.ParseDigest(strings.TrimSpace(string(data)))
		if derr != nil {
			return nil, fmt.Errorf("%w: %s: %w", ErrBuilds, e.Name(), derr)
		}
		builds[https.Target(target)] = digest
	}
	if len(builds) == 0 {
		return nil, fmt.Errorf("%w in %s", ErrBuilds, dir)
	}
	return builds, nil
}
