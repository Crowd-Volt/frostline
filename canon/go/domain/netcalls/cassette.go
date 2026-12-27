package netcalls

import (
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"maps"
	"regexp"
	"slices"
	"strings"
	"time"
	"unicode/utf8"
)

const (
	// CassetteFormat identifies a recorded HTTP snapshot that `net replay` loads back into the device.
	CassetteFormat = "frostline.cassette/1"
	// MatchExact matches the full URL including its query string.
	MatchExact = "exact"
	// MatchPath matches scheme, host and path while ignoring query strings.
	MatchPath = "path"
	// CassetteMaxBytes caps the JSON file `net replay` reads from a caller.
	CassetteMaxBytes = BodiesMax + (4 << 20)
)

// Cassette is a portable, deterministic snapshot of HTTP responses captured from an app.
type Cassette struct {
	Format     string  `json:"format"`
	RecordedAt string  `json:"recorded_at"`
	Match      string  `json:"match"`
	Entries    []Entry `json:"entries"`
}

// Entry is one recorded HTTP response inside a Cassette.
type Entry struct {
	Headers map[string]string `json:"headers,omitempty"`
	Method  string            `json:"method"`
	URL     string            `json:"url"`
	Body    string            `json:"body,omitempty"`
	BodyB64 string            `json:"body_b64,omitempty"`
	Status  int               `json:"status"`
}

// RecordOptions controls which captured calls go into a Cassette.
type RecordOptions struct {
	URL              string
	Match            string
	IncludeMutations bool
	IncludeErrors    bool
}

// RecordSummary reports what BuildCassette kept and skipped.
type RecordSummary struct {
	Match             string
	Recorded          int
	SkippedIncomplete int
	SkippedError      int
	SkippedMutation   int
	SkippedFiltered   int
	SkippedTruncated  int
	SkippedLimit      int
	Replaced          int
	BodyBytes         int
}

// ReplayOptions controls how ApplyCassette loads entries into a Book.
type ReplayOptions struct {
	Match  string
	Strict bool
	Keep   bool
}

// ReplaySummary reports what ApplyCassette installed into a Book.
type ReplaySummary struct {
	Match   string
	IDs     []int
	Loaded  int
	Cleared int
	Strict  bool
}

// NormalizeMatch checks a match mode name ("", "exact", or "path").
func NormalizeMatch(raw string) (string, error) {
	switch strings.ToLower(strings.TrimSpace(raw)) {
	case "", MatchExact:
		return MatchExact, nil
	case MatchPath:
		return MatchPath, nil
	default:
		return "", errors.New("match must be exact or path")
	}
}

func isSafeMethod(method string) bool {
	switch strings.ToUpper(strings.TrimSpace(method)) {
	case "GET", "HEAD", "OPTIONS":
		return true
	default:
		return false
	}
}

// transportHeaders are dropped from recorded responses so NSURLProtocol serves the decoded body cleanly.
//
//nolint:gochecknoglobals // fixed list
var transportHeaders = []string{
	"content-length", "transfer-encoding", "content-encoding", "connection", "keep-alive",
	"date", "set-cookie", "authorization", "proxy-authenticate", "www-authenticate",
}

func sanitizeResponseHeaders(headers map[string]string, veil *Veil) map[string]string {
	if len(headers) == 0 {
		return nil
	}
	out := map[string]string{}
	for name, value := range headers {
		trimmed := strings.TrimSpace(name)
		if trimmed == "" {
			continue
		}
		lower := strings.ToLower(trimmed)
		if slices.Contains(transportHeaders, lower) || veil.secret(trimmed) {
			continue
		}
		out[trimmed] = printable(value)
	}
	if len(out) == 0 {
		return nil
	}
	return out
}

func stripQueryAndFragment(rawURL string) string {
	if cut := strings.IndexAny(rawURL, "?#"); cut >= 0 {
		return rawURL[:cut]
	}
	return rawURL
}

