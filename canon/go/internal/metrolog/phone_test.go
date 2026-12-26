package metrolog

import (
	"context"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"
)

const (
	appLoads = "iOS Bundled 30ms index.ts (1 module)\n"
	errOfA   = " ERROR  [TypeError: on phone a] \n"
	errOfB   = " ERROR  [TypeError: on phone b] \n\nCall Stack\n  go (src/b.ts:4:2)\n"
)

func written2(t *testing.T, text string) string {
	t.Helper()
	name := filepath.Join(t.TempDir(), "metro.log")
	if err := os.WriteFile(name, []byte(text), 0o600); err != nil {
		t.Fatal(err)
	}
	return name
}

// phoneWith is a phone that itself has the errors own, of which its screen shows those of shown.
func phoneWith(own, shown string) Phone {
	return Phone{Has: func(message string) bool { return own != "" && strings.Contains(own, message) },
		Shows: func(message string) bool { return shown != "" && strings.Contains(shown, message) }}
}

func said(last *Error, unsure *Unsure) (message, at, why string) {
	switch {
	case last != nil:
		return last.Message, last.At, ""
	case unsure != nil:
		return unsure.Message, unsure.At, unsure.Why
	}
	return "", "", ""
}

// Two phones that show one project write into one log. An error is a phone's own only when the phone has it too; the other phone's load of
// the app takes none away, and its place is not lent to the next one.
func TestAnErrorOfALogThatPhonesShare(t *testing.T) {
	const twice = appLoads + appLoads
	for name, c := range map[string]struct {
		log, own, message, at, why string
		loaded                     int
	}{
		"the other phone's":              {twice + errOfB, "", "TypeError: on phone b", "src/b.ts:4", "shared by 2 phones (a, the one without a name)", 0},
		"its own before the other's":     {twice + errOfA + errOfB, "TypeError: on phone a", "TypeError: on phone a", "", "", 0},
		"its own, then the other loads":  {appLoads + errOfA + appLoads, "TypeError: on phone a", "TypeError: on phone a", "", "", 0},
		"its own from before its load":   {appLoads + errOfA + appLoads, "TypeError: on phone a", "", "", "", len(appLoads + errOfA)},
		"the same error on both of them": {twice + errOfB + errOfB, "TypeError: on phone b", "TypeError: on phone b", "src/b.ts:4", "", 0},
		"no error at all":                {twice + " LOG  calm\n", "", "", "", "", 0},
	} {
		source := &Source{Path: written2(t, c.log), Phones: []string{"a", ""}, Loaded: int64(c.loaded)}
		last, unsure, err := source.LastFrom(0, phoneWith(c.own, ""))
		message, at, why := said(last, unsure)
		if err != nil || message != c.message || at != c.at || !strings.Contains(why, c.why) || (why == "") != (c.why == "") {
			t.Errorf("%s: %q at %q, %q, %v", name, message, at, why, err)
		}
	}
	alone := &Source{Path: written2(t, appLoads+errOfA+appLoads+errOfB), Phones: []string{"a"}, Loaded: 5}
	never := Phone{Has: func(string) bool { t.Error("asked the only phone"); return false }}
	if last, unsure, err := alone.LastFrom(0, never); err != nil || unsure != nil || last == nil || last.At != "src/b.ts:4" || alone.Several() != nil {
		t.Errorf("one phone alone: %v, %v, %v", last, unsure, err)
	}
	if _, _, err := (&Source{Path: alone.Path + ".gone"}).LastFrom(0, never); err == nil {
		t.Error("a log that is gone")
	}
}

