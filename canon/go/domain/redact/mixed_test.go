package redact

import (
	"strings"
	"sync"
	"testing"
)

// REVIEW-1770b B5 and S6, and the same fault in two other places: a step that stands for one of Python's shapes must take no more
// than that shape does, or a later shape no longer finds the next secret's name.
func TestHidingOneValueKeepsTheNextSecretFindable(t *testing.T) {
	t.Parallel()
	const value = "Zq9SECRETx7Kp2Lm4Nw"
	long := strings.Repeat("QmFzZTY0", 17)[:130]
	for name, line := range map[string]string{
		"B5 a Bearer after a glued name":                                            "password:" + long + "{userPassword:Bearer " + value + " tail",
		"B5 a key after a glued name":                                               "api_key=" + long + "/secret_key: " + value + ";",
		"B5 a name with spaced separator":                                           "auth_token=" + long + "\\apikey\t=\t" + value + "&x=1",
		"B5 a key block's first line":                                               "client_secret=" + long + "-----BEGIN PRIVATE KEY-----\nMIIB" + value + "\n-----END PRIVATE KEY-----",
		"a cookie on the next line":                                                 "Cookie: " + strings.Repeat("a", 4100) + " Cookie:\nsid=" + value + " tail",
		"an END line that is not Python's":                                          "-----BEGIN PRIVATE KEY-----\nAAAA\n-----END PGP PRIVATE KEY BLOCK-----\n" + value + "\n-----END PRIVATE KEY-----",
		"two keys on one line":                                                      "-----BEGIN PRIVATE KEY-----\nMIIB\n-----END PRIVATE KEY----- -----BEGIN RSA PRIVATE KEY-----\n" + value + "\n-----END RSA PRIVATE KEY-----",
		"a key inside a key (SEC-2527 F3)":                                          "-----BEGIN PRIVATE KEY-----\nAAAA\n-----BEGIN PRIVATE KEY-----\nBBBB\n-----END PRIVATE KEY-----\n" + value + "\n-----END PRIVATE KEY-----",
		"words over 1000 characters (F2)":                                           "-----BEGIN " + strings.Repeat("X", 996) + "----- RSA PRIVATE KEY-----\nMIIB" + value + "\n-----END RSA PRIVATE KEY-----",
		"a BEGIN with no END before the next key":                                   "-----BEGIN PRIVATE KEY-----\n" + value + "\n-----BEGIN PRIVATE KEY-----\nMIIB\n-----END PRIVATE KEY-----",
		"a body longer than RE2 counts":                                             "-----BEGIN PRIVATE KEY-----\n" + strings.Repeat("QUJD", 2000) + value + "\n-----END PRIVATE KEY-----",
		"128 bytes are not 128 letters":                                             "password:" + strings.Repeat("é", 64) + "{userPassword:Bearer " + value,
		"a quoted value's 128 bytes":                                                "token:'" + strings.Repeat("é", 70) + " passwd:'" + value + "'",
		"S6 a Kelvin sign in a name":                                                "to\u212aen: Bearer " + value,
		"S6 a long s in a name":                                                     "pa\u017f\u017fword: Bearer " + value,
		"S6 a Kelvin sign in a cookie's name":                                       "coo\u212aie:\ntoken=" + value,
		"a key over a cookie's name (SEC-2527-r2 N2)":                               "-----BEGIN PRIVATE KEY-----\nAAAA\n-----BEGIN PRIVATE KEY-----\nBBBB\n-----END PRIVATE KEY-----\nCookie: x -----END PRIVATE KEY----- sid=" + value,
		"a key that joins a cookie's line to the next":                              "Set-Cookie: sid=1234; Path=/',-----BEGIN RSA PRIVATE KEY-----\nMIIBOgIBAAJBAK\n-----END RSA PRIVATE KEY-----' sid=" + value,
		"a key over a PGP block's BEGIN (SEC-2527-r2 N3)":                           "-----BEGIN PGP PRIVATE KEY BLOCK----------BEGIN PRIVATE KEY-----\nAAA\n-----END PRIVATE KEY-----" + value + "-----END PGP PRIVATE KEY BLOCK-----",
		"a key that joins a Kelvin cookie's rest to the next line (SEC-2527-r3 N9)": "coo\u212aie: " + strings.Repeat("a", 5000) + " -----BEGINPRIVATE KEY-----\n-----ENDPRIVATE KEY----- " + value,
		"the old shape's order reads a cookie past a \\r (SEC-2527-r3 N8)":          "Cookie:-----BEGINPRIVATE KEY-----\r-----ENDPRIVATE KEY-----" + value,
		"a cookie window that ends in a URL's user (SEC-2527-r3 N5)":                "-----BEGIN X_Y PRIVATE KEY-----\nAAAA\nCookie: x -----END PRIVATE KEY-----" + strings.Repeat("a", 4064) + "://user:" + value + "@host/",
	} {
		if got := string(Scrub([]byte(line), nil, false)); strings.Contains(got, value) {
			t.Errorf("%s: %q", name, got)
		}
	}
}

