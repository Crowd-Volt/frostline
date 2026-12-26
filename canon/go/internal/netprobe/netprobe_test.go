package netprobe_test

import (
	"errors"
	"net/netip"
	"slices"
	"strconv"
	"strings"
	"testing"

	"frostline/internal/netprobe"
)

func TestParseEndpointRefusesWhatAProbeNeverTakes(t *testing.T) {
	t.Parallel()
	for _, url := range []string{"file:///tmp/foo", "https://u:p@api.example.test", "https://@api.example.test", "http://api.example.test:65536",
		"http://api.example.test:0", "http://api.example.test:+80", "http://[broken", "https://api.example.test\\@other.example.test",
		"api.example.test", "https:///path", "https://api.example.test/a b", "http://[1.2.3.4]/", "http://[abc]/", "http://[::1]x/",
		"http://api.example.test%2eevil/", "http://" + string(make([]byte, 400)) + "/", "ftp://api.example.test/", "http://a_b:c/",
		"http://.../", "http://api.example.test\u200b/", "http://api.example.test\u00a0/"} {
		if _, err := netprobe.ParseEndpoint(url); !errors.Is(err, netprobe.ErrBackendURL) {
			t.Errorf("%q: %v, want ErrBackendURL", url, err)
		}
	}
}

func TestParseEndpointSpellsTheOriginTheDeviceIsAsked(t *testing.T) {
	t.Parallel()
	for url, want := range map[string][2]string{
		"HTTPS://API.EXAMPLE.TEST.:443/v2#fragment":  {"https://api.example.test", "https://api.example.test/v2"},
		"http://api.example.test:80/health?x=1":      {"http://api.example.test", "http://api.example.test/health?x=1"},
		"https://api.example.test:8443":              {"https://api.example.test:8443", "https://api.example.test:8443"},
		"http://[FD7A:115C:A1E0:0:0:0:0:77]:8447/":   {"http://[fd7a:115c:a1e0::77]:8447", "http://[fd7a:115c:a1e0::77]:8447/"},
		"http://2130706433/":                         {"http://127.0.0.1", "http://127.0.0.1/"},
		"http://0xa9fea9fe/":                         {"http://169.254.169.254", "http://169.254.169.254/"},
		"http://0251.0376.0251.0376/":                {"http://169.254.169.254", "http://169.254.169.254/"},
		"http://169.254.43518/":                      {"http://169.254.169.254", "http://169.254.169.254/"},
		"http://127.1/":                              {"http://127.0.0.1", "http://127.0.0.1/"},
		"http://[::ffff:127.0.0.1]/":                 {"http://[::ffff:7f00:1]", "http://[::ffff:7f00:1]/"},
		"http://[2001:db8:0:0:1:0:0:1]/":             {"http://[2001:db8::1:0:0:1]", "http://[2001:db8::1:0:0:1]/"},
		"https://api.example.test?x=1#frag":          {"https://api.example.test", "https://api.example.test?x=1"},
		"https://api.example.test/path/../x?q#frag":  {"https://api.example.test", "https://api.example.test/path/../x?q"},
		"http://api.example.test:00080/":             {"http://api.example.test", "http://api.example.test/"},
		"http://K.example.test/":                     {"http://k.example.test", "http://k.example.test/"},
		"https://a.example.test:/":                   {"https://a.example.test", "https://a.example.test/"},
		"http://[::1]:8080/":                         {"http://[::1]:8080", "http://[::1]:8080/"},
		"https://api.example.test/#":                 {"https://api.example.test", "https://api.example.test/"},
		"https://api.example.test/?":                 {"https://api.example.test", "https://api.example.test/"},
		"https://API.example.test/Mixed/Case?Q=V":    {"https://api.example.test", "https://api.example.test/Mixed/Case?Q=V"},
		"https://api.example.test:443/a?b=c&d=e#f#g": {"https://api.example.test", "https://api.example.test/a?b=c&d=e"},
	} {
		endpoint, err := netprobe.ParseEndpoint(url)
		if err != nil {
			t.Errorf("%q: %v", url, err)
			continue
		}
		if endpoint.Origin() != want[0] || endpoint.URL() != want[1] {
			t.Errorf("%q: origin %q, url %q; want %q, %q", url, endpoint.Origin(), endpoint.URL(), want[0], want[1])
		}
	}
}