// An error from before a script began is why it failed only while the screen shows it.
func TestAnErrorFromBeforeTheScript(t *testing.T) {
	const was = appLoads + errOfA + " LOG  mended\n"
	began := time.Date(2026, 12, 26, 6, 0, 0, 0, time.UTC)
	mark := func(rest time.Duration) *Mark { return &Mark{At: began, End: int64(len(was)), Rest: rest} }
	both := []string{"a", "b"}
	for name, c := range map[string]struct {
		mark                          *Mark
		log, shown, own, message, why string
		phones                        []string
		printed                       time.Duration // before the script began; 0: nobody knows
	}{
		"nobody marked it":             {nil, was, "", "", "TypeError: on phone a", "", nil, 0},
		"long before":                  {mark(100500 * time.Millisecond), was, "", "", "TypeError: on phone a", "it was there at least 1m40s before this script began", nil, 0},
		"a moment before":              {mark(300 * time.Millisecond), was, "", "", "TypeError: on phone a", "it was there before this script began", nil, 0},
		"the screen still shows it":    {mark(time.Minute), was, "TypeError: on phone a", "", "TypeError: on phone a", "", nil, 0},
		"another one since":            {mark(time.Minute), was + errOfB, "TypeError: on phone a", "", "TypeError: on phone b", "", nil, 0},
		"the app was loaded since":     {mark(time.Minute), was + appLoads, "", "", "", "", nil, 0},
		"of a phone that shares":       {mark(time.Minute), was, "", "TypeError: on phone a", "TypeError: on phone a", "at least 1m0s before", both, 0},
		"of the other phone":           {mark(time.Minute), was, "", "", "", "", both, 0},
		"shown by one of two phones":   {mark(time.Minute), was + errOfB, "TypeError: on phone a", "TypeError: on phone a", "TypeError: on phone a", "", both, 0},
		"the other's since, own older": {mark(time.Minute), was + errOfB, "", "TypeError: on phone a", "TypeError: on phone b", "shared by 2 phones (a, b)", both, 0},
		// both phones have the same error: this one before the script, the other one since
		"the same on the other since":     {mark(time.Second), was + errOfA, "", "TypeError: on phone a", "TypeError: on phone a", "it was there 1m40s before this script began, and no page", both, 100500 * time.Millisecond},
		"the same, and nobody knows when": {mark(time.Second), was + errOfA, "", "TypeError: on phone a", "TypeError: on phone a", "too, and nobody knows when this phone had it last: the project's JavaScript log is shared by 2 phones (a, b), so", both, 0},
		"not dated, and it was not there": {mark(time.Second), was + errOfB, "", "TypeError: on phone b", "TypeError: on phone b", "", both, 0},
		"the same on both since":          {mark(time.Second), was + errOfA + errOfA, "", "TypeError: on phone a", "TypeError: on phone a", "", both, -time.Second},
		"the same, and its page is open":  {mark(time.Second), was + errOfA, "TypeError: on phone a", "TypeError: on phone a", "TypeError: on phone a", "", both, time.Minute},
		"dated, of the only phone":        {mark(time.Second), was, "", "", "TypeError: on phone a", "it was there 1m0s before", nil, time.Minute},
	} {
		source := &Source{Path: written2(t, c.log), Phones: c.phones}
		phone := phoneWith(c.own, c.shown)
		phone.When = func(string) time.Time {
			if c.printed == 0 {
				return time.Time{}
			}
			return began.Add(-c.printed)
		}
		last, unsure, err := source.Last(c.mark, phone)
		message, _, why := said(last, unsure)
		if err != nil || message != c.message || !strings.Contains(why, c.why) || (why == "") != (c.why == "") {
			t.Errorf("%s: %q, %q, %v", name, message, why, err)
		}
	}
}

// Of its own errors from before the script the last one is told, not the one that the other phone has had since.
func TestTheLastOfItsOwnFromBefore(t *testing.T) {
	const was = appLoads + errOfB + " LOG  calm\n" + errOfA
	source := &Source{Path: written2(t, was+errOfB), Phones: []string{"a", "b"}}
	began := time.Now()
	phone := phoneWith("TypeError: on phone a, TypeError: on phone b", "")
	phone.When = func(string) time.Time { return began.Add(-time.Minute) }
	last, unsure, err := source.Last(&Mark{At: began, End: int64(len(was))}, phone)
	if message, _, why := said(last, unsure); err != nil || message != "TypeError: on phone a" || !strings.HasPrefix(why, "it was there 1m0s before") {
		t.Errorf("%q, %q, %v", message, why, err)
	}
}

