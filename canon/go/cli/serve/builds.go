package serve

import (
	"errors"
	"fmt"

	"frostline/api/https"
	"frostline/api/signedmanifest"
)

// ErrBuilds reports a kit that pins no client build, or a pin that is not a sha256.
var ErrBuilds = errors.New("serve: the kit pins no client build")

// LoadBuilds reads the client builds a kit pins: libexec/frostline-client/<target>.sha256, each holding the lowercase hex
// sha256 of that target's front binary (the digest go-pins.sh built twice). A client whose build is not one of these is
// told to update before its request is read. A malformed pin is an error, never skipped, so serve cannot start trusting
// fewer builds than the kit ships without saying so.
func LoadBuilds(kit string) (map[https.Target]https.Digest, error) {
	pins, err := signedmanifest.LoadPins(kit)
	if err != nil {
		return nil, fmt.Errorf("%w: %w", ErrBuilds, err)
	}
	builds := make(map[https.Target]https.Digest, len(pins))
	for t, d := range pins {
		builds[https.Target(t)] = https.Digest(d)
	}
	return builds, nil
}