func class(t *testing.T, url string) netprobe.Class {
	t.Helper()
	endpoint, err := netprobe.ParseEndpoint(url)
	if err != nil {
		t.Fatalf("%q: %v", url, err)
	}
	return netprobe.Classify(endpoint.Host)
}

func TestMetadataAndServiceAddressesAreBlockedInEveryEncoding(t *testing.T) {
	t.Parallel()
	for _, url := range []string{"http://169.254.169.254/latest", "http://2852039166/", "http://0xa9fea9fe/", "http://169.254.43518/",
		"http://0251.0376.0251.0376/", "http://[fd00:ec2::254]/", "http://[fd20:ce::254]/", "http://[fd00:c1::a9fe:a9fe]/", "http://[::ffff:169.254.169.254]/", "http://[64:ff9b::a9fe:a9fe]/",
		"http://100.100.100.200/", "http://100.100.100.100/", "http://100.100.100.0/", "http://100.100.100.255:8080/", "http://1684300900/",
		"http://0x64646464/", "http://0144.0144.0144.0144/", "http://[fd7a:115c:a1e0::53]/", "http://[::ffff:100.100.100.100]/",
		"http://[64:ff9b::6464:6464]/", "http://168.63.129.16/", "http://[ff02::1]/", "http://Metadata.Google.Internal./", "http://instance-data/",
		"http://[::10.0.0.1]/", "http://[::]/", "http://0.0.0.0/", "http://224.0.0.1/", "http://240.0.0.1/", "http://1/", "http://metadata.goog/"} {
		if got := class(t, url); got != netprobe.Blocked {
			t.Errorf("%s is class %d, want blocked", url, got)
		}
	}
}

func TestPrivateLoopbackAndTailnetNeedTheAdministrator(t *testing.T) {
	t.Parallel()
	for _, url := range []string{"http://10.1.2.3:8080/", "http://192.168.0.5/", "http://100.64.7.92/", "http://[fd12:3456::1]/", "http://127.0.0.1:18081/health",
		"http://[::1]:8080/", "http://localhost:3000/", "http://[::ffff:127.0.0.1]/", "http://169.254.1.2/", "http://[fe80::1]/", "http://2130706433/",
		"http://0x7f.1/", "http://0177.0.0.1/", "http://127.1/", "http://[::ffff:7f00:1]/", "http://0xa000001/", "http://10.1/", "http://3232235777/",
		"http://[::ffff:10.0.0.1]/", "http://[64:ff9b::a00:1]/", "http://100.101.102.103:8443", "http://100.90.1.2:22", "http://100.64.0.1",
		"http://100.127.255.254", "http://[fd7a:115c:a1e0::5]:5252", "http://[fd7a:115c:a1e0:ab12::2]", "http://[::ffff:100.90.1.2]:22",
		"http://[64:ff9b::645a:102]:22", "http://1681915904/", "http://[fec0::1]/", "http://198.18.0.1/"} {
		if got := class(t, url); got != netprobe.Restricted {
			t.Errorf("%s is class %d, want restricted", url, got)
		}
	}
	for _, url := range []string{"https://api.example.test/", "http://8.8.8.8/", "https://[2606:4700:4700::1111]/", "http://[::ffff:8.8.8.8]/",
		"http://192.0.0.9/", "http://[2001:20::1]/", "http://metadata.example.test/", "http://localhost.example.test/"} {
		if got := class(t, url); got != netprobe.Public {
			t.Errorf("%s is class %d, want public", url, got)
		}
	}
}