// A log that is longer than what is read of it may have had any error before.
func TestAnErrorBehindALongLog(t *testing.T) {
	was := appLoads + errOfA + strings.Repeat(" LOG  "+strings.Repeat("x", 1000)+"\n", window/1000)
	source := &Source{Path: written2(t, was+errOfA), Phones: []string{"a", "b"}}
	last, unsure, err := source.Last(&Mark{At: time.Now(), End: int64(len(was))}, phoneWith("TypeError: on phone a", ""))
	if message, _, why := said(last, unsure); err != nil || message != "TypeError: on phone a" || !strings.Contains(why, "nobody knows when") {
		t.Errorf("%q, %q, %v", message, why, err)
	}
}

func TestTheMarkOfALog(t *testing.T) {
	name := written2(t, "12345")
	info, err := os.Stat(name)
	if err != nil {
		t.Fatal(err)
	}
	if mark := MarkOf(name, info.ModTime().Add(3*time.Second)); mark == nil || mark.End != 5 || mark.Rest != 3*time.Second || !mark.At.Equal(info.ModTime().Add(3*time.Second)) {
		t.Errorf("%v", mark)
	}
	if mark := MarkOf(name, info.ModTime().Add(-time.Second)); mark == nil || mark.Rest != 0 {
		t.Errorf("a clock that went back: %v", mark)
	}
	for _, none := range []string{"", name + ".gone", filepath.Dir(name)} {
		if mark := MarkOf(none, time.Now()); mark != nil {
			t.Errorf("%q: %v", none, mark)
		}
	}
}

// Whether the screen has an error's text, and whether it is what the screen shows.
func TestAnErrorOnTheScreen(t *testing.T) {
	const message = "TypeError: Network request failed"
	for labels, want := range map[string][2]bool{
		"Aloe|Network request failed":                             {true, true}, // the page of a router, or the app's own
		"Aloe|Not loaded: Network request failed":                 {false, false},
		"Aloe|!|!, Network request failed|Network request failed": {true, false},
		"Log 1 of 1|!, Network request failed":                    {true, true},
		"Unhandled JS Exception: " + message + "|Aloe":            {true, true},
		"Aloe": {false, false}, "": {false, false},
	} {
		if there, shown := OnScreen(strings.Split(labels, "|"), message); there != want[0] || shown != want[1] {
			t.Errorf("%s: %t, %t", labels, there, shown)
		}
	}
	for labels, want := range map[string][2]bool{ // what was thrown is a text: its page has another word for it (Expo 58)
		"Log 1 of 1|Aloe|Uncaught Error|Unknown|!|!, Unknown|Unknown": {true, true}, "Aloe|!|!, Unknown|Unknown": {true, false}, "Log 1 of 1|Unknown|!, x is undefined": {false, false},
	} {
		if there, shown := OnScreen(strings.Split(labels, "|"), "no water left"); there != want[0] || shown != want[1] {
			t.Errorf("%s: %t, %t", labels, there, shown)
		}
		if there, _ := OnScreen(strings.Split(labels, "|"), message); there {
			t.Errorf("%s has an error with a name", labels)
		}
	}
	for labels, want := range map[string]bool{"Aloe|no": false, "Aloe|!, no|no": true, "Log 1 of 2|no": true} { // a short text stands on many screens
		if there, _ := OnScreen(strings.Split(labels, "|"), "Error: no"); there != want {
			t.Errorf("%s: %t", labels, there)
		}
	}
}