// A value longer than Python's shapes read still goes whole, once every shape has had its look at what follows.
func TestALongValueStillGoesWhole(t *testing.T) {
	t.Parallel()
	long, cookie := strings.Repeat("v", 400), strings.Repeat("c", 9000)
	for line, want := range map[string]string{
		"token=" + long + " tail":                                "token=<redacted> tail",
		"token=" + long + "{userPassword:Bearer abcdefgh12 tail": "token=<redacted> tail",
		"token=" + long + "/secret_key: abcdefgh12;tail":         "token=<redacted> <redacted>;tail",
		"token=" + long:                "token=<redacted>",
		"Cookie: " + cookie + "\nnext": "<redacted>\nnext",
		"Cookie: " + cookie + " Cookie:\nsid=abcdefgh\r\nnext":          "<redacted>\r\nnext",
		"token=" + long + "?cookie:" + cookie + " more of it\nnext":     "token=<redacted>\nnext",
		"Cookie: " + strings.Repeat("c", 4096) + "\nnext":               "<redacted>\nnext",
		"token=" + strings.Repeat("v", 128) + " tail":                   "token=<redacted> tail",
		"aCookie: " + strings.Repeat("c", 10) + " Cookie: x=1\nnext\n9": "aCookie: cccccccccc <redacted>\nnext\n9",
	} {
		if got := string(Scrub([]byte(line), nil, false)); got != want {
			t.Errorf("%.80q:\n got  %.200q\n want %.200q", line, got, want)
		}
	}
}

// Scrub from many goroutines at once answers each line as it does alone. Under the race detector this is the check that Scrub
// shares no state between calls; the long Python comparison (parity TestRedactHidesAtLeastWhatPythonHidesOnMixedLines) runs
// without the detector, one goroutine.
func TestScrubFromManyGoroutinesAtOnce(t *testing.T) {
	t.Parallel()
	const value = "Zq9SECRETx7Kp2Lm4Nw"
	lines := []string{
		"password:" + value + " tail", "Authorization: Bearer " + value, "api_key=" + value + "&x=1",
		"-----BEGIN PRIVATE KEY-----\nMIIB" + value + "\n-----END PRIVATE KEY-----", "Cookie: sid=" + value,
		"user 10.1.2.3 mail a@b.example " + value, "https://user:" + value + "@host/", "nothing secret here",
	}
	alone := make([]string, len(lines))
	for i, line := range lines {
		alone[i] = string(Scrub([]byte(line), nil, i%2 == 0))
	}
	var workers sync.WaitGroup
	for range 8 {
		workers.Go(func() {
			for round := range 50 {
				for i, line := range lines {
					if got := string(Scrub([]byte(line), nil, i%2 == 0)); got != alone[i] {
						t.Errorf("round %d line %d: %q at once, %q alone", round, i, got, alone[i])
						return
					}
				}
			}
		})
	}
	workers.Wait()
}