func TestAdminOriginsListsOnlyAWholeCleanFile(t *testing.T) {
	t.Parallel()
	got := netprobe.AdminOrigins([]byte("# the lab backend\n\nhttp://10.1.2.3:8080\r\nhttps://API.example.test:443/\nhttp://100.101.102.103:8443\n"))
	for _, want := range []string{"http://10.1.2.3:8080", "https://api.example.test", "http://100.101.102.103:8443"} {
		if _, ok := got[want]; !ok {
			t.Errorf("%q is not listed: %v", want, got)
		}
	}
	for name, text := range map[string]string{"a path": "http://10.1.2.3:8080/health\n", "a query": "http://10.1.2.3/?x\n", "a fragment": "http://10.1.2.3/#x\n",
		"bad line": "http://10.1.2.3\nnot a url\n", "non ascii": "http://10.1.2.3\n# é\nhttp://café.example.test\n", "credentials": "http://u:p@10.1.2.3\n",
		"too big": string(make([]byte, netprobe.MaxAdminBytes+1)), "a comment past ASCII": "# caf\u00e9\nhttp://10.1.2.3\n"} {
		if got := netprobe.AdminOrigins([]byte(text)); len(got) != 0 {
			t.Errorf("%s: a file with one bad line listed %v", name, got)
		}
	}
}

const trie = `Local:
  +-- 0.0.0.0/0 3 0 5
     |-- 0.0.0.0
        /0 universe UNICAST
     +-- 10.0.0.0/8 2 0 2
        |-- 10.2.3.4
           /32 host LOCAL
     +-- 100.64.0.0/10 2 0 2
        |-- 100.101.102.103
           /32 host LOCAL
        |-- 100.101.102.200
           /32 link UNICAST
     +-- 127.0.0.0/8 2 0 2
        |-- 127.0.0.1
           /32 host LOCAL
`

const inet6 = "fd7a115ca1e0ab12000000000000abcd 04 80 00 80 tailscale0\n" +
	"fe800000000000000000000000000001 02 40 20 80 eth0\n" +
	"00000000000000000000000000000001 01 80 10 80 lo\n"

func TestOwnTailnetKeepsOnlyTheBoxsTailnetAddresses(t *testing.T) {
	t.Parallel()
	got, err := netprobe.OwnTailnet([]byte(trie), []byte(inet6), true)
	if err != nil || !slices.Equal(got, []string{"100.101.102.103", "fd7a:115c:a1e0:ab12::abcd"}) {
		t.Fatalf("own addresses = %v, %v", got, err)
	}
	if got, err = netprobe.OwnTailnet([]byte(trie), nil, false); err != nil || !slices.Equal(got, []string{"100.101.102.103"}) {
		t.Fatalf("a kernel with no IPv6: %v, %v", got, err)
	}
}

func TestOwnTailnetRefusesAFileCutShortAndMoreAddressesThanTheDeviceCanBeTold(t *testing.T) {
	t.Parallel()
	for name, fib := range map[string]string{"empty": "", "no local entry": "        |-- 10.2.3.4\n           /32 link UNICAST\n"} {
		if got, err := netprobe.OwnTailnet([]byte(fib), nil, false); !errors.Is(err, netprobe.ErrOwnAddresses) || got != nil {
			t.Errorf("%s: %v, %v; a real fib_trie always holds a local address", name, got, err)
		}
	}
	var many strings.Builder
	for i := range netprobe.MaxOwnAddresses + 1 {
		many.WriteString("        |-- 100.101.102." + strconv.Itoa(10+i) + "\n           /32 host LOCAL\n")
	}
	if got, err := netprobe.OwnTailnet([]byte(many.String()), nil, false); !errors.Is(err, netprobe.ErrOwnAddresses) || got != nil {
		t.Errorf("one address more than the device can be told: %v, %v", got, err)
	}
}