// React Native's own page and its line at the foot say that this phone has an error; the words alone only where the app cannot be asked.
func TestTheScreenTellsOfAnError(t *testing.T) {
	const message = "TypeError: Network request failed"
	for labels, want := range map[string][2]bool{ // the app answers, the app cannot be asked
		"Aloe|Network request failed":              {false, true},
		"Aloe|!, Network request failed":           {true, true},
		"Log 1 of 1|Aloe|Network request failed":   {true, true},
		"Aloe|!, no water|Network request failed":  {false, true},
		"Log 1 of 1|!, no water|Aloe|Other plants": {false, false},
	} {
		for i, own := range [][]Own{{}, nil} {
			if got := Tells(strings.Split(labels, "|"), message, func() []Own { return own }); got != want[i] {
				t.Errorf("%s, asked %t: %t", labels, own != nil, got)
			}
		}
	}
}

func TestWhatThePhoneItselfHas(t *testing.T) {
	const message = "TypeError: Network request failed"
	const lines = `{"ok":true,"lines":[{"level":"error","message":"[runtime not ready]: ` + message + `"},{"level":"warn"}]}`
	if got := Messages([]byte(lines)); !InLog(got, message) || InLog(got, "TypeError: Network") || len(got) != 2 || Messages([]byte("x")) != nil {
		t.Errorf("%q", got)
	}
	place := func(at string) func(context.Context) (string, string) {
		return func(context.Context) (string, string) { return at, "go();" }
	}
	newest := time.Unix(1, 0)
	own := []Own{{Message: "TypeError: x", Place: place("a.ts:1")}, {When: newest, Message: message, Place: place("b.ts:2")}, {When: newest.Add(-1), Message: message, Place: place("c.ts:3")}}
	if WhenOf(own, message) != newest || !WhenOf(own, "TypeError: x").IsZero() || !WhenOf(own, "TypeError").IsZero() {
		t.Error("the time of the newest")
	}
	if at, code := PlaceOf(t.Context(), own, message); at != "b.ts:2" || code != "go();" || !Printed(own, message) {
		t.Errorf("%s %s", at, code)
	}
	if at, _ := PlaceOf(t.Context(), own, "TypeError"); at != "" || Printed(own, "TypeError") {
		t.Errorf("another error: %s", at)
	}
	if !Rejection("Error: Uncaught (in promise, id: 0): \"no\"\nmore") || Rejection("TypeError: x") || !slices.Equal((&Source{Phones: []string{"", "b"}}).Several(), []string{"the one without a name", "b"}) {
		t.Error("a promise, the names")
	}
}

// Metro also writes what the project's web page, its Android app and its server print, and says so before the row (Expo 57 and 58). Such an error
// is no phone's; one of a page inside of the app (Expo's DOM components) is.
func TestAnErrorOfNoPhone(t *testing.T) {
	const own = " ERROR  [TypeError: on phone a]\n"
	other := func(side string) string {
		return side + "  ERROR  [TypeError: elsewhere]\n\nCall Stack\n  go (src/b.ts:4:2)\n"
	}
	for _, phones := range [][]string{{"a"}, {"a", "b"}} {
		for name, c := range map[string]struct{ was, then, message, why string }{
			"the server":          {"", other("λ"), "TypeError: elsewhere", "it is an error of the project's server, not of this phone's app"},
			"the web page":        {"", other("Web"), "TypeError: elsewhere", "the project's web page"},
			"the Android app":     {"", other("Android"), "TypeError: elsewhere", "the project's Android app"},
			"inside of the app":   {"", "DOM  ERROR  [TypeError: on phone a]\n", "TypeError: on phone a", ""},
			"an iPhone, by name":  {"", "iOS  ERROR  [TypeError: on phone a]\n", "TypeError: on phone a", ""},
			"its own before it":   {"", own + other("Web"), "TypeError: on phone a", ""},
			"its own of long ago": {own, other("Web"), "TypeError: on phone a", "it was there at least 1m0s before"},
			"a text of the web":   {"", "Web  ERROR  Could not save\n", "", ""},
		} {
			source := &Source{Path: written2(t, appLoads+c.was+c.then), Phones: phones}
			last, unsure, err := source.Last(&Mark{At: time.Now(), End: int64(len(appLoads + c.was)), Rest: time.Minute}, phoneWith("TypeError: on phone a", ""))
			if message, _, why := said(last, unsure); err != nil || message != c.message || !strings.Contains(why, c.why) || (why == "") != (c.why == "") {
				t.Errorf("%v, %s: %q, %q, %v", phones, name, message, why, err)
			}
		}
	}
	read, err := Read(written2(t, appLoads+other("Web")), 0, "")
	if err != nil || read.Last != nil || len(read.Rows) != 1 || read.Rows[0].Message != "TypeError: elsewhere" {
		t.Errorf("its row stays in the console: %+v, %v", read, err)
	}
}