func entryKey(method, rawURL, match string) string {
	keyURL := rawURL
	if match == MatchPath {
		keyURL = stripQueryAndFragment(rawURL)
	}
	return strings.ToUpper(strings.TrimSpace(method)) + " " + strings.ToLower(keyURL)
}

func regexForEntry(rawURL, match string) string {
	if match == MatchPath {
		base := stripQueryAndFragment(rawURL)
		return "^" + regexp.QuoteMeta(base) + `(?:[?#].*)?$`
	}
	return "^" + regexp.QuoteMeta(rawURL) + "$"
}

// BuildCassette turns captured full calls into a deterministic, deduplicated Cassette.
func BuildCassette(calls []Full, opts RecordOptions, now time.Time) (*Cassette, RecordSummary, error) {
	match, err := NormalizeMatch(opts.Match)
	if err != nil {
		return nil, RecordSummary{}, err
	}
	filter := &Fake{}
	if strings.TrimSpace(opts.URL) != "" {
		f, ferr := (&Ask{URL: opts.URL, Status: 200}).Fake()
		if ferr != nil {
			return nil, RecordSummary{}, fmt.Errorf("--url: %w", ferr)
		}
		filter = f
	}
	summary := RecordSummary{Match: match}
	veil := NewVeil(nil)
	byKey := map[string]int{}
	entries := []Entry{}
	sizes := []int{}
	totalBytes := 0
	maxEntries := FakesMax - 1 // leave room for a --strict catch-all rule at replay time

	for i := range calls {
		call := &calls[i]
		if !call.Done || call.URL == "" {
			summary.SkippedIncomplete++
			continue
		}
		if call.Error != nil || call.Status < 100 || call.Status > 599 {
			summary.SkippedError++
			continue
		}
		if call.Status >= 400 && !opts.IncludeErrors {
			summary.SkippedError++
			continue
		}
		method := strings.ToUpper(strings.TrimSpace(call.Method))
		if method == "" {
			method = "GET"
		}
		if !opts.IncludeMutations && !isSafeMethod(method) {
			summary.SkippedMutation++
			continue
		}
		if !filter.Meets(method, call.URL) {
			summary.SkippedFiltered++
			continue
		}
		if call.BodyCut || call.BodiesDropped {
			summary.SkippedTruncated++
			continue
		}
		if len(call.Body) > BodyMax {
			summary.SkippedLimit++
			continue
		}
		e := Entry{
			Method:  method,
			URL:     call.URL,
			Status:  int(call.Status),
			Headers: sanitizeResponseHeaders(call.Got, veil),
		}
		if len(call.Body) > 0 {
			if utf8.Valid(call.Body) && !strings.ContainsRune(string(call.Body), '\x00') {
				e.Body = string(call.Body)
			} else {
				e.BodyB64 = base64.StdEncoding.EncodeToString(call.Body)
			}
		}
		key := entryKey(method, call.URL, match)
		if existing, dup := byKey[key]; dup {
			nextTotal := totalBytes - sizes[existing] + len(call.Body)
			if nextTotal > BodiesMax {
				summary.SkippedLimit++
				continue
			}
			totalBytes = nextTotal
			entries[existing] = e
			sizes[existing] = len(call.Body)
			summary.Replaced++
			continue
		}
		if len(entries) >= maxEntries || totalBytes+len(call.Body) > BodiesMax {
			summary.SkippedLimit++
			continue
		}
		byKey[key] = len(entries)
		entries = append(entries, e)
		sizes = append(sizes, len(call.Body))
		totalBytes += len(call.Body)
	}
	summary.Recorded = len(entries)
	summary.BodyBytes = totalBytes
	return &Cassette{
		Format:     CassetteFormat,
		RecordedAt: now.UTC().Format(time.RFC3339),
		Match:      match,
		Entries:    entries,
	}, summary, nil
}

// Encode renders the cassette as human-readable JSON.
func (c *Cassette) Encode() ([]byte, error) {
	if c.Entries == nil {
		c.Entries = []Entry{}
	}
	raw, err := json.MarshalIndent(c, "", "  ")
	if err != nil {
		return nil, fmt.Errorf("encode cassette: %w", err)
	}
	return append(raw, '\n'), nil
}

