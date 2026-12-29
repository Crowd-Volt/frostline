package render

import (
	"strings"
	"testing"
)

func TestALookSaysWhichServiceTheAppDidNotGet(t *testing.T) {
	t.Parallel()
	var page strings.Builder
	reply := `{"verdict":"ok","labels_total":1,"labels":[{"label":"Buy","role":"button","x":1,"y":2}],` +
		`"services_missing":[{"name":"com.apple.apsd","by":"push notifications","why":"it keeps a line open"},{"name":"com.apple.nobody","why":"this iOS has no service of that name"}]}`
	if err := Look(&page, []byte(reply)); err != nil {
		t.Fatal(err)
	}
	for _, want := range []string{
		"\n  the app asked iOS for com.apple.apsd (push notifications) and did not get it: it keeps a line open\n",
		"\n  the app asked iOS for com.apple.nobody and did not get it: this iOS has no service of that name\n",
	} {
		if !strings.Contains(page.String(), want) {
			t.Fatalf("no %q in\n%s", want, page.String())
		}
	}
}