// The phone's own log goes back to before its app was loaded. An error that this phone had then, and that the other phone has since, is not this
// load's; one that nobody had before is.
func TestAnErrorFromBeforeThisPhonesLoad(t *testing.T) {
	const was = appLoads + errOfA
	both := []string{"a", "b"}
	phone := phoneWith("", "")
	phone.Logged = func(message string) bool { return message == "TypeError: on phone a" }
	for name, c := range map[string]struct{ log, why string }{
		"it had it before its load": {was + appLoads + errOfA, "and this phone's own log has this error, but maybe only from before its app was loaded: it may be another phone's"},
		"nobody had it before":      {strings.Repeat("x", len(errOfA)) + appLoads + appLoads + errOfA, ""},
	} {
		source := &Source{Path: written2(t, c.log), Phones: both, Loaded: int64(len(was + appLoads))}
		for _, mark := range []*Mark{nil, {At: time.Now(), End: int64(len(was))}, {At: time.Now(), End: int64(len(was + appLoads))}} {
			last, unsure, err := source.Last(mark, phone)
			if message, _, why := said(last, unsure); err != nil || message != "TypeError: on phone a" || !strings.Contains(why, c.why) || (why == "") != (c.why == "") {
				t.Errorf("%s, %v: %q, %q, %v", name, mark, message, why, err)
			}
		}
	}
}

// A file that Metro cannot read is no phone's own: whoever loads it has the error, and the answer does not send anybody to the other phone.
func TestAFileThatNobodyCanLoad(t *testing.T) {
	source := &Source{Path: written2(t, appLoads+" ERROR  SyntaxError in src/a.tsx: /work/fern/src/a.tsx: Unexpected token (5:10)\n"), Phones: []string{"a", "b"}}
	last, unsure, err := source.Last(&Mark{At: time.Now(), End: int64(len(appLoads))}, phoneWith("", ""))
	if _, at, why := said(last, unsure); err != nil || last != nil || at != "src/a.tsx:5" || !strings.HasSuffix(why, "(a, b), and Metro could not read this file for one of them: each one that loads the file has this error") {
		t.Errorf("%q, %q, %v", at, why, err)
	}
}

// The clock of a phone may be slowed down or stand still, and Metro writes an error some time after the app printed it: one that nobody had before
// the script began is this script's whatever that clock says. Of a log too long to know that, it is told all the same.
func TestAnErrorWhoseClockIsBehind(t *testing.T) {
	phone := phoneWith("TypeError: on phone a", "")
	began := time.Now()
	phone.When = func(string) time.Time { return began.Add(-time.Minute) }
	long := appLoads + strings.Repeat(" LOG  "+strings.Repeat("x", 1000)+"\n", window/1000+20)
	for was, want := range map[string]string{appLoads: "", long: "nobody knows when this phone had it last"} {
		source := &Source{Path: written2(t, was+errOfA), Phones: []string{"a", "b"}}
		last, unsure, err := source.Last(&Mark{At: began, End: int64(len(was))}, phone)
		if message, _, why := said(last, unsure); err != nil || message != "TypeError: on phone a" || !strings.Contains(why, want) || (why == "") != (want == "") {
			t.Errorf("%q, %q, %v", message, why, err)
		}
	}
}

