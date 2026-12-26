package metrolog

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"regexp"
	"slices"
	"strings"
	"time"
)

// An answer that names an error is believed at once, so an error is named as a phone's own only when it is. The packager's log has two gaps:
// it does not say which phone wrote a row, and it does not say when. Several phones may show one project from one packager, and an error may
// be from long before the script that asks.

// Source is a packager's log as the session of one phone names it.
type Source struct {
	Path   string
	Phones []string // the phones that showed the project from this packager since it started, this one too; "" is the one without a name
	Loaded int64    // where the log ended when this phone last asked for the app's JavaScript
}

// Shared says whether the log may have the rows of another phone.
func (s *Source) Shared() bool { return len(s.Phones) > 1 }

// Several are the phones that share the log, nil for one phone alone.
func (s *Source) Several() []string {
	if !s.Shared() {
		return nil
	}
	return named(s.Phones)
}

// Own is an error that the app of one phone printed, as its own debugger has it. Place asks for its file and line in the project. When is
// zero where nobody knows it.
type Own struct {
	When    time.Time
	Place   func(ctx context.Context) (at, code string)
	Message string
}

// Printed says whether own has the error.
func Printed(own []Own, message string) bool {
	return slices.ContainsFunc(own, func(one Own) bool { return one.Message == message })
}

// PlaceOf is the place of the newest of own that is the error, "" when nobody knows one.
func PlaceOf(ctx context.Context, own []Own, message string) (at, code string) {
	if i := slices.IndexFunc(own, func(one Own) bool { return one.Message == message }); i >= 0 {
		return own[i].Place(ctx)
	}
	return "", ""
}

// Placed gives an error the place that this phone's own app knows for it, when the app printed it. In a log that phones share that one goes before
// the one that the log has: the row may be the other phone's, with the same words from elsewhere in the project.
func (s *Source) Placed(ctx context.Context, one *Error, own func() []Own) {
	if one.At != "" && !s.Shared() {
		return
	}
	if at, code := PlaceOf(ctx, own(), one.Message); at != "" {
		one.At, one.Code = at, code
	}
}

// WhenOf is the time of the newest of own that is the error, zero when nobody knows it.
func WhenOf(own []Own, message string) time.Time {
	if i := slices.IndexFunc(own, func(one Own) bool { return one.Message == message }); i >= 0 {
		return own[i].When
	}
	return time.Time{}
}

// Messages are the messages of a device's own log in the answer of `logs --js`.
func Messages(answer []byte) []string {
	var log struct {
		Lines []struct {
			Message string `json:"message"`
		} `json:"lines"`
	}
	if json.Unmarshal(answer, &log) != nil {
		return nil
	}
	out := make([]string, len(log.Lines))
	for i := range log.Lines {
		out[i] = log.Lines[i].Message
	}
	return out
}

// InLog says whether one of messages is the error, in any of the forms in which it is written.
func InLog(messages []string, message string) bool {
	return slices.ContainsFunc(messages, func(one string) bool { return Short(one) == message })
}

// Mark is where a log ended at one moment, and for how long nobody had written to it then. Late: it is of a later look at the log than At, and
// somebody wrote in between, so what stands before End may also be from after At.
type Mark struct {
	At   time.Time
	End  int64
	Rest time.Duration
	Late bool
}

// MarkOf is the mark of the log at name now; nil without one.
func MarkOf(name string, now time.Time) *Mark {
	info, err := os.Lstat(name)
	if err != nil || !info.Mode().IsRegular() {
		return nil
	}
	return &Mark{At: now, End: info.Size(), Rest: max(0, now.Sub(info.ModTime()))}
}

// Since is the mark of a script that began before the look at the log.
func (m *Mark) Since(began time.Time) *Mark {
	wrote := m.At.Add(-m.Rest)
	return &Mark{At: began, End: m.End, Rest: max(0, began.Sub(wrote)), Late: wrote.After(began)}
}

// Phone is what a phone itself has of an error, asked by the error's message.
type Phone struct {
	Has    func(message string) bool      // anywhere on its screen, or as what its app printed since it was loaded
	Logged func(message string) bool      // in its own log, which goes back to before the app was loaded; nil: nobody looked
	Shows  func(message string) bool      // as what the screen shows now, not only in React Native's line at its foot
	When   func(message string) time.Time // the newest time that its app printed it, zero where nobody knows; nil: nobody ever does
}

// when is the newest time that the phone's app printed an error, zero where nobody knows it.
func (p *Phone) when(message string) time.Time {
	if p.When == nil {
		return time.Time{}
	}
	return p.When(message)
}

// Unsure is an error of a log that need not be why something failed on this phone, and why not.
type Unsure struct {
	Why string `json:"why_unsure"`
	Error

	side bool // of no app of a phone at all
}

