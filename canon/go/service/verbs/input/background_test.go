package inputverbs_test

import (
	"strings"
	"testing"

	"frostline/domain/locator"
)

// While `device home` holds the app in the background, an input refuses before anything is sent: the display does not show
// the app, so there is nothing of it to act on.
func TestInputsRefuseWhileTheAppIsInTheBackground(t *testing.T) {
	for _, argv := range [][]string{{"key", "return"}, {"key", "dismiss"}, {"swipe", "200", "600", "200", "300"}} {
		b := newBox(t)
		b.app = &appScreen{screens: [][]locator.Node{aboutScreen()}, dismissed: `{"status":"ok"}`, background: true}
		got := b.run("one", argv...)
		if got.outcome.Code == 0 || len(b.sent) != 0 || len(b.app.commands) != 0 || !strings.Contains(got.raw, "device foreground") ||
			!strings.Contains(got.raw, "background") {
			t.Errorf("%v: %+v %s (sent %d)", argv, got.outcome, got.raw, len(b.sent))
		}
		b.app.background = false
		if again := b.run("two", argv...); strings.Contains(again.raw, "device foreground") {
			t.Errorf("%v in the foreground: %s", argv, again.raw)
		}
	}
}
