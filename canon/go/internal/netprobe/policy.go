package netprobe

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"net/netip"
	"slices"
	"strings"
)

// Class is what a host is to a probe.
type Class uint8

// The classes of a host. Public is any name or address the app may already have reached; Restricted is private, loopback,
// link-local, tailnet or localhost (it needs the administrator's line); Blocked is never reached.
const (
	Public Class = iota
	Restricted
	Blocked
)

// MaxOwnAddresses is how many of this box's own tailnet addresses the device is told to refuse.
const MaxOwnAddresses = 8

// MaxAdminBytes bounds the administrator's list of origins.
const MaxAdminBytes = 16 * 1024

// ObservedTailBytes is how much of the end of the device's JS console log is read for an observed origin.
const ObservedTailBytes = 256 * 1024

var (
	metadataHosts = []string{"metadata", "metadata.google.internal", "metadata.goog", "instance-data", "instance-data.ec2.internal",
		"metadata.tencentyun.com", "metadata.platformequinix.com"}
	metadataV4 = mustAddrs("169.254.169.254", "169.254.170.2", "169.254.170.23", "100.100.100.200", "168.63.129.16")
	// AWS, Google and Oracle. The namespace service refuses a device the same addresses (frostline_forward_lease.py CLOUD_V4, CLOUD_V6).
	metadataV6 = mustPrefixes("fd00:ec2::/32", "fd20:ce::254/128", "fd00:c1::a9fe:a9fe/128")
	// tailnetService is Tailscale's own service addresses (MagicDNS and the node's web client): never an app's backend.
	tailnetService = mustPrefixes("100.100.100.0/24", "fd7a:115c:a1e0::53/128")
	// tailnet is where a tailnet host lives: it needs the administrator's line for that exact origin, like any private range.
	tailnet = mustPrefixes("100.64.0.0/10", "fd7a:115c:a1e0::/48")
	nat64   = netip.MustParsePrefix("64:ff9b::/96")

	// The IANA special-purpose registries as Python 3.12's ipaddress holds them: private is any of these and none of the
	// exceptions; global is neither private nor the shared address space.
	privateV4 = mustPrefixes("0.0.0.0/8", "10.0.0.0/8", "127.0.0.0/8", "169.254.0.0/16", "172.16.0.0/12", "192.0.0.0/24",
		"192.0.0.170/31", "192.0.2.0/24", "192.168.0.0/16", "198.18.0.0/15", "198.51.100.0/24", "203.0.113.0/24", "240.0.0.0/4",
		"255.255.255.255/32")
	exceptionsV4 = mustPrefixes("192.0.0.9/32", "192.0.0.10/32")
	sharedV4     = netip.MustParsePrefix("100.64.0.0/10")
	privateV6    = mustPrefixes("::1/128", "::/128", "::ffff:0:0/96", "64:ff9b:1::/48", "100::/64", "2001::/23", "2001:db8::/32",
		"2002::/16", "fc00::/7", "fe80::/10")
	exceptionsV6 = mustPrefixes("2001:1::1/128", "2001:1::2/128", "2001:3::/32", "2001:4:112::/48", "2001:20::/28", "2001:30::/28")
	siteLocalV6  = netip.MustParsePrefix("fec0::/10")
)

func mustPrefixes(texts ...string) []netip.Prefix {
	out := make([]netip.Prefix, len(texts))
	for i, text := range texts {
		out[i] = netip.MustParsePrefix(text)
	}
	return out
}

func mustAddrs(texts ...string) []netip.Addr {
	out := make([]netip.Addr, len(texts))
	for i, text := range texts {
		out[i] = netip.MustParseAddr(text)
	}
	return out
}

func within(ip netip.Addr, prefixes []netip.Prefix) bool {
	return slices.ContainsFunc(prefixes, func(p netip.Prefix) bool { return p.Contains(ip) })
}

// plain is the IPv4 address inside a mapped or NAT64 form, else the address itself.
func plain(ip netip.Addr) netip.Addr {
	if ip.Is4In6() {
		return ip.Unmap()
	}
	if ip.Is6() && nat64.Contains(ip) {
		b := ip.As16()
		return netip.AddrFrom4([4]byte{b[12], b[13], b[14], b[15]})
	}
	return ip
}

