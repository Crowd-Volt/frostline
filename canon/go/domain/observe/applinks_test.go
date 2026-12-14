package observe

import (
	"strings"
	"testing"
	"time"
)

func TestAppLinksKeepOnlyUniversalLinkDomainsOfTheirShape(t *testing.T) {
	got := AppLinks([]string{
		"applinks:Example.TEST", "webcredentials:example.test", "applinks:*.users.example.test?mode=developer",
		"applinks:example.test:8443", "applinks:example.test?mode=developer+managed", "applinks:192.0.2.7",
		"applinks:", "applinks:localhost", "applinks:*.test", "applinks:ex ample.test", "applinks:example.test:0",
		"applinks:example.test:99999", "applinks:example.test?mode=public", "applinks:example.test?debug=1",
		"applinks:-bad.example.test", "applinks:**.example.test", "applinks:[::1]", "applinks:exämple.test",
		"applinks:10.0.0.256", "applinks:1.2.3", "applinks:01.2.3.4", "applinks:1.2.3.4.5",
		"applinks:" + strings.Repeat("a", 63) + "." + strings.Repeat("b", 300),
	})
	want := []AppLink{
		{Entry: "applinks:Example.TEST", Host: "example.test"},
		{Entry: "applinks:*.users.example.test?mode=developer", Host: "users.example.test", Wildcard: true},
		{Entry: "applinks:example.test:8443", Host: "example.test", Port: "8443"},
		{Entry: "applinks:example.test?mode=developer+managed", Host: "example.test"},
		{Entry: "applinks:192.0.2.7", Host: "192.0.2.7"},
	}
	if len(got) != len(want) {
		t.Fatalf("kept %v, want %v", got, want)
	}
	for i := range want {
		if got[i] != want[i] {
			t.Errorf("entry %d: %+v, want %+v", i, got[i], want[i])
		}
	}
}

func TestAppLinksTakeAtMostTheirLimit(t *testing.T) {
	many := make([]string, 3*AppLinksMax)
	for i := range many {
		many[i] = "applinks:example.test"
	}
	if got := AppLinks(many); len(got) != AppLinksMax {
		t.Fatalf("kept %d entries, want %d", len(got), AppLinksMax)
	}
	if got := AppLinks(nil); got == nil || len(got) != 0 {
		t.Fatalf("no entries: %#v, want an empty list", got)
	}
}

func TestUniversalLinkMatchesAsADeviceDoes(t *testing.T) {
	links := AppLinks([]string{"applinks:example.test", "applinks:*.example.test", "applinks:*.users.example.test",
		"applinks:shop.test:8443"})
	cases := []struct {
		link, entry string // entry "" is no match
	}{
		{"https://example.test/x", "applinks:example.test"},
		{"https://EXAMPLE.test./x?y#z", "applinks:example.test"},
		{"https://example.test:443/x", "applinks:example.test"},
		{"https://user:pw@example.test/x", "applinks:example.test"},
		{"https://www.example.test/x", "applinks:*.example.test"},
		{"https://emily.users.example.test/", "applinks:*.users.example.test"},
		{"https://users.example.test/", "applinks:*.example.test"},
		{"https://shop.test:8443/cart", "applinks:shop.test:8443"},
		{"https://shop.test/cart", ""},
		{"https://example.test:8080/x", ""},
		{"http://example.test/x", ""},
		{"https:example.test/x", ""},
		{"https://notexample.test/x", ""},
		{"https://example.test.evil.test/x", ""},
		{"https://[::1]/x", ""},
		{"example://example.test/x", ""},
		{"https://example.test:99999/x", ""},
	}
	for _, c := range cases {
		got, ok := UniversalLink(c.link, links)
		if ok != (c.entry != "") || ok && got.Entry != c.entry {
			t.Errorf("%s: %q %v, want %q", c.link, got.Entry, ok, c.entry)
		}
	}
	if _, ok := UniversalLink("https://example.test/", AppLinks([]string{"applinks:*.example.test"})); ok {
		t.Error("a wildcard matched its own apex: a device does not")
	}
}

// The app on the screen keeps a link it claims, whatever another installed app claims: every claim is the app's own unverified
// word. Of the other apps, the strongest claim is named: the most specific entry, then the one installed last.
func TestUniversalAppKeepsTheScreensClaimAndNamesTheStrongestRival(t *testing.T) {
	early, late := time.Date(2026, 12, 1, 0, 0, 0, 0, time.UTC), time.Date(2026, 12, 14, 10, 0, 0, 0, time.UTC)
	claim := func(bundle string, installed time.Time, entries ...string) AppClaim {
		return AppClaim{Bundle: bundle, Installed: installed, Links: AppLinks(entries)}
	}
	const link = "https://www.shop.example.test/item/7"
	cases := []struct {
		name, entry, rivalEntry string
		apps                    []AppClaim
		rival                   int
	}{
		{"alone", "applinks:*.example.test", "",
			[]AppClaim{claim("a", early, "applinks:*.example.test")}, -1},
		{"a rival's exact entry does not take the screen's wildcard link", "applinks:*.example.test", "applinks:www.shop.example.test",
			[]AppClaim{claim("a", early, "applinks:*.example.test"), claim("b", late, "applinks:www.shop.example.test")}, 1},
		{"of the rivals, the more specific entry is named", "applinks:www.shop.example.test", "applinks:*.shop.example.test",
			[]AppClaim{claim("a", early, "applinks:www.shop.example.test"), claim("b", late, "applinks:*.example.test"), claim("c", early, "applinks:*.shop.example.test")}, 2},
		{"of rivals as specific, the last install is named", "applinks:www.shop.example.test", "applinks:*.example.test",
			[]AppClaim{claim("a", early, "applinks:www.shop.example.test"), claim("b", early, "applinks:*.example.test"), claim("c", late, "applinks:*.example.test")}, 2},
		{"only a rival claims it", "", "applinks:*.example.test",
			[]AppClaim{claim("a", late, "applinks:other.test"), claim("b", early, "applinks:*.example.test")}, 1},
		{"nobody claims it", "", "",
			[]AppClaim{claim("a", early, "applinks:example.test"), claim("b", late, "applinks:other.test")}, -1},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			entry, ok, rival, rivalEntry := UniversalApp(link, tc.apps)
			if ok != (tc.entry != "") || entry.Entry != tc.entry || rival != tc.rival || rivalEntry.Entry != tc.rivalEntry {
				t.Fatalf("screen %q %v, rival %d %q; want %q, %d %q", entry.Entry, ok, rival, rivalEntry.Entry, tc.entry, tc.rival, tc.rivalEntry)
			}
		})
	}
}