// REVIEW-1794 N1: an unreadable list of the box's own addresses must refuse the probe, never shorten the list.
func TestOwnTailnetFailsClosedOnALineItCannotRead(t *testing.T) {
	t.Parallel()
	for name, c := range map[string]struct {
		fib, inet6 string
		haveInet6  bool
	}{
		"fib names no address": {"        |-- not-an-address\n           /32 host LOCAL\n", "", true},
		"fib has no name":      {"           /32 host LOCAL\n", "", true},
		"fib names a v6":       {"        |-- ::1\n           /32 host LOCAL\n", "", true},
		"inet6 too short":      {trie, "fd7a115c 04 80 00 80 tailscale0\n", true},
		"inet6 not hex":        {trie, "zz7a115ca1e0ab12000000000000abcd 04 80 00 80 tailscale0\n", true},
	} {
		got, err := netprobe.OwnTailnet([]byte(c.fib), []byte(c.inet6), c.haveInet6)
		if !errors.Is(err, netprobe.ErrOwnAddresses) || got != nil {
			t.Errorf("%s: %v, %v; want ErrOwnAddresses and no list", name, got, err)
		}
	}
}

func TestIsOwnSeesEveryWayToWriteAnAddress(t *testing.T) {
	t.Parallel()
	own := []string{"100.101.102.103", "fd7a:115c:a1e0::77"}
	for _, url := range []string{"http://100.101.102.103:8447/", "https://[fd7a:115c:a1e0::77]/", "http://[::ffff:100.101.102.103]/", "http://[64:ff9b::6465:6667]/",
		"http://1684366951/", "http://0x64656667/"} {
		endpoint, err := netprobe.ParseEndpoint(url)
		ip, found := netprobe.Address(endpoint.Host)
		if err != nil || !found || !netprobe.IsOwn(ip, own) {
			t.Errorf("%s is not seen as the box's own address: %v %v", url, err, found)
		}
	}
	if ip := netip.MustParseAddr("100.101.102.104"); netprobe.IsOwn(ip, own) {
		t.Error("another tailnet machine is not the box")
	}
}

func TestObservedNeedsAnHTTPOriginRecordOfTheTarget(t *testing.T) {
	t.Parallel()
	log := []byte("{\"kind\":\"http-failure\",\"url\":\"https://api.example.test\"}\n" +
		"{\"kind\":\"http-origin\",\"origin\":\"https://other.example.test\"}\r\n" +
		"{\"kind\":\"http-origin\",\"origin\":\"HTTPS://API.example.test.:443/v2#f\"}\n")
	if !netprobe.Observed(log, "https://api.example.test") {
		t.Error("an http-origin record of the origin is not seen")
	}
	for _, target := range []string{"https://api.example.test:8443", "http://api.example.test", "https://third.example.test"} {
		if netprobe.Observed(log, target) {
			t.Errorf("%s was never reached", target)
		}
	}
	if netprobe.Observed([]byte("{\"kind\":\"http-failure\",\"url\":\"https://api.example.test\",\"note\":\"http-origin\"}\n"), "https://api.example.test") {
		t.Error("a failure that mentions the word is not a record")
	}
	if netprobe.Observed([]byte("{\"kind\":\"http-origin\",\"origin\":5}\n{\"kind\":\"http-origin\",\"origin\":null}\n"), "https://api.example.test") {
		t.Error("a record with no origin text matched")
	}
	if netprobe.Observed([]byte("{\"KIND\":\"http-origin\",\"Origin\":\"https://api.example.test\"}\n"), "https://api.example.test") {
		t.Error("keys are exact: KIND is not kind")
	}
	long := append([]byte("{\"kind\":\"http-origin\",\"origin\":\"https://api.example.test\",\"pad\":\""), make([]byte, 1100)...)
	if netprobe.Observed(append(long, []byte("\"}\n")...), "https://api.example.test") {
		t.Error("a line over 1024 bytes is never a record")
	}
}