// Last is the last JavaScript error of the phone's app since it was loaded, for a script that failed. last is this phone's own, and was
// written after mark (nil: at any time), or the screen still shows it. unsure is there when last is not: an error that may be another
// phone's, or one from before the script.
func (s *Source) Last(mark *Mark, phone Phone) (last *Error, unsure *Unsure, err error) {
	if mark == nil || mark.End <= s.loaded() {
		return s.LastFrom(s.loaded(), phone)
	}
	dated := func(message string) bool { return !phone.when(message).IsZero() }
	after := func(message string) bool { return dated(message) && !phone.when(message).Before(mark.At) }
	has, since := s.mine(phone), phone
	// Both phones may have the same error, and then a row since the mark need not be this one's. One that nobody had before the mark is, also
	// where the phone's clock says otherwise: it may be slowed down or stand still, and the packager writes a row later than the app does.
	since.Has = func(message string) bool { return has(message) && (after(message) || !s.had(mark.End, message)) }
	since.Logged = nil
	last, unsure, err = s.LastFrom(mark.End, since)
	if err != nil || last != nil {
		return last, nil, err
	}
	if unsure != nil && !unsure.side {
		unsure.Why = s.whose(&phone, unsure.Message)
	}
	older, err := s.rows(s.loaded())
	fresh, ferr := s.rows(mark.End)
	if err != nil || ferr != nil {
		return nil, nil, errors.Join(err, ferr)
	}
	older = older[:max(0, len(older)-len(fresh))]
	if now := newest(older, func(message string) bool {
		return has(message) && (phone.Shows(message) || mark.Late && after(message))
	}); now != nil {
		return now, nil, nil
	}
	other := newest(older, has)
	if unsure != nil && (other == nil || !unsure.side && (!has(unsure.Message) || !dated(unsure.Message))) {
		if !unsure.side && has(unsure.Message) {
			unsure.Why = fmt.Sprintf("it was there before this script began too, and nobody knows when this phone had it last: the project's JavaScript log is shared by %d phones (%s), so the newest may be another phone's",
				len(s.Phones), strings.Join(s.Several(), ", "))
		}
		return nil, unsure, nil
	}
	if other == nil {
		return nil, nil, nil
	}
	long := ago(" at least ", mark.Rest)
	if dated(other.Message) {
		long = ago(" ", mark.At.Sub(phone.when(other.Message)))
	} else if mark.Late {
		return nil, &Unsure{Error: *other, Why: "nobody knows whether it was there before this script began, and no page of it covers the app: it need not be why this failed"}, nil
	}
	return nil, &Unsure{Error: *other, Why: "it was there" + long + " before this script began, and no page of it covers the app: it need not be why this failed"}, nil
}

// had says whether any phone had the error before a place of the log, as far as anybody can tell: one that is too long to be read whole may have it.
func (s *Source) had(end int64, message string) bool {
	before, err := readTo(s.Path, 0, end, "")
	return err != nil || before == nil || before.Cut || newest(before.Rows, func(one string) bool { return one == message }) != nil
}

// LastFrom is the last JavaScript error of the phone's app that stands behind a place of the log; unsure is one that may be another phone's.
func (s *Source) LastFrom(from int64, phone Phone) (last *Error, unsure *Unsure, err error) {
	rows, err := s.rows(max(from, s.loaded()))
	if err != nil {
		return nil, nil, err
	}
	if last := newest(rows, s.mine(phone)); last != nil {
		return last, nil, nil
	}
	if other := newest(rows, nil); other != nil {
		return nil, &Unsure{Error: *other, Why: s.whose(&phone, other.Message)}, nil
	}
	return nil, elsewhere(rows), nil
}

// whose is why an error of the log need not be this phone's.
func (s *Source) whose(phone *Phone, message string) string {
	why := "neither this phone's own log nor its screen has this error"
	if phone.Logged != nil && phone.Logged(message) {
		why = "this phone's own log has this error, but maybe only from before its app was loaded"
	}
	whose := "it may be another phone's"
	if brokenRx.MatchString(message) { // Metro says it once, for the first that asks
		why, whose = "Metro could not read this file for one of them", "each one that loads the file has this error"
	}
	return fmt.Sprintf("the project's JavaScript log is shared by %d phones (%s), and %s: %s", len(s.Phones), strings.Join(s.Several(), ", "), why, whose)
}

// elsewhere is the last error that the project wrote where no phone is, nil without one.
func elsewhere(rows []Row) *Unsure {
	who := map[string]string{"λ": "server", "Web": "web page", "Android": "Android app"}
	for _, row := range slices.Backward(rows) {
		if row.side != "" && row.thrown && !saidRx.MatchString(row.Message) {
			return &Unsure{Error: Error{Message: inShort(row.Message), At: row.At, Code: row.Code}, Why: "it is an error of the project's " + who[row.side] + ", not of this phone's app", side: true}
		}
	}
	return nil
}

