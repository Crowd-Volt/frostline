package inputverbs_test

// What an agent types arrives, or the answer says what differs: never "typed" while words are missing. The first typed plan into
// an empty field holds one character, so a keyboard that changes the words shows in the second.

import (
	"slices"
	"strings"
	"testing"
	"time"

	"frostline/domain/observe"
)

// keyboard is the field's software keyboard: what stands after the keys of the text, and after every later try with keys.
func keyboard(makes string) func(int, []rune) []rune {
	all := []rune(makes)
	return func(_ int, text []rune) []rune {
		if len(text) == 1 {
			return all[:1]
		}
		return all[1:]
	}
}

func TestWordsTheKeyboardSwallowedUnderACapitalAreNotCalledTyped(t *testing.T) {
	for _, c := range []struct{ name, text, makes string }{
		{"every word after the second", "we know what they will do", "We know"},
		{"one word", "come into town now", "Come town now"},
		{"a corrected word", "teh cat sat", "The cat sat"},
		{"a shortcut written out", "omw home now", "On my way! home now"},
		{"a full stop for two spaces", "one  two", "one. two"},
		{"a long dash for two", "one -- two", "one — two"},
	} {
		t.Run(c.name, func(t *testing.T) {
			f := field("")
			f.mangle = keyboard(c.makes)
			got := typeBox(t, f).run("one", "type", c.text)
			has(t, got, `"ok":true,"check":"ok: the keyboard changed the text, so it was put in whole"`)
			has(t, got, `"via":"text"`)
			holds(t, f, c.text, len([]rune(c.makes)))

			// what stood in the field is not touched
			f = field("Dear you, ")
			f.mangle = func(int, []rune) []rune { return []rune(c.makes) }
			got = typeBox(t, f).run("one", "type", c.text)
			has(t, got, `"ok":true,"check":"ok: the keyboard changed the text, so it was put in whole"`)
			holds(t, f, "Dear you, "+c.text, len([]rune(c.makes)))
		})
	}
}

// A field that takes no insert either: the answer fails and names what is missing.
func TestMissingWordsThatCannotBePutInFailByName(t *testing.T) {
	f := field("")
	f.mangle = keyboard("We know")
	f.takes = func(text []rune) []rune { return []rune("We know") }
	got := typeBox(t, f).run("one", "type", "we know what they do")
	has(t, got, `"ok":false,"check":"mismatch: the field lacks [\"what\" \"they\" \"do\"], though it was put in whole"`)
	has(t, got, `"error":"verify"`)

	web := field("") // the observer's insert is for native fields: a page's own gets keys, and the answer says what became of them
	web.hosted = true
	web.mangle = keyboard("We know")
	got = typeBox(t, web).run("one", "type", "we know what they do")
	has(t, got, `"ok":false`)
	has(t, got, `"error":"verify"`)
	for _, asked := range web.asked {
		if strings.HasPrefix(asked, "type ") {
			t.Fatalf("a page's field was given an insert: %q", asked)
		}
	}
}

// An app that writes in capitals what it is given did so on purpose: nothing is deleted.
func TestCapitalsAreTheAppsOwn(t *testing.T) {
	f := field("")
	f.mangle = keyboard("HELLO WORLD")
	got := typeBox(t, f).run("one", "type", "hello world")
	has(t, got, `"ok":true,"check":"ok: the app changed the text (11 characters arrived)"`)
	holds(t, f, "HELLO WORLD", 0)
}

// A field whose app writes the text its own way, however it comes: once more, and then the answer says so.
func TestAnAppThatRewritesAnInsertTooIsSaid(t *testing.T) {
	f := field("")
	f.mangle = keyboard("one – two")
	f.later = func(f *testField) { f.text = []rune("one – two") }
	got := typeBox(t, f).run("one", "type", "one - two")
	has(t, got, `"ok":true,"check":"ok: the app changed the text (9 characters arrived)"`)
	holds(t, f, "one – two", 9)
}

// A field that joins words with a mark of its own has all of them: nothing is called missing.
func TestAFieldThatJoinsWordsLacksNone(t *testing.T) {
	f := field("")
	f.mangle = keyboard("my-first-page")
	f.later = func(f *testField) { f.text = []rune("my-first-page") }
	got := typeBox(t, f).run("one", "type", "my first page")
	has(t, got, `"ok":true,"check":"ok: the app changed the text (13 characters arrived)"`)
}

