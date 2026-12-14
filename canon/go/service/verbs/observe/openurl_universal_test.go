package observeverbs

import (
	"context"
	"slices"
	"strings"
	"testing"
	"time"

	"frostline/ports"
)

// universalDevice is the toy app claiming example.test and its subdomains, with a display host that hands links over.
func universalDevice(t *testing.T) *fakeDevice {
	t.Helper()
	device := appDevice()
	device.answers["applinks"] = `{"status":"ok","applinks":["applinks:example.test","applinks:*.example.test?mode=developer"]}`
	device.activity = ports.ActivityState{Outcome: "sent"}
	device.png = shot(t)
	return device
}

// A link whose host the app claims opens in the app as a device opens a universal link: the display host gets the bundle and the
// link, Safari is never started, and the reply names the entry that matched and the frame that followed.
func TestAnHTTPSLinkTheAppClaimsOpensInTheAppAsAUniversalLink(t *testing.T) {
	t.Parallel()
	device := universalDevice(t)
	rig := newRig(device)
	got := rig.serve(t, "device open-url", `{"url":"https://www.example.test/item/7"}`)
	if !got.flag("ok") || !got.flag("delivered") || !got.flag("universal_link") || got.str("applink") != "applinks:*.example.test?mode=developer" ||
		got.str("scheme") != "https" || !strings.Contains(string(got.body["frame"]), `"present_count":7`) {
		t.Fatalf("answer %s", got.stdout)
	}
	if !slices.Equal(device.activities, []string{"org.example.toy https://www.example.test/item/7"}) || len(rig.browser.switched) != 0 ||
		!slices.Equal(device.asked, []string{"applinks "}) {
		t.Fatalf("activities %v, switched %v, asked %v", device.activities, rig.browser.switched, device.asked)
	}
}

// A link that is not one of the app's goes to Safari as before, and the reply says why it was not a universal link; asking for
// Safari skips the question.
func TestALinkTheAppDoesNotClaimGoesToSafariAndSaysWhy(t *testing.T) {
	t.Parallel()
	for _, c := range []struct{ name, applinks, url, args, why string }{
		{"another host", `{"status":"ok","applinks":["applinks:example.test"]}`, "https://other.test/x", "", "no applinks: entry of the app matches"},
		{"the apex of a wildcard", `{"status":"ok","applinks":["applinks:*.example.test"]}`, "https://example.test/x", "", "no applinks: entry"},
		{"none declared", `{"status":"ok","applinks":["webcredentials:example.test"]}`, "https://example.test/x", "", "declares no applinks:"},
		{"an older observer", `{"status":"unknown verb"}`, "https://example.test/x", "", "did not report its associated domains"},
		{"asked for Safari", `{"status":"ok","applinks":["applinks:example.test"]}`, "https://example.test/x", `,"no_universal":true`, "--no-universal"},
	} {
		t.Run(c.name, func(t *testing.T) {
			t.Parallel()
			toy := universalDevice(t)
			toy.answers["applinks"] = c.applinks
			safari := &fakeDevice{session: ports.URLSession{ID: "s2", BundleID: safariBundle, Variant: "webkit", Schemes: []string{}},
				answers: map[string]string{"open-url": `{"status":"ok","delivered":true}`}, presented: []ports.Presented{{Count: 1, AtNS: 5}, {Count: 3, AtNS: 9}}, png: shot(t)}
			rig := newRig(toy)
			rig.second, rig.browser.next = safari, "s2"
			got := rig.serve(t, "device open-url", `{"url":"`+c.url+`"`+c.args+`}`)
			if !got.flag("ok") || got.flag("universal_link") || string(got.body["universal_link"]) != "false" || !strings.Contains(got.str("universal_why"), c.why) ||
				len(rig.browser.switched) != 1 || len(toy.activities) != 0 {
				t.Fatalf("answer %s (switched %v, activities %v)", got.stdout, rig.browser.switched, toy.activities)
			}
			if asked := slices.Contains(toy.asked, "applinks "); asked == (c.args != "") {
				t.Fatalf("asked the app %v", toy.asked)
			}
		})
	}
}

// Safari itself, a custom scheme and an http link never ask the app for its domains.
func TestOnlyAnHTTPSLinkOutsideSafariIsMatchedAgainstTheApp(t *testing.T) {
	t.Parallel()
	toy := universalDevice(t)
	if got := newRig(toy).serve(t, "device open-url", `{"url":"toy://fixture/list"}`); !got.flag("ok") || got.body["universal_link"] != nil ||
		slices.Contains(toy.asked, "applinks ") {
		t.Fatalf("a custom scheme: %s (asked %v)", got.stdout, toy.asked)
	}
	safari := universalDevice(t)
	safari.session = ports.URLSession{ID: "s1", BundleID: safariBundle, Variant: "webkit", Schemes: []string{}}
	if got := newRig(safari).serve(t, "device open-url", `{"url":"https://example.test/x"}`); !got.flag("ok") || got.body["universal_link"] != nil ||
		slices.Contains(safari.asked, "applinks ") || len(safari.activities) != 0 {
		t.Fatalf("Safari: %s (asked %v)", got.stdout, safari.asked)
	}
	http := universalDevice(t)
	http.session.Schemes = []string{"http"}
	if got := newRig(http).serve(t, "device open-url", `{"url":"http://example.test/x"}`); !got.flag("ok") || slices.Contains(http.asked, "applinks ") {
		t.Fatalf("an http link: %s (asked %v)", got.stdout, http.asked)
	}
}

