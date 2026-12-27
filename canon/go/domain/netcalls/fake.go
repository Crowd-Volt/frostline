package netcalls

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"maps"
	"math"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"unicode/utf8"
)

const (
	// FakesMax is how many fakes one start of a device takes in all: the observer counts each by its number (net_calls.m FAKES).
	FakesMax = 1023
	// BodyMax is the largest body of one fake.
	BodyMax = 8 << 20
	// BodiesMax is the largest sum of all of them: the app reads the whole file at each change.
	BodiesMax = 16 << 20
	// DelayMax is the longest delay in seconds. A larger number is most often one meant as milliseconds.
	DelayMax   = 600
	urlMax     = 2000
	headersMax = 64
)

// Fake is one fake as the app's observer reads it from the device's folder (net_calls.m rule_of).
type Fake struct {
	Headers map[string]string `json:"headers,omitempty"`
	URL     string            `json:"url,omitempty"`   // parts with * between them, found anywhere in an address; "": every address
	Regex   string            `json:"regex,omitempty"` // in place of URL
	Method  string            `json:"method,omitempty"`
	Fail    string            `json:"fail,omitempty"`
	Body    []byte            `json:"body,omitempty"`
	Delay   float64           `json:"delay,omitempty"` // seconds
	N       int               `json:"n"`
	Status  int               `json:"status,omitempty"` // 0: the server's own answer, only later (Delay)
	Times   int               `json:"times,omitempty"`  // 0: every time
}

// Book is the file: the fakes in force, the newest last (it wins).
type Book struct {
	Fakes []Fake `json:"fakes"`
	Last  int    `json:"last,omitempty"` // the last number given: a number is never used twice in one device
	Off   bool   `json:"off,omitempty"`  // `net clear`: the app's next start neither fakes nor keeps a record
}

// ReadBook reads the file, which code in the device can have written: anything that is not a book is an empty one.
func ReadBook(raw []byte) Book {
	var book Book
	if json.Unmarshal(raw, &book) != nil {
		return Book{}
	}
	book.Fakes = slices.DeleteFunc(book.Fakes, func(f Fake) bool { return f.N < 1 || f.N > FakesMax })
	for i := range book.Fakes {
		book.Last = max(book.Last, book.Fakes[i].N)
	}
	book.Last = min(max(book.Last, 0), FakesMax)
	return book
}

var (
	errFull  = fmt.Errorf("a device takes %d fakes in all, cleared ones too: take it down and up again", FakesMax)
	errHeavy = fmt.Errorf("the fakes of one device hold at most %d MiB together: clear one first", BodiesMax>>20)
)

// Add puts fake last, under the next number, which it returns.
func (b *Book) Add(fake *Fake) (int, error) {
	size := len(fake.Body)
	for i := range b.Fakes {
		size += len(b.Fakes[i].Body)
	}
	switch {
	case b.Last >= FakesMax:
		return 0, errFull
	case size > BodiesMax:
		return 0, errHeavy
	}
	b.Last++
	b.Off = false
	added := *fake
	added.N = b.Last
	b.Fakes = append(b.Fakes, added)
	return added.N, nil
}

// Clear takes out the fake numbered n, or every one (0), and returns what it took. With none left the app's next start is as if
// nobody had asked.
func (b *Book) Clear(n int) []Fake {
	gone := []Fake{}
	b.Fakes = slices.DeleteFunc(b.Fakes, func(f Fake) bool {
		if n != 0 && f.N != n {
			return false
		}
		gone = append(gone, f)
		return true
	})
	b.Off = len(b.Fakes) == 0
	return gone
}

// Encode is the file's bytes.
func (b *Book) Encode() []byte {
	if b.Fakes == nil {
		b.Fakes = []Fake{}
	}
	raw, _ := json.Marshal(b)
	return raw
}

// Failure is one way a call ends without an answer: the word of --fail and Apple's error (NSURLErrorDomain).
type Failure struct {
	Word, Name, Text string
	also             []string
	Code             int
}