// The observer's insert was answered "typed" whatever the field took of it.
func TestAnInsertTheFieldDidNotTakeWholeIsNotCalledTyped(t *testing.T) {
	cut := func(n int) func([]rune) []rune {
		return func(text []rune) []rune { return text[:min(n, len(text))] }
	}
	for _, c := range []struct { //nolint:govet // read order
		name, held, text string
		takes            func([]rune) []rune
		later            func(*testField)
		secure           bool
		want             string
	}{
		{name: "whole", text: "Hello, you", want: `"check":"ok","compare":"content"`},
		{name: "behind other text", held: "Dear you, ", text: "é \U0001F680", want: `"check":"ok","compare":"content"`},
		{name: "a password", text: "Pass, \U0001F680", secure: true, want: `"check":"ok","compare":"length"`},
		{name: "none of it", text: "Eleven chars", takes: cut(0), want: `"ok":false`},
		{name: "the words there is room for", text: "Eleven chars, more", takes: cut(10), want: `mismatch: the field lacks`},
		{name: "a password cut short", text: "Pass, word", takes: cut(6), secure: true, want: `mismatch: the field holds 6 characters more than before, and 10 were typed`},
		{name: "none of it, and the field held the same", held: "Eleven chars", text: "Eleven chars", takes: cut(0),
			want: `"check":"unverified: the field holds the text, as it did before typing"`},
		{name: "twice", held: "é", text: "é", want: `"check":"ok","compare":"content"`},
		{name: "a password behind the one that stands there", held: "old", text: "Pass, word", secure: true, want: `"check":"ok","compare":"length"`},
		{name: "a password entered again", held: "old", text: "Pass, word", secure: true,
			want:  `"check":"unverified: the password field shows as many characters as were typed, and held others before"`,
			later: func(f *testField) { f.text = []rune("Pass, word"); f.start, f.end = 10, 10 }},
		{name: "cut by the app a moment later", text: "Eleven chars, more", want: `"ok":false`,
			later: func(f *testField) { f.text = f.text[:10]; f.start, f.end = 10, 10 }},
		{name: "formatted by the app", text: "+1 2125550142", want: `"check":"ok: the app changed the text"`,
			later: func(f *testField) { f.text = []rune("+1 (212) 555-0142"); f.start, f.end = 17, 17 }},
		{name: "sent by its line break", text: "Hello, you\n", want: `"check":"ok: the field took the whole text, and the app has moved on since"`,
			later: func(f *testField) { f.text, f.start, f.end = nil, 0, 0 }},
		{name: "thrown out by the app a moment later", text: "é1", want: `"check":"unverified: the field took the whole text, and the app has emptied it since"`,
			later: func(f *testField) { f.text, f.start, f.end = nil, 0, 0 }},
		{name: "a code whose last box was filled", text: "é1", want: `"check":"ok: the field took the whole text, and the app has moved on since"`,
			later: func(f *testField) { f.unfocused = true }},
	} {
		t.Run(c.name, func(t *testing.T) {
			f := field(c.held)
			f.takes, f.later, f.secure = c.takes, c.later, c.secure
			got := typeBox(t, f).run("one", "type", c.text, "--via", "text")
			has(t, got, c.want)
			if bad := strings.Contains(c.want, "mismatch") || strings.Contains(c.want, "false"); bad == (got.outcome.Code == 0) {
				t.Fatalf("outcome %+v", got.outcome)
			}
			if f.backspaces != 0 {
				t.Fatalf("%d characters were deleted", f.backspaces)
			}
		})
	}
}

// The text brings a picture before the app has answered it: the answer waits for the app all the same.
func TestAnInsertIsJudgedAfterTheAppHadItsTime(t *testing.T) {
	f := field("")
	f.lag = 100 * time.Millisecond
	f.later = func(f *testField) { f.text, f.start, f.end = nil, 0, 0 }
	has(t, typeBox(t, f).run("one", "type", "é1", "--via", "text"), `"check":"unverified: the field took the whole text, and the app has emptied it since"`)
}