// ParseCassette validates a cassette JSON document.
func ParseCassette(raw []byte) (*Cassette, error) {
	if len(raw) == 0 {
		return nil, errors.New("cassette file is empty")
	}
	if len(raw) > CassetteMaxBytes {
		return nil, fmt.Errorf("cassette file exceeds %d MiB", CassetteMaxBytes>>20)
	}
	var c Cassette
	if err := json.Unmarshal(raw, &c); err != nil {
		return nil, fmt.Errorf("cassette JSON is not valid: %w", err)
	}
	if c.Format != CassetteFormat {
		return nil, fmt.Errorf("unsupported cassette format %q (expected %s)", c.Format, CassetteFormat)
	}
	match, err := NormalizeMatch(c.Match)
	if err != nil {
		return nil, err
	}
	c.Match = match
	if len(c.Entries) == 0 {
		return nil, errors.New("cassette has no recorded entries")
	}
	for i := range c.Entries {
		e := &c.Entries[i]
		if strings.TrimSpace(e.URL) == "" || !strings.Contains(e.URL, "://") {
			return nil, fmt.Errorf("entry %d has an invalid url", i+1)
		}
		if e.Status < 100 || e.Status > 599 {
			return nil, fmt.Errorf("entry %d status must be 100 to 599", i+1)
		}
		if e.Body != "" && e.BodyB64 != "" {
			return nil, fmt.Errorf("entry %d sets both body and body_b64", i+1)
		}
		if e.BodyB64 != "" {
			if _, berr := base64.StdEncoding.DecodeString(e.BodyB64); berr != nil {
				return nil, fmt.Errorf("entry %d has invalid base64 in body_b64: %w", i+1, berr)
			}
		}
	}
	return &c, nil
}

// rawBody returns the decoded response bytes of an Entry.
func (e *Entry) rawBody() ([]byte, error) {
	if e.BodyB64 != "" {
		return base64.StdEncoding.DecodeString(e.BodyB64)
	}
	if e.Body != "" {
		return []byte(e.Body), nil
	}
	return nil, nil
}

// ApplyCassette installs every entry of c into book as deterministic fakes.
func ApplyCassette(book *Book, c *Cassette, opts ReplayOptions) (ReplaySummary, error) {
	match := c.Match
	if strings.TrimSpace(opts.Match) != "" {
		var err error
		if match, err = NormalizeMatch(opts.Match); err != nil {
			return ReplaySummary{}, err
		}
	}
	// Stage into a copy first so a limit failure never leaves the caller's book half-applied.
	next := *book
	next.Fakes = slices.Clone(book.Fakes)
	cleared := 0
	if !opts.Keep {
		cleared = len(next.Clear(0))
	}
	ids := make([]int, 0, len(c.Entries)+1)
	if opts.Strict {
		// Added first so it has the lowest priority (net_calls.m evaluates newest last).
		id, err := next.Add(&Fake{Fail: "offline"})
		if err != nil {
			return ReplaySummary{}, err
		}
		ids = append(ids, id)
	}
	for i := range c.Entries {
		e := &c.Entries[i]
		body, err := e.rawBody()
		if err != nil {
			return ReplaySummary{}, fmt.Errorf("entry %d body: %w", i+1, err)
		}
		method := strings.ToUpper(strings.TrimSpace(e.Method))
		if method == "" {
			method = "GET"
		}
		fake := &Fake{
			Regex:  regexForEntry(e.URL, match),
			Method: method,
			Status: e.Status,
			Body:   body,
		}
		if len(e.Headers) > 0 {
			fake.Headers = maps.Clone(e.Headers)
		}
		id, err := next.Add(fake)
		if err != nil {
			return ReplaySummary{}, err
		}
		ids = append(ids, id)
	}
	*book = next
	return ReplaySummary{
		Match:   match,
		IDs:     ids,
		Loaded:  len(c.Entries),
		Cleared: cleared,
		Strict:  opts.Strict,
	}, nil
}