//nolint:gochecknoglobals // a fixed table: net_calls.m failure() has the same words and codes
var failures = []Failure{
	{Word: "offline", Code: -1009, Name: "notConnectedToInternet", Text: "The Internet connection appears to be offline.",
		also: []string{"nointernet", "notconnected", "nonetwork", "network", "disconnected", "airplane", "airplanemode", "internet", "nointernetconnection"}},
	{Word: "timeout", Code: -1001, Name: "timedOut", Text: "The request timed out.", also: []string{"timedout", "slow"}},
	{Word: "lost", Code: -1005, Name: "networkConnectionLost", Text: "The network connection was lost.",
		also: []string{"connectionlost", "reset", "connectionreset", "econnreset", "dropped"}},
	{Word: "refused", Code: -1004, Name: "cannotConnectToHost", Text: "Could not connect to the server.",
		also: []string{"connectionrefused", "econnrefused", "cannotconnect", "unreachable", "down", "serverdown"}},
	{Word: "dns", Code: -1003, Name: "cannotFindHost", Text: "A server with the specified hostname could not be found.",
		also: []string{"nohost", "hostnotfound", "enotfound", "dnslookupfailed"}},
	{Word: "tls", Code: -1200, Name: "secureConnectionFailed", Text: "A TLS error caused the secure connection to fail.",
		also: []string{"ssl", "certificate", "https"}},
}

// FailWords are the words of --fail.
func FailWords() []string {
	words := make([]string, len(failures))
	for i := range failures {
		words[i] = failures[i].Word
	}
	return words
}

var notLetters = regexp.MustCompile(`[^a-z0-9]`)

// FailureOf finds the failure that a caller names: its word, Apple's name or number for it, or another common word.
func FailureOf(said string) (Failure, bool) {
	word := notLetters.ReplaceAllString(strings.ToLower(said), "")
	word = strings.TrimPrefix(strings.TrimPrefix(word, "nsurlerror"), "urlerror")
	for _, f := range failures {
		if word == f.Word || strings.EqualFold(word, f.Name) || word == strconv.Itoa(-f.Code) || slices.Contains(f.also, word) {
			return f, true
		}
	}
	return Failure{}, false
}

// Ask is a fake as a caller asks for it.
type Ask struct {
	Headers map[string]string
	Fail    string
	URL     string // `*` for any text, or re:PATTERN
	Method  string
	Body    []byte
	HasBody bool
	Delay   float64
	Status  int
	Times   int
}

// Fake checks the ask. Its error is a sentence for the caller.
func (a *Ask) Fake() (*Fake, error) {
	fake := &Fake{Method: strings.ToUpper(strings.TrimSpace(a.Method)), Status: a.Status, Delay: a.Delay, Times: a.Times, Body: a.Body}
	if err := fake.address(a.URL); err != nil {
		return nil, err
	}
	if fake.Method == "ANY" || fake.Method == "*" {
		fake.Method = ""
	}
	switch {
	case fake.Method != "" && !regexp.MustCompile(`^[A-Z]{1,20}$`).MatchString(fake.Method):
		return nil, errors.New("method is one word: GET, POST, PUT, PATCH or DELETE")
	case math.IsNaN(a.Delay) || a.Delay < 0:
		return nil, errors.New("delay is in seconds, from 0")
	case a.Delay > DelayMax:
		return nil, fmt.Errorf("delay is in seconds and at most %d: %s is too long (10 is ten seconds)", DelayMax, number(a.Delay))
	case a.Times < 0 || a.Times > math.MaxInt32:
		return nil, errors.New("times is how many calls meet the fake, from 1; without it every call does")
	case a.Status != 0 && (a.Status < 100 || a.Status > 599):
		return nil, errors.New("status is an HTTP status, 100 to 599")
	case len(a.Body) > BodyMax:
		return nil, fmt.Errorf("the body is over %d MiB", BodyMax>>20)
	case a.Fail != "" && (a.Status != 0 || a.HasBody || len(a.Headers) != 0):
		return nil, errors.New("a call that fails has no answer: give fail, or a status and a body")
	}
	if a.Fail != "" {
		failure, ok := FailureOf(a.Fail)
		if !ok {
			return nil, errors.New("fail is one of " + strings.Join(FailWords(), ", "))
		}
		fake.Fail = failure.Word
		return fake, nil
	}
	if a.Status == 0 && (a.HasBody || len(a.Headers) != 0) {
		fake.Status = 200
	}
	if fake.Status == 0 && a.Delay == 0 {
		return nil, errors.New("say what the app gets: a status (500), a body, a failure (" + strings.Join(FailWords(), ", ") + ") or a delay")
	}
	headers, err := headersOf(a.Headers)
	if err != nil {
		return nil, err
	}
	if len(a.Body) != 0 && headers["Content-Type"] == "" {
		headers["Content-Type"] = kindOf(a.Body)
	}
	if len(headers) != 0 {
		fake.Headers = headers
	}
	return fake, nil
}