// Words that stood behind the caret do not make up for typed ones that are gone.
func TestAnInsertInFrontOfOtherWordsIsReadByItself(t *testing.T) {
	f := field("Hello big wide world", 0)
	f.takes = func(text []rune) []rune { return text[:8] }
	got := typeBox(t, f).run("one", "type", "we know what ", "--via", "text")
	has(t, got, `"ok":false`)
	has(t, got, `"check":"mismatch: the field lacks [\"what\"]"`)
}

// The observer's tree carries 240 characters of a value and 32 bullets of a password: a longer one that arrived whole was
// called a loss, deleted and typed again.
func TestALongTextIsReadWhole(t *testing.T) {
	long := strings.Repeat("the quick brown fox jumps over the lazy dog ", 12)
	for _, c := range []struct { //nolint:govet // read order
		name, held, text string
		secure           bool
	}{
		{name: "just too long for the tree", text: long[:241]},
		{name: "twice as long", text: long},
		{name: "behind a long text", held: long, text: "and home"},
		{name: "a password", text: "correct horse battery staple and some more", secure: true},
	} {
		t.Run(c.name, func(t *testing.T) {
			f := field(c.held)
			f.secure = c.secure
			got := typeBox(t, f).run("one", "type", c.text)
			has(t, got, `"ok":true,"check":"ok",`)
			holds(t, f, c.held+c.text, 0)
		})
	}

	// a field that held exactly as much as the tree carries is known whole: a key lost behind that is typed again
	full := field(long[:240])
	full.mangle = func(plan int, text []rune) []rune {
		if plan == 0 {
			return text[1:]
		}
		return text
	}
	got := typeBox(t, full).run("one", "type", "and home")
	has(t, got, `"ok":true,"check":"ok after 1 retype"`)
	holds(t, full, long[:240]+"and home", len("nd home"))

	// one key lost near the end is found, and every character of this call goes before the text is typed again
	for _, secure := range []bool{false, true} {
		f := field("")
		f.secure = secure
		lost := false
		f.mangle = func(_ int, text []rune) []rune {
			if lost || len(text) == 1 {
				return text
			}
			lost = true
			return slices.Delete(slices.Clone(text), len(text)-9, len(text)-8)
		}
		got := typeBox(t, f).run("one", "type", long)
		has(t, got, `"ok":true,"check":"ok after 1 retype"`)
		holds(t, f, long, len(long)-1)
	}
}

// A password longer than the tree's bullets is compared, not counted: the right number of them logs nobody in.
func TestALongPasswordWithAWrongLetterIsTypedAgain(t *testing.T) {
	f := field("")
	f.secure = true
	f.mangle = func(plan int, text []rune) []rune {
		if plan == 0 {
			text = slices.Clone(text)
			text[5] = '#'
		}
		return text
	}
	password := "correct horse battery staple and some more"
	got := typeBox(t, f).run("one", "type", password)
	has(t, got, `"ok":true,"check":"ok after 1 retype"`)
	holds(t, f, password, len(password))
}

// The words are named while they are few.
func TestManyMissingWordsAreCounted(t *testing.T) {
	f := field("")
	f.takes = func([]rune) []rune { return []rune("We know") }
	got := typeBox(t, f).run("one", "type", "we know what they will do about it", "--via", "text")
	has(t, got, `"check":"mismatch: the field lacks 6 of the typed words, \"what\" first"`)
}

// The text goes out of the field before it is put in whole. Where the field then takes no insert, the call says so.
func TestAnInsertThatIsRefusedAfterTheKeysFails(t *testing.T) {
	f := field("")
	f.mangle = keyboard("On my way!")
	f.inserts = []string{"responder-not-key-input"}
	got := typeBox(t, f).run("one", "type", "omw")
	has(t, got, `"ok":false,"check":"mismatch: the keyboard changed the text, and the field did not take it whole: responder-not-key-input"`)
}

// A page's text is not in the observer's answer: it is looked for in the page's fields, and nowhere else.
func TestAnInsertIntoAPageIsLookedForInThePage(t *testing.T) {
	for _, c := range []struct { //nolint:govet // read order
		name  string
		takes func([]rune) []rune
		want  string
	}{
		{"whole", nil, `"check":"ok","compare":"content"`},
		{"none of it", func([]rune) []rune { return nil }, `"check":"unverified: no field in the tree shows the text (a web view or a field outside the tree)"`},
	} {
		f := field("")
		f.hosted, f.page, f.takes = true, true, c.takes
		f.extra = []observe.Node{{ID: 40, Class: "UITextField", Field: true, Value: "é1"}} // the app's own, beside the page
		got := typeBox(t, f).run("one", "type", "é1", "--via", "text")
		has(t, got, c.want)
	}
}

