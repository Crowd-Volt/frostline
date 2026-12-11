package redact

import (
	"bytes"
	"math/rand/v2"
	"regexp"
	"runtime"
	"testing"
	"time"

	"frostline/domain/redact/redacttest"
)

// The shapes before, frozen here so the floor is checked against something pemKeys does not share: the one before SEC-2514, main's
// linear one, and main Go's run of the old one over what the linear one left (wideKey).
var (
	oldShape    = regexp.MustCompile(`(?s)-----BEGIN(?:[A-Z0-9 _-]+)?PRIVATE KEY-----.*?-----END(?:[A-Z0-9 _-]+)?PRIVATE KEY-----`)
	linearShape = regexp.MustCompile(`-----BEGIN (?:[A-Z0-9]+ ){0,3}PRIVATE KEY-----(?:-{0,4}[^-])*?-----END (?:[A-Z0-9]+ ){0,3}PRIVATE KEY-----`)
	pemPieces   = []string{
		"-----BEGIN PRIVATE KEY-----", "-----END PRIVATE KEY-----", "-----BEGIN RSA PRIVATE KEY-----", "-----END RSA PRIVATE KEY-----",
		"-----END PGP PRIVATE KEY BLOCK-----", "-----BEGINRSA PRIVATE KEY-----", "-----END_X PRIVATE KEY-----",
		"-----ENDPRIVATE KEY-----", "-----BEGIN ----PRIVATE KEY-----", "-----BEGIN A-----", "PRIVATE KEY-----",
		"-----", "--", "-", "\n", " ", "A", "XXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXX", "sec", "MIIBsec9",
	}
)

// SEC-2527: what pemKeys hides is never less than what any PEM shape before hid, on lines made of marker pieces.
func TestPemKeysNeverShowWhatAShapeBeforeHid(t *testing.T) {
	t.Parallel()
	rng := rand.New(rand.NewPCG(2527, 1)) // #nosec G404 -- seeded test lines
	redacted := []byte(Redacted)
	for range 20000 {
		line := make([]byte, 0, 256)
		for range 1 + rng.IntN(12) {
			line = append(line, pemPieces[rng.IntN(len(pemPieces))]...)
		}
		got := string(pemKeys(line))
		linear := linearShape.ReplaceAll(line, redacted)
		for name, before := range map[string][]byte{
			"before SEC-2514": oldShape.ReplaceAll(line, redacted),
			"main":            linear,
			"main Go":         oldShape.ReplaceAll(linear, redacted),
		} {
			if !redacttest.Shows(got, string(before)) {
				t.Fatalf("%s: %q\n got    %q\n before %q", name, line, got, before)
			}
		}
	}
}

// SEC-2527 F1: a few integers a marker. A list of fits for each marker took 500 MB for 8 MiB of these. The 6x bound is for this
// input; dense key spans (BEGIN...END pairs) also grow span slices, measured 7 to 10x, still linear.
func TestPemKeysTakeAFewIntegersAMarker(t *testing.T) {
	data := append([]byte("x -----BEGIN PRIVATE KEY----- "), bytes.Repeat([]byte("-----ENDPRIVATE KEY-----"), (4<<20)/24)...)
	var before, after runtime.MemStats
	runtime.GC()
	runtime.ReadMemStats(&before)
	pemKeys(data)
	runtime.ReadMemStats(&after)
	if took := after.TotalAlloc - before.TotalAlloc; took > 6*uint64(len(data)) {
		t.Errorf("%d MB for %d MB of markers", took>>20, len(data)>>20)
	}
}

// SEC-2527-r3 N6: a cookie's line end is found once a line, not once a cookie. One line of cookie names after a BEGIN took 15 s of CPU
// at 4 MiB and over 124 s at 16 MiB (about 240 s by its growth); linear, 16 MiB takes about 6 s, main Go's slot 11 s. The bound is
// wide so a busy box does not trip it; the quadratic walk is far past it.
func TestPemKeysFindEachCookieLineEndOnce(t *testing.T) { // not parallel: it measures time
	if raceDetector {
		t.Skip("the race detector makes a regular expression ten times slower: the time says nothing")
	}
	data := append([]byte("-----BEGIN PRIVATE KEY-----\n"), bytes.Repeat([]byte("Cookie:"), (16<<20)/7)...)
	started := time.Now() //nolint:forbidigo // a test of how long a call takes
	Scrub(data, nil, false)
	if took := time.Since(started); took > 60*time.Second {
		t.Errorf("%v for %d MiB of cookie names after a BEGIN", took, len(data)>>20)
	}
}