// address reads what the caller names calls by.
func (f *Fake) address(said string) error {
	said = strings.TrimSpace(said)
	if strings.HasPrefix(said, "{") || strings.HasPrefix(said, "[") { // net fake --json '{...}': --json is the form of the command's own answer
		return errors.New("that is a body, not an address: --body '{\"error\": \"boom\"}' (a script says json: {error: \"boom\"})")
	}
	if len(said) > urlMax || !utf8.ValidString(said) || strings.ContainsAny(said, "\x00\r\n\t ") {
		return fmt.Errorf("url is an address or a part of one, without a space, at most %d bytes", urlMax)
	}
	if pattern, ok := strings.CutPrefix(said, "re:"); ok {
		if pattern == "" {
			return errors.New("re: is followed by a pattern: re:/users/[0-9]+$")
		}
		if _, err := regexp.Compile(pattern); err != nil {
			return errors.New("the pattern behind re: cannot be read (no look-ahead, no back reference): " + err.Error())
		}
		f.Regex = pattern
		return nil
	}
	f.URL = strings.ReplaceAll(said, ".*", "*") // an address holds no ".*": the caller thought of a pattern
	if strings.Trim(f.URL, "*") == "" {
		f.URL = ""
	}
	return nil
}

func headersOf(given map[string]string) (map[string]string, error) {
	if len(given) > headersMax {
		return nil, fmt.Errorf("at most %d headers", headersMax)
	}
	headers := map[string]string{}
	for name, value := range given {
		if name == "" || strings.ContainsAny(name, " :\r\n\x00") || strings.ContainsAny(value, "\r\n\x00") || !utf8.ValidString(name+value) {
			return nil, errors.New("a header is a name and one line of text")
		}
		headers[headerName(name)] = value
	}
	return headers, nil
}

// kindOf is the Content-Type of a body for which the caller named none.
func kindOf(body []byte) string {
	if text := bytes.TrimSpace(body); len(text) != 0 && json.Valid(text) {
		return "application/json"
	}
	for _, kind := range [][2]string{{"\x89PNG\r\n", "image/png"}, {"\xff\xd8\xff", "image/jpeg"}, {"GIF8", "image/gif"}, {"%PDF-", "application/pdf"}, {"<!doctype html", "text/html; charset=utf-8"}, {"<html", "text/html; charset=utf-8"}} {
		if len(body) >= len(kind[0]) && strings.EqualFold(string(body[:len(kind[0])]), kind[0]) {
			return kind[1]
		}
	}
	if utf8.Valid(body) {
		return "text/plain; charset=utf-8"
	}
	return "application/octet-stream"
}

// headerName is a header's name as it is mostly written, so that the caller's content-type is the Content-Type kindOf looks for.
func headerName(name string) string {
	parts := strings.Split(strings.ToLower(name), "-")
	for i, part := range parts {
		if part != "" {
			parts[i] = strings.ToUpper(part[:1]) + part[1:]
		}
	}
	return strings.Join(parts, "-")
}

// Names is the calls that the fake is for, in the caller's words.
func (f *Fake) Names() string {
	to := f.URL
	switch {
	case f.Regex != "":
		to = "re:" + f.Regex
	case to == "":
		to = "every address"
	}
	if f.Method != "" {
		return f.Method + " " + to
	}
	return to
}

// Gives is what such a call gets.
func (f *Fake) Gives() string {
	var text string
	switch failure, ok := FailureOf(f.Fail); {
	case f.Fail != "" && ok:
		text = fmt.Sprintf("fails with %d %s", failure.Code, failure.Name)
	case f.Status != 0:
		text = fmt.Sprintf("status %d, %d bytes", f.Status, len(f.Body))
	default:
		text = "the server's own answer"
	}
	if f.Delay > 0 {
		text += ", after " + number(f.Delay) + " s"
	}
	if f.Times > 0 {
		text += ", " + strconv.Itoa(f.Times) + " times"
	}
	return strings.Replace(text, ", 1 times", ", once", 1)
}