// A secret beside another device goes one key at a time, each seen in the field.
func TestALongSecretIsFollowedToItsEnd(t *testing.T) {
	f := field("")
	secret := "correct horse battery staple and some more"
	f.secure, f.devices, f.stdin = true, 2, secret
	got := typeBox(t, f).run("one", "type", "--secret")
	has(t, got, `"ok":true,"check":"ok"`)
	holds(t, f, secret, 0)
}

// Where the whole text cannot be read, a text that reads as typed is not deleted.
func TestALongTextOfAPageIsNotDeleted(t *testing.T) {
	f := field("")
	f.hosted = true
	long := strings.Repeat("the quick brown fox jumps over the lazy dog ", 7)
	got := typeBox(t, f).run("one", "type", long)
	has(t, got, `"ok":true,"check":"unverified: the field reads as typed, as far as its text can be read here"`)
	holds(t, f, long, 0)

	// what can be read of it lacks a key: that is a loss, however long the rest is
	f = field("")
	f.hosted = true
	lost := false
	f.mangle = func(_ int, text []rune) []rune {
		if lost || len(text) < 100 {
			return text
		}
		lost = true
		return slices.Delete(slices.Clone(text), 50, 51)
	}
	got = typeBox(t, f).run("one", "type", long)
	has(t, got, `"ok":true,"check":"unverified: the field reads as typed, as far as its text can be read here"`)
	holds(t, f, long, len(long)-1)
}

// The app may be too busy to say the whole text, once before the keys or each time after them. Then only the start of it is known:
// what stood in the field before is never deleted, and a text that may be all there is not called lost.
func TestALongTextThatCouldNotBeReadWholeIsNotDeleted(t *testing.T) {
	long := strings.Repeat("the quick brown fox jumps over the lazy dog ", 12)
	for _, c := range []struct { //nolint:govet // read order
		name, held, text string
		noAnswer         func(int) bool
		mangle           func(int, []rune) []rune
		check            string
		other            string
	}{
		{name: "the answer is another field's", text: long, other: "Kathmandu",
			check: "unverified: the field reads as typed, as far as its text can be read here"},
		{name: "no word before the keys, one key lost", held: long, text: "and home", noAnswer: func(n int) bool { return n == 1 },
			mangle: func(_ int, text []rune) []rune { return text[:len(text)-1] },
			check:  "unverified: the text that the field held before typing could not be read whole; nothing erased"},
		{name: "no word before the keys, nothing lost", held: long, text: "and home", noAnswer: func(n int) bool { return n == 1 },
			check: "unverified: the text that the field held before typing could not be read whole; nothing erased"},
		{name: "no word after the keys", text: long, noAnswer: func(n int) bool { return n >= 1 },
			check: "unverified: the field reads as typed, as far as its text can be read here"},
	} {
		t.Run(c.name, func(t *testing.T) {
			f := field(c.held)
			f.noAnswer, f.mangle, f.other = c.noAnswer, c.mangle, c.other
			got := typeBox(t, f).run("one", "type", c.text, "--no-verify")
			has(t, got, `"ok":true,"check":"`+c.check+`"`)
			if f.backspaces != 0 || !strings.HasPrefix(string(f.text), c.held) {
				t.Fatalf("%d characters were deleted: %+v", f.backspaces, got.outcome)
			}
		})
	}
}

// The text of a query passes through the app's text log when that is on: a secret in a field that shows it is never asked for.
func TestASecretInAPlainFieldIsNotAskedForWhole(t *testing.T) {
	f := field("")
	f.stdin = strings.Repeat("correct horse ", 20)
	got := typeBox(t, f).run("one", "type", "--secret")
	has(t, got, `"ok":true,"check":"unverified: the field reads as typed, as far as its text can be read here"`)
	for _, asked := range f.asked {
		if strings.HasPrefix(asked, "query") {
			t.Fatalf("a secret was read back: %q", f.asked)
		}
	}
	if f.backspaces != 0 {
		t.Fatalf("%d characters were deleted", f.backspaces)
	}
}