// The log of a second phone is looked at when the script comes to that phone: what was written since the script began is still the script's, by
// the time that the app gives it, and where it gives none nobody can say.
func TestALateLookAtALog(t *testing.T) {
	const was = appLoads + errOfA
	began := time.Now()
	early := (&Mark{At: began.Add(5 * time.Second), End: 7, Rest: 8 * time.Second}).Since(began)
	late := (&Mark{At: began.Add(5 * time.Second), End: int64(len(was)), Rest: 2 * time.Second}).Since(began)
	if early.Late || early.Rest != 3*time.Second || early.End != 7 || !early.At.Equal(began) || !late.Late || late.Rest != 0 {
		t.Errorf("%+v, %+v", early, late)
	}
	source := &Source{Path: written2(t, was), Phones: []string{"a"}}
	for _, c := range []struct {
		want    string
		printed time.Duration
	}{{"", time.Second}, {"it was there 1m0s before this script began", -time.Minute}, {"nobody knows whether it was there before this script began", 0}} {
		phone := phoneWith("", "")
		phone.When = func(string) time.Time {
			if c.printed == 0 {
				return time.Time{}
			}
			return began.Add(c.printed)
		}
		last, unsure, err := source.Last(late, phone)
		if message, _, why := said(last, unsure); err != nil || message != "TypeError: on phone a" || !strings.HasPrefix(why, c.want) || (why == "") != (c.want == "") {
			t.Errorf("%s: %q, %q, %v", c.printed, message, why, err)
		}
	}
	// what stood in the log when the script began is from before it, also where the phone's clock is ahead
	phone := phoneWith("", "")
	phone.When = func(string) time.Time { return began.Add(time.Second) }
	last, unsure, err := source.Last(&Mark{At: began, End: int64(len(was))}, phone)
	if _, _, why := said(last, unsure); err != nil || last != nil || !strings.HasPrefix(why, "it was there before this script began") {
		t.Errorf("a clock that is ahead: %v, %q, %v", last, why, err)
	}
}

// Two phones may have the same words from two places: the app of this one knows its own. What the log's reader hides is hidden there too.
func TestThePlaceThatThePhoneKnows(t *testing.T) {
	asked := 0
	own := func() []Own {
		asked++
		return []Own{{Message: "TypeError: x", Place: func(context.Context) (string, string) { return "src/a.ts:1", "a();" }}}
	}
	for name, c := range map[string]struct {
		message, at string
		want, code  string
		phones      []string
		times       int
	}{
		"two phones":                 {"TypeError: x", "src/b.ts:4", "src/a.ts:1", "a();", []string{"a", "b"}, 1},
		"two phones, not its own":    {"TypeError: y", "src/b.ts:4", "src/b.ts:4", "b();", []string{"a", "b"}, 1},
		"one phone":                  {"TypeError: x", "src/b.ts:4", "src/b.ts:4", "b();", []string{"a"}, 0},
		"one phone, nobody knows it": {"TypeError: x", "", "src/a.ts:1", "a();", []string{"a"}, 1},
	} {
		asked = 0
		last := &Error{Message: c.message, At: c.at, Code: "b();"}
		if (&Source{Phones: c.phones}).Placed(t.Context(), last, own); last.At != c.want || last.Code != c.code || asked != c.times {
			t.Errorf("%s: %+v, asked %d times", name, last, asked)
		}
	}
	for _, text := range []string{"TypeError: x", "Error: 401 for ada@crowd.org", "Error: no answer from https://api.shop.org/v1?token=abcabcabc123", "Error: " + strings.Repeat("long ", 200)} {
		read, err := Read(written2(t, appLoads+" ERROR  ["+text+"]\n"), 0, "")
		if err != nil || read == nil {
			t.Errorf("not read: %v", err)
		} else if read.Last == nil || read.Last.Message != Told("["+text+"]") {
			t.Errorf("the log has %+v, the app %q", read.Last, Told("["+text+"]"))
		}
	}
}
