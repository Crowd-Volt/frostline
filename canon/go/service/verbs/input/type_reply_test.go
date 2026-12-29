package inputverbs

import "testing"

// A person reads one line: it says so when the field does not hold the text as it was sent.
func TestTheReadableReplySaysWhatTheFieldReads(t *testing.T) {
	reads := func(text string) *string { return &text }
	for _, c := range []struct { //nolint:govet // read order
		check  string
		field  *string
		secret bool
		want   string
	}{
		{"ok", reads("omw"), false, `✓ Typed "omw"`},
		{"", nil, false, `✓ Typed "omw"`},
		{"ok after 1 retype", reads("omw"), false, `✓ Typed "omw"`},
		{"ok: the app changed the text (10 characters arrived)", reads("On my way!"), false,
			`✓ Typed "omw" (the app changed the text (10 characters arrived); the field reads "On my way!")`},
		{putInWhole, reads("omw"), false, `✓ Typed "omw" (the keyboard changed the text, so it was put in whole)`},
		{"ok: formatted", reads("On my way!"), true, `✓ Typed "omw" (formatted)`},
		{"ok: formatted", reads("•••"), false, `✓ Typed "omw" (formatted)`},
		{"unverified: no field changed", reads(""), false, `✓ Typed "omw" (unverified: no field changed)`},
	} {
		body := newFields()
		body.set("text", "omw")
		body.set("check", c.check)
		body.set("field", c.field)
		if got := typedText(body, c.secret); got != c.want {
			t.Errorf("%s: %s, want %s", c.check, got, c.want)
		}
	}
}