// isPrivate is ipaddress's is_private.
func isPrivate(ip netip.Addr) bool {
	if ip.Is4() {
		return within(ip, privateV4) && !within(ip, exceptionsV4)
	}
	return within(ip, privateV6) && !within(ip, exceptionsV6)
}

// Classify says what a host (a name, or an address as ParseEndpoint spells it) is to a probe. The observer enforces the same
// restriction after DNS.
func Classify(host string) Class {
	if slices.Contains(metadataHosts, host) {
		return Blocked
	}
	if host == "localhost" {
		return Restricted
	}
	ip, found := Address(host)
	if !found {
		return Public
	}
	if ip.Is6() && !ip.Is4In6() && !nat64.Contains(ip) {
		b := ip.As16()
		if within(ip, metadataV6) || isCompatible(b) {
			return Blocked
		}
	}
	ip = plain(ip)
	switch {
	case ip.IsUnspecified(), ip.IsMulticast(), within(ip, tailnetService):
		return Blocked
	case ip.Is4() && (slices.Contains(metadataV4, ip) || ip.As4()[0] == 0 || ip.As4()[0] >= 240):
		return Blocked
	}
	global := !isPrivate(ip) && (!ip.Is4() || !sharedV4.Contains(ip))
	if ip.Is6() && siteLocalV6.Contains(ip) {
		global = false
	}
	if global {
		return Public
	}
	return Restricted
}

// isCompatible is 1 < int(ip) < 2**32 for the 16 bytes of an IPv6 address: the deprecated IPv4-compatible form (::a.b.c.d) that
// is neither "::" nor "::1".
func isCompatible(b [16]byte) bool {
	for _, c := range b[:12] {
		if c != 0 {
			return false
		}
	}
	n := uint32(b[12])<<24 | uint32(b[13])<<16 | uint32(b[14])<<8 | uint32(b[15])
	return n > 1
}

// IsTailnet says an address is in the tailnet's ranges.
func IsTailnet(ip netip.Addr) bool { return within(ip, tailnet) }

// IsOwn says ip, in any of its mapped or NAT64 spellings, is one of the addresses the box holds.
func IsOwn(ip netip.Addr, own []string) bool {
	return slices.Contains(own, compressed(plain(ip)))
}

// AdminOrigins is the origins the administrator listed, one per line (blank lines and # comments skipped). A file with one
// bad line lists none: a half-read allow-list would be a wider one than the administrator wrote.
func AdminOrigins(raw []byte) map[string]struct{} {
	if len(raw) > MaxAdminBytes || !isASCII(string(raw)) {
		return nil
	}
	out := map[string]struct{}{}
	for _, line := range splitLines(string(raw)) {
		line = strings.Trim(line, " \t\r\n\v\f\x1c\x1d\x1e\x1f")
		if line == "" || strings.HasPrefix(line, "#") {
			continue
		}
		endpoint, err := ParseEndpoint(line)
		if err != nil || endpoint.Path != "" && endpoint.Path != "/" || endpoint.Query != "" || strings.Contains(line, "#") {
			return nil
		}
		out[endpoint.Origin()] = struct{}{}
	}
	return out
}

func isASCII(text string) bool {
	for i := 0; i < len(text); i++ {
		if text[i] >= 0x80 {
			return false
		}
	}
	return true
}

// splitLines is str.splitlines for ASCII text: \n, \r\n, a lone \r, \v, \f and the separators \x1c to \x1e end a line.
func splitLines(text string) []string {
	text = strings.ReplaceAll(text, "\r\n", "\n")
	return strings.FieldsFunc(text, func(r rune) bool { return r == '\n' || r == '\r' || r == '\v' || r == '\f' || r >= 0x1c && r <= 0x1e })
}

// ErrOwnAddresses is the box's own addresses not being readable. A probe refuses to run without them: they are what the
// device is told never to reach, so a box that cannot say what they are cannot tell a backend from itself.
var ErrOwnAddresses = errors.New("this box's own addresses cannot be read")