func number(v float64) string { return strconv.FormatFloat(v, 'f', -1, 64) }

// Meets says whether a call would meet the fake, by the observer's rule (net_calls.m names()).
func (f *Fake) Meets(method, url string) bool {
	if f.Method != "" && !strings.EqualFold(f.Method, method) {
		return false
	}
	if f.Regex != "" {
		pattern, err := regexp.Compile("(?i)" + f.Regex)
		return err == nil && pattern.MatchString(url)
	}
	at, low := 0, strings.ToLower(url)
	for part := range strings.SplitSeq(strings.ToLower(f.URL), "*") {
		found := strings.Index(low[at:], part)
		if found < 0 {
			return false
		}
		at += found + len(part)
	}
	return true
}

// AskOf reads the one JSON object that d.net.fake takes. Its error is a sentence that names the member.
func AskOf(raw []byte) (*Ask, error) {
	var given struct {
		URL     *string           `json:"url"`
		Method  *string           `json:"method"`
		Status  *int              `json:"status"`
		Body    *string           `json:"body"`
		Headers map[string]string `json:"headers"`
		Delay   *Seconds          `json:"delay"`
		Fail    *string           `json:"fail"`
		Times   *int              `json:"times"`
		JSON    json.RawMessage   `json:"json"`
	}
	decoder := json.NewDecoder(bytes.NewReader(raw))
	decoder.DisallowUnknownFields()
	if err := decoder.Decode(&given); err != nil {
		var wrong *json.UnmarshalTypeError
		if errors.As(err, &wrong) && wrong.Field != "" {
			kind := map[string]string{"int": "a whole number", "string": "a text"}[wrong.Type.String()]
			if kind == "" {
				kind = "an object of texts"
			}
			return nil, errors.New(wrong.Field + " is " + kind + ", not a " + wrong.Value)
		}
		return nil, errors.New("a fake is one object of url, method, status, json, body, headers, delay, fail and times: " + strings.TrimPrefix(err.Error(), "json: "))
	}
	if _, err := decoder.Token(); !errors.Is(err, io.EOF) {
		return nil, errors.New("a fake is one object")
	}
	ask := &Ask{URL: value(given.URL), Method: value(given.Method), Status: value(given.Status), Headers: given.Headers, Delay: float64(value(given.Delay)),
		Fail: value(given.Fail), Times: value(given.Times)}
	if given.Times != nil && *given.Times == 0 {
		ask.Times = -1
	}
	switch {
	case given.JSON != nil && given.Body != nil:
		return nil, errors.New("give json or body, not both")
	case given.JSON != nil:
		ask.Body, ask.HasBody = given.JSON, true
		if ask.Headers == nil {
			ask.Headers = map[string]string{}
		}
		if !slices.ContainsFunc(slices.Collect(maps.Keys(ask.Headers)), func(k string) bool { return strings.EqualFold(k, "Content-Type") }) {
			ask.Headers["Content-Type"] = "application/json"
		}
	case given.Body != nil:
		ask.Body, ask.HasBody = []byte(*given.Body), true
	}
	return ask, nil
}

func value[T any](p *T) T {
	if p == nil {
		var zero T
		return zero
	}
	return *p
}

// Seconds is a delay: a number of seconds, or a text with its unit ("10s", "500ms").
type Seconds float64

// UnmarshalJSON reads either form.
func (s *Seconds) UnmarshalJSON(raw []byte) error {
	var text string
	if json.Unmarshal(raw, &text) != nil {
		text = string(raw)
	}
	v, err := SecondsOf(text)
	if err != nil {
		return err
	}
	*s = Seconds(v)
	return nil
}

// SecondsOf reads a delay in words.
func SecondsOf(text string) (float64, error) {
	text = strings.TrimSpace(text)
	unit := 1.0
	if rest, ok := strings.CutSuffix(text, "ms"); ok {
		text, unit = rest, 0.001
	} else {
		text = strings.TrimSuffix(text, "s")
	}
	v, err := strconv.ParseFloat(strings.TrimSpace(text), 64)
	if err != nil || math.IsNaN(v) || math.IsInf(v, 0) {
		return 0, errors.New("delay is a number of seconds (10, 0.5), or 500ms")
	}
	return v * unit, nil
}