// loaded is where the rows of this phone's app begin. Of a log that one phone alone writes the log itself says it (rows).
func (s *Source) loaded() int64 {
	if s.Shared() {
		return s.Loaded
	}
	return 0
}

// mine says whether an error is this phone's: each one of a log that it alone writes. The phone's own log goes back to before its app was
// loaded, so an error that it has is this load's only when the packager's log had none like it before.
func (s *Source) mine(phone Phone) func(message string) bool {
	if s.Shared() {
		return func(message string) bool {
			return phone.Has(message) || phone.Logged != nil && phone.Logged(message) && !s.had(s.Loaded, message)
		}
	}
	return func(string) bool { return true }
}

// rows are the rows of the log from a place on; of a log that one phone alone writes, those since the app was loaded.
func (s *Source) rows(from int64) ([]Row, error) {
	read, err := Read(s.Path, from, "")
	if err != nil {
		return nil, err
	}
	if s.Shared() {
		return read.Rows, nil
	}
	return read.Rows[read.loaded:], nil
}

// ago is a time in whole seconds behind words, "" for less than one. The packager's log has no times: of an error that the app does not date
// only the least is known, for how long nobody had written to that log.
func ago(words string, long time.Duration) string {
	if long < time.Second {
		return ""
	}
	return words + long.Truncate(time.Second).String()
}

func named(phones []string) []string {
	out := slices.Clone(phones)
	for i := range out {
		if out[i] == "" {
			out[i] = "the one without a name"
		}
	}
	return out
}

// How an error reads on the screen. React Native's own page of an error (LogBox) covers the app's: "Log 1 of 2", the message, its code and
// its stack; one that is small at the foot of the screen reads "!, the message" beside the message alone. The red page of an app that died
// while it started has "Unhandled JS Exception: the message".
var (
	pageRx     = regexp.MustCompile(`^Log [0-9]+ of [0-9]+$|^Unhandled JS Exception: `)
	kindRx     = regexp.MustCompile(`^(?:\w+ )?\w*(?:Error|Exception|Violation): `)
	pageHeadRx = regexp.MustCompile(`^(?:Unhandled JS Exception: |Uncaught |Possible unhandled promise rejection |\[runtime not ready\]: |\((?:in promise, )?id: [0-9]+\): "?)*`)
)

const (
	footMark    = "!, "     // before the message that is small at the foot of the screen
	noError     = "Unknown" // React Native's word for what was thrown and is no error, as a text: the log alone has it
	labelRunes  = 80        // a label of this length may be cut
	cutRunes    = 12        // and must then have so much of the error's text
	uniqueRunes = 8         // a shorter text could stand on any screen
)

// Page says whether label is of React Native's own page of an error.
func Page(label string) bool { return pageRx.MatchString(label) }

// Bare is an error's text without its kind: "TypeError: x is undefined" is "x is undefined", as the page of an error has it.
func Bare(message string) string { return kindRx.ReplaceAllString(message, "") }

// Labelled says whether a label of the screen is the line with the error's text, or its beginning where the label is cut: the text alone,
// behind the words of the error's page and the kind of the error. A label of the app that has the text in it is none.
func Labelled(label, message string) bool {
	text, line := Bare(message), strings.TrimPrefix(label, footMark)
	if text == "" {
		return false
	}
	if len([]rune(label)) >= labelRunes {
		cut := Bare(pageHeadRx.ReplaceAllString(line, ""))
		if len([]rune(cut)) >= cutRunes && strings.HasPrefix(text, cut) {
			return true
		}
	}
	return Bare(Short(line)) == text
}

// names is Labelled, and of a thrown text React Native's own word for it.
func names(label, message string) bool {
	return Labelled(label, message) || label == footMark+noError && !kindRx.MatchString(message)
}

// Tells says whether the screen shows that this phone has the error. React Native's page of an error and its line at the foot do. The words alone
// may be the app's own ("Something went wrong"), so they count only where the app could not be asked what it printed (own is nil).
func Tells(labels []string, message string, own func() []Own) bool {
	there, _ := OnScreen(labels, message)
	return there && (slices.ContainsFunc(labels, func(label string) bool {
		return Page(label) || strings.HasPrefix(label, footMark) && names(label, message)
	}) || own() == nil)
}

// OnScreen says whether labels have the error's text at all, and whether it is what the screen shows: small at the foot of the app's own
// page it is not.
func OnScreen(labels []string, message string) (there, shown bool) {
	page, foot := false, false
	for _, label := range labels {
		page = page || Page(label)
		if names(label, message) {
			there, foot = true, foot || strings.HasPrefix(label, footMark)
		}
	}
	there = there && (page || foot || len([]rune(Bare(message))) >= uniqueRunes)
	return there, there && (page || !foot)
}