// OwnTailnet is the box's own tailnet addresses from /proc/net/fib_trie and /proc/net/if_inet6 (haveInet6 false: the kernel has
// no IPv6, so there is none), sorted by family and value, at most MaxOwnAddresses. A line either file has that does not read
// as an address is an error, never a shorter list: a list read in part would let the box's own address through.
func OwnTailnet(fib, inet6 []byte, haveInet6 bool) ([]string, error) {
	found := map[netip.Addr]struct{}{}
	locals := 0
	last := ""
	for _, line := range strings.Split(string(fib), "\n") {
		line = strings.TrimSpace(line)
		switch {
		case strings.HasPrefix(line, "|--"):
			last = strings.TrimSpace(line[3:])
		case strings.HasPrefix(line, "/32 host LOCAL"):
			ip, err := netip.ParseAddr(last)
			if err != nil || !ip.Is4() {
				return nil, fmt.Errorf("%w: fib_trie names %q", ErrOwnAddresses, last)
			}
			found[ip] = struct{}{}
			locals++
		}
	}
	if locals == 0 {
		// a real fib_trie always holds 127.0.0.1: none means the file was cut short, or is not this box's
		return nil, fmt.Errorf("%w: fib_trie holds no local address", ErrOwnAddresses)
	}
	if haveInet6 {
		for _, line := range strings.Split(string(inet6), "\n") {
			fields := strings.Fields(line)
			if len(fields) == 0 {
				continue
			}
			if len(fields[0]) != 32 {
				return nil, fmt.Errorf("%w: if_inet6 names %q", ErrOwnAddresses, fields[0])
			}
			var b [16]byte
			for i := range b {
				var n byte
				for _, c := range []byte(fields[0][2*i : 2*i+2]) {
					n <<= 4
					switch {
					case c >= '0' && c <= '9':
						n |= c - '0'
					case c >= 'a' && c <= 'f':
						n |= c - 'a' + 10
					case c >= 'A' && c <= 'F':
						n |= c - 'A' + 10
					default:
						return nil, fmt.Errorf("%w: if_inet6 names %q", ErrOwnAddresses, fields[0])
					}
				}
				b[i] = n
			}
			found[netip.AddrFrom16(b)] = struct{}{}
		}
	}
	own := make([]netip.Addr, 0, len(found))
	for ip := range found {
		if IsTailnet(ip) {
			own = append(own, ip)
		}
	}
	slices.SortFunc(own, func(a, b netip.Addr) int {
		if a.Is4() != b.Is4() {
			if a.Is4() {
				return -1
			}
			return 1
		}
		return a.Compare(b)
	})
	if len(own) > MaxOwnAddresses {
		// the device is told at most this many to refuse: one more it was not told would reach the box
		return nil, fmt.Errorf("%w: %d tailnet addresses, at most %d can be refused", ErrOwnAddresses, len(own), MaxOwnAddresses)
	}
	out := []string{}
	for _, ip := range own {
		out = append(out, compressed(ip))
	}
	return out, nil
}

// Observed says the tail of the device's JS console log holds an http-origin record of target. text is the log's last
// ObservedTailBytes (a line cut at the front is already dropped). A line is a record only when it is short, valid JSON and says
// so itself: an origin the app merely mentions is not one it reached.
func Observed(text []byte, target string) bool {
	for _, line := range bytes.FieldsFunc(text, func(r rune) bool { return r == '\n' || r == '\r' }) {
		if len(line) > 1024 || !bytes.Contains(line, []byte("http-origin")) {
			continue
		}
		// exact keys, as Python's dict: Go's decoder into a struct would take "KIND" for "kind"
		var row map[string]json.RawMessage
		var kind, origin string
		if json.Unmarshal(line, &row) != nil || json.Unmarshal(row["kind"], &kind) != nil || kind != "http-origin" ||
			json.Unmarshal(row["origin"], &origin) != nil {
			continue
		}
		if endpoint, err := ParseEndpoint(origin); err == nil && endpoint.Origin() == target {
			return true
		}
	}
	return false
}
