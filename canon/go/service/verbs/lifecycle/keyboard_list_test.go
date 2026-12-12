package lifecycleverbs

import (
	"slices"
	"testing"
)

func TestParseKeyboardsReadsWhatDefaultsPrints(t *testing.T) {
	list, found := parseKeyboards("(\n    \"en_US@sw=QWERTY;hw=Automatic\",\n    \"dev.frostline.typelab.keyboard\"\n)\n")
	if !found || !slices.Equal(list, []string{systemKeyboard, "dev.frostline.typelab.keyboard"}) {
		t.Fatalf("got %q %v", list, found)
	}
	if list, found = parseKeyboards("(\n    \"en_US@sw=QWERTY;hw=Automatic\",\n    emoji\n)"); !found || !slices.Equal(list, []string{systemKeyboard, "emoji"}) {
		t.Fatalf("a bare word: %q %v", list, found)
	}
	for _, text := range []string{"", "1", "{ a = b; }", "(\n \"a\\\"b\"\n)", "(\n \"a\n)"} {
		if _, found := parseKeyboards(text); found {
			t.Errorf("%q read as a list", text)
		}
	}
}

func TestWithKeyboardKeepsTheSystemKeyboardAndOneOfEach(t *testing.T) {
	id := "dev.frostline.typelab.keyboard"
	if got := withKeyboard(nil, false, id, true); !slices.Equal(got, []string{systemKeyboard, id}) {
		t.Fatalf("unset + add: %q", got)
	}
	if got := withKeyboard([]string{systemKeyboard, id, "emoji"}, true, id, true); !slices.Equal(got, []string{systemKeyboard, "emoji", id}) {
		t.Fatalf("add again: %q", got)
	}
	if got := withKeyboard([]string{systemKeyboard, id}, true, id, false); !slices.Equal(got, []string{systemKeyboard}) {
		t.Fatalf("remove: %q", got)
	}
	if got := withKeyboard(nil, false, id, false); !slices.Equal(got, []string{systemKeyboard}) {
		t.Fatalf("unset + remove: %q", got)
	}
}

func TestParseRegisteredReadsWhatPluginkitPrints(t *testing.T) {
	got := parseRegistered("     org.scribe.german(3.1.1)\n+    org.scribe.english(3.1.1)\n-    dev.frostline.typelab.keyboard(1.0)\n" +
		"     org.scribe.english(3.1.1)\n     odd id(1)\n\n")
	if want := []string{"dev.frostline.typelab.keyboard", "org.scribe.english", "org.scribe.german"}; !slices.Equal(got, want) {
		t.Fatalf("got %q", got)
	}
}