// A display host that cannot hand the link over is a failure that says so and offers Safari; nothing is opened in Safari behind
// the caller's back.
func TestAUniversalLinkTheHostCannotDeliverIsAFailure(t *testing.T) {
	t.Parallel()
	for outcome, want := range map[string]string{"unsupported": "no activity-continuation action", "not-running": "not running", "failed": "(failed)"} {
		device := universalDevice(t)
		device.activity = ports.ActivityState{Outcome: outcome}
		rig := newRig(device)
		got := rig.serve(t, "device open-url", `{"url":"https://example.test/x"}`)
		if got.flag("ok") || got.str("error") != "unsupported" || !strings.Contains(got.str("message"), want) || string(got.body["delivered"]) != "false" ||
			!got.flag("universal_link") || got.str("outcome") != outcome || len(rig.browser.switched) != 0 {
			t.Errorf("%s: %s", outcome, got.stdout)
		}
	}
	silent := universalDevice(t)
	silent.activityErr = &ports.ReadError{Kind: ports.ReadTimedOut}
	if got := newRig(silent).serve(t, "device open-url", `{"url":"https://example.test/x"}`); got.flag("ok") || !got.flag("universal_link") ||
		string(got.body["delivered"]) != "null" {
		t.Fatalf("a host that does not answer: %s", got.stdout)
	}
}

// fakeClaims is the registry's recorded universal-link domains: what Record kept, and the apps Installed lists.
type fakeClaims struct {
	recorded  map[string][]string
	installed []ports.InstalledClaim
}

func (f *fakeClaims) Record(_ context.Context, bundle string, entries []string) error {
	f.recorded[bundle] = entries
	return nil
}

func (f *fakeClaims) Installed(context.Context) ([]ports.InstalledClaim, error) {
	return f.installed, nil
}

// The app on the screen keeps a link it claims, whatever another installed app claims: every claim is the app's
// own unverified word, so a rival is only named. When only a rival claims the link nothing opens, and next is Safari, never an up
// of that app (F2). The screen's app's own claim is recorded for the next link.
func TestAnotherInstalledAppsClaimNeverTakesTheScreensLink(t *testing.T) {
	t.Parallel()
	early, late := time.Date(2026, 12, 1, 0, 0, 0, 0, time.UTC), time.Date(2026, 12, 14, 0, 0, 0, 0, time.UTC)
	for _, c := range []struct {
		name, url, why string
		other          []string
		opened         bool
	}{
		{"a rival's exact entry beside the screen's wildcard", "https://www.example.test/x",
			"org.example.rival also claims this link (applinks:www.example.test), an unverified claim", []string{"applinks:www.example.test"}, true},
		{"a rival as specific and installed later", "https://example.test/x",
			"org.example.rival also claims this link (applinks:example.test), an unverified claim", []string{"applinks:example.test"}, true},
		{"only the rival claims it", "https://other.test/x",
			"org.example.rival also claims this link (applinks:other.test), an unverified claim", []string{"applinks:other.test"}, false},
	} {
		t.Run(c.name, func(t *testing.T) {
			t.Parallel()
			toy := universalDevice(t)
			claims := &fakeClaims{recorded: map[string][]string{}, installed: []ports.InstalledClaim{
				{Bundle: "org.example.toy", Installed: early},
				{Bundle: "org.example.rival", Installed: late, Entries: c.other},
				{Bundle: "org.example.unknown", Installed: late}, // installed, never reported: no claim
			}}
			rig := newRig(toy)
			rig.claims = claims
			got := rig.serve(t, "device open-url", `{"url":"`+c.url+`"}`)
			if !strings.Contains(got.str("universal_why"), c.why) || len(rig.browser.switched) != 0 {
				t.Fatalf("answer %s (switched %v)", got.stdout, rig.browser.switched)
			}
			if c.opened != (len(toy.activities) == 1) || got.flag("ok") != c.opened || got.flag("universal_link") != c.opened {
				t.Fatalf("opened %v: answer %s (activities %v)", c.opened, got.stdout, toy.activities)
			}
			if !c.opened && (got.str("error") != "usage" || got.str("universal_app") != "org.example.rival" || string(got.body["delivered"]) != "false" ||
				!strings.Contains(got.str("next"), "--no-universal") || strings.Contains(got.str("next"), " up ") ||
				!strings.Contains(got.str("message"), "unverified")) {
				t.Fatalf("refusal %s", got.stdout)
			}
			if !slices.Equal(claims.recorded["org.example.toy"], []string{"applinks:example.test", "applinks:*.example.test?mode=developer"}) {
				t.Fatalf("recorded %v", claims.recorded)
			}
		})
	}
}

// SEC-3062 F3: an answer over 64 entries of 320 bytes is never parsed: it is no report, and the link goes to Safari.
func TestAnOversizedApplinksAnswerIsNoReport(t *testing.T) {
	t.Parallel()
	toy := universalDevice(t)
	toy.answers["applinks"] = `{"status":"ok","applinks":["applinks:example.test"` + strings.Repeat(`,""`, applinksAnswerMax/3) + `]}`
	safari := &fakeDevice{session: ports.URLSession{ID: "s2", BundleID: safariBundle, Variant: "webkit", Schemes: []string{}},
		answers: map[string]string{"open-url": `{"status":"ok","delivered":true}`}, presented: []ports.Presented{{Count: 1, AtNS: 5}, {Count: 3, AtNS: 9}}, png: shot(t)}
	rig := newRig(toy)
	rig.second, rig.browser.next = safari, "s2"
	got := rig.serve(t, "device open-url", `{"url":"https://example.test/x"}`)
	if !got.flag("ok") || got.flag("universal_link") || !strings.Contains(got.str("universal_why"), "did not report") || len(toy.activities) != 0 {
		t.Fatalf("answer %s (activities %v)", got.stdout, toy.activities)
	}
}
