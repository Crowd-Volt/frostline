package report

import (
	"archive/tar"
	"bytes"
	"compress/gzip"
	"errors"
	"fmt"
	"path"
	"sort"
	"strings"
	"time"

	"frostline/domain/redact"
)

// Limits of what a bundle holds, as the Python bundle had them.
const (
	// LogTailLines and LogMaxBytes bound every text log: its last lines, read from its last bytes.
	LogTailLines = 2000
	LogMaxBytes  = 2 << 20
	// ShotsBytes is the most the screenshots of a bundle weigh together.
	ShotsBytes = 4 << 20
	// IPSMax and IPSBytes bound the crash reports a bundle carries.
	IPSMax   = 12
	IPSBytes = 4 << 20
	// DefaultMaxMB is the bundle's size cap when none is given.
	DefaultMaxMB = 25.0
	// HardMaxMB is the most a caller may raise the cap to: the bundle is built in memory.
	HardMaxMB = 256.0
)

// PartsMax is the most text a bundle collects before it refuses to go on: the bundle is built in memory, and a file's name says
// nothing of how much of it a caller can make the scrubber chew.
const PartsMax = 256 << 20

// ErrTooMuch is a bundle that holds more than PartsMax.
var ErrTooMuch = errors.New("bundle is too large")

// ErrAudit is a bundle that still holds a secret value or an internal name after scrubbing.
var ErrAudit = errors.New("audit")

// Bundle collects the pieces of one bundle.
type Bundle struct {
	secrets [][]byte
	parts   map[string][]byte
	raw     map[string]bool // the parts added as they are (pictures), which the audit leaves alone
	order   []string
	total   int
}

// New starts a bundle that scrubs known secret values besides the shapes.
func New(secrets [][]byte) *Bundle {
	return &Bundle{secrets: secrets, parts: map[string][]byte{}, raw: map[string]bool{}}
}

// Text adds a file of text under name (relative to the bundle's folder), scrubbed whatever its name says. Once the bundle holds
// PartsMax it takes nothing more, and packing it fails.
func (b *Bundle) Text(name string, raw []byte) {
	if b.total > PartsMax {
		return
	}
	b.put(name, b.scrub(raw))
}

// Scrubbed is raw as the bundle's scrubber leaves it.
func (b *Bundle) Scrubbed(raw []byte) []byte { return b.scrub(raw) }

// Raw adds a file as it is (a picture).
func (b *Bundle) Raw(name string, data []byte) {
	if b.total > PartsMax {
		return
	}
	b.put(name, data)
	b.raw[name] = true
}

// Has says a file of that name is in the bundle.
func (b *Bundle) Has(name string) bool { _, ok := b.parts[name]; return ok }

func (b *Bundle) put(name string, data []byte) {
	if _, ok := b.parts[name]; !ok {
		b.order = append(b.order, name)
	}
	b.total += len(data) - len(b.parts[name])
	b.parts[name] = data
}

// scrub is the scrubber of a whole file: known values, shapes, e-mail and public addresses, and the internal names. It runs again
// while something changes (a few times at most), so the audit that follows finds what only a second pass would have hidden.
func (b *Bundle) scrub(raw []byte) []byte {
	out := raw
	for range 4 {
		next := redact.Scrub(out, b.secrets, true)
		if bytes.Equal(next, out) {
			return out
		}
		out = next
	}
	return out
}

// Audit counts the files that would still change under the scrubber, or whose name is an internal one, with the first paths.
type Audit struct {
	Paths []string
	Files int
}

// Audit runs the scrubber over every file again (running it again would change a file that still holds something).
func (b *Bundle) Audit() Audit {
	var a Audit
	for _, name := range b.order {
		if strings.Contains(strings.ToLower(name), "demoapp-launch") {
			a.add(name)
			continue
		}
		if b.raw[name] {
			continue
		}
		if !bytes.Equal(redact.Scrub(b.parts[name], b.secrets, true), b.parts[name]) {
			a.add(name)
		}
	}
	return a
}

func (a *Audit) add(name string) {
	a.Files++
	if len(a.Paths) < 50 {
		a.Paths = append(a.Paths, name)
	}
}

// Files is how many files the bundle holds.
func (b *Bundle) Files() int { return len(b.order) }

// Pack audits the bundle and packs it as a gzipped tar whose one folder is root. A bundle that fails its audit is refused. now is
// the modification time of every member.
func (b *Bundle) Pack(root string, now time.Time) ([]byte, error) {
	if b.total > PartsMax {
		return nil, fmt.Errorf("%w: it holds more than %d MB of text; reduce with fewer logs", ErrTooMuch, PartsMax>>20)
	}
	if a := b.Audit(); a.Files != 0 {
		first := a.Paths[:min(5, len(a.Paths))]
		return nil, fmt.Errorf("%w: audit found %d file(s) with secret values/shapes: %s", ErrAudit, a.Files, strings.Join(first, ", "))
	}
	names := sortedNames(b.order)
	var out bytes.Buffer
	zw := gzip.NewWriter(&out)
	tw := tar.NewWriter(zw)
	write := func(h *tar.Header, data []byte) error {
		h.ModTime = now
		h.Format = tar.FormatPAX
		if err := tw.WriteHeader(h); err != nil {
			return fmt.Errorf("pack %s: %w", h.Name, err)
		}
		if _, err := tw.Write(data); err != nil {
			return fmt.Errorf("pack %s: %w", h.Name, err)
		}
		return nil
	}
	dirs := map[string]bool{}
	if err := write(&tar.Header{Name: root + "/", Typeflag: tar.TypeDir, Mode: 0o755}, nil); err != nil {
		return nil, err
	}
	dirs[root] = true
	for _, name := range names {
		for dir := path.Dir(name); dir != "."; dir = path.Dir(dir) {
			full := root + "/" + dir
			if dirs[full] {
				break
			}
			dirs[full] = true
			if err := write(&tar.Header{Name: full + "/", Typeflag: tar.TypeDir, Mode: 0o755}, nil); err != nil {
				return nil, err
			}
		}
		data := b.parts[name]
		if err := write(&tar.Header{Name: root + "/" + name, Typeflag: tar.TypeReg, Mode: 0o644, Size: int64(len(data))}, data); err != nil {
			return nil, err
		}
	}
	if err := errors.Join(tw.Close(), zw.Close()); err != nil {
		return nil, fmt.Errorf("pack bundle: %w", err)
	}
	return out.Bytes(), nil
}

func sortedNames(in []string) []string {
	out := append([]string(nil), in...)
	sort.Strings(out)
	return out
}
