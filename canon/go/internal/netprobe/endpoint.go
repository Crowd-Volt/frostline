// Package netprobe is the rule of `frostline net probe` and of the origins it may reach: which URLs a probe accepts, which
// addresses are never reached, which need the box administrator's line, and which of this box's own addresses are never a
// backend. It is pure: the files it judges are read by the caller (adapters/hostfacts) and handed in as bytes.
//
// It follows frostline_net_probe.py, which it replaces, including what Python's urlsplit and ipaddress do with the odd
// spellings of an address (a number, hex or octal parts), because the device resolves a name the same way the host does.
package netprobe

import (
	"errors"
	"net/netip"
	"strconv"
	"strings"
)

// MaxURLBytes is the longest probe URL.
const MaxURLBytes = 300

// ErrBackendURL is a URL a probe never accepts: not HTTP(S), credentials, a bad port, a bad host, spaces.
var ErrBackendURL = errors.New("invalid backend URL")

// Endpoint is a backend URL in the one form a probe sends: scheme and host lower case, an IP address as it prints, the
// default port left out, credentials and the fragment dropped.
type Endpoint struct {
	Scheme string
	Host   string
	Path   string
	Query  string
	// Port is the explicit port, 0 when the URL names none or names the scheme's own.
	Port int
}

// Authority is host[:port], an IPv6 address in brackets.
func (e Endpoint) Authority() string {
	authority := e.Host
	if strings.Contains(e.Host, ":") {
		authority = "[" + e.Host + "]"
	}
	if e.Port != 0 {
		authority += ":" + strconv.Itoa(e.Port)
	}
	return authority
}

// Origin is scheme://host[:port], the effective port named only when it is not the scheme's own.
func (e Endpoint) Origin() string { return e.Scheme + "://" + e.Authority() }

// URL is the endpoint as the device is asked for it: no credentials, no fragment.
func (e Endpoint) URL() string {
	out := e.Origin()
	if e.Path != "" {
		if !strings.HasPrefix(e.Path, "/") {
			out += "/"
		}
		out += e.Path
	}
	if e.Query != "" {
		out += "?" + e.Query
	}
	return out
}

// split is Python's urlsplit for the part of its grammar a backend URL can have: scheme, netloc, path, query, fragment.
type split struct {
	scheme, netloc, path, query string
}

func isScheme(r byte) bool {
	return r >= 'a' && r <= 'z' || r >= 'A' && r <= 'Z' || r >= '0' && r <= '9' || r == '+' || r == '-' || r == '.'
}

func urlsplit(url string) (split, bool) {
	var out split
	if i := strings.IndexByte(url, ':'); i > 0 && (url[0] >= 'a' && url[0] <= 'z' || url[0] >= 'A' && url[0] <= 'Z') {
		valid := true
		for j := 0; j < i; j++ {
			if !isScheme(url[j]) {
				valid = false
				break
			}
		}
		if valid {
			out.scheme, url = strings.ToLower(url[:i]), url[i+1:]
		}
	}
	if strings.HasPrefix(url, "//") {
		end := len(url)
		for _, delimiter := range "/?#" {
			if at := strings.IndexRune(url[2:], delimiter); at >= 0 && at+2 < end {
				end = at + 2
			}
		}
		out.netloc, url = url[2:end], url[end:]
		hasOpen, hasClose := strings.Contains(out.netloc, "["), strings.Contains(out.netloc, "]")
		if hasOpen != hasClose {
			return split{}, false
		}
	}
	if at := strings.IndexByte(url, '#'); at >= 0 {
		url = url[:at]
	}
	if at := strings.IndexByte(url, '?'); at >= 0 {
		out.query, url = url[at+1:], url[:at]
	}
	out.path = url
	return out, true
}

// hostinfo is Python's SplitResult hostname and port: the host lower-cased, the port text after it (nil when none).
func hostinfo(netloc string) (host string, port *string) {
	_, _, info := cutLast(netloc, '@')
	var rest string
	if _, after, open := strings.Cut(info, "["); open {
		var text string
		host, text, _ = strings.Cut(after, "]")
		_, rest, _ = strings.Cut(text, ":")
	} else {
		host, rest, _ = strings.Cut(info, ":")
	}
	if rest != "" {
		port = &rest
	}
	return strings.ToLower(host), port
}

// cutLast is str.rpartition for one byte: before, the separator found, after.
func cutLast(s string, sep byte) (before string, found bool, after string) {
	if i := strings.LastIndexByte(s, sep); i >= 0 {
		return s[:i], true, s[i+1:]
	}
	return "", false, s
}

// portOf is SplitResult.port: nil for none, an error for text that is not a port number.
func portOf(text *string) (int, bool, error) {
	if text == nil {
		return 0, false, nil
	}
	for _, c := range []byte(*text) {
		if c < '0' || c > '9' {
			return 0, false, ErrBackendURL
		}
	}
	n, err := strconv.Atoi(*text)
	if err != nil || n > 65535 {
		return 0, false, ErrBackendURL
	}
	return n, true, nil
}

// printable says the URL has no backslash, no space of any kind and no control, format or unassigned character.
func printable(url string) bool {
	for _, r := range url {
		if r == '\\' || r == ' ' || !strconv.IsPrint(r) {
			return false
		}
	}
	return true
}

// ParseEndpoint parses the permitted HTTP(S) syntax without keeping credentials or a fragment.
func ParseEndpoint(value string) (Endpoint, error) {
	if len(value) > MaxURLBytes || !printable(value) {
		return Endpoint{}, ErrBackendURL
	}
	parts, ok := urlsplit(value)
	if !ok {
		return Endpoint{}, ErrBackendURL
	}
	host, text := hostinfo(parts.netloc)
	port, hasPort, err := portOf(text)
	if err != nil {
		return Endpoint{}, err
	}
	if parts.scheme != "http" && parts.scheme != "https" || strings.Contains(parts.netloc, "@") || hasPort && port == 0 || host == "" ||
		strings.Contains(host, "%") {
		return Endpoint{}, ErrBackendURL
	}
	if strings.Contains(parts.netloc, "[") {
		if ip, ok := parseIP(host); !ok || !ip.Is6() || !bracketed(parts.netloc) {
			return Endpoint{}, ErrBackendURL
		}
	}
	if !strings.Contains(host, ":") && !validName(host) {
		return Endpoint{}, ErrBackendURL
	}
	host = strings.TrimRight(host, ".")
	if host == "" {
		return Endpoint{}, ErrBackendURL
	}
	if ip, found := Address(host); found {
		host = compressed(ip)
	}
	out := Endpoint{Scheme: parts.scheme, Host: host, Path: parts.path, Query: parts.query}
	if hasPort && port != map[string]int{"https": 443, "http": 80}[parts.scheme] {
		out.Port = port
	}
	return out, nil
}

// bracketed is `\[[^\[\]]+\](?::[0-9]+)?` matched against the whole netloc.
func bracketed(netloc string) bool {
	if !strings.HasPrefix(netloc, "[") {
		return false
	}
	end := strings.IndexByte(netloc, ']')
	if end < 2 || strings.ContainsAny(netloc[1:end], "[]") {
		return false
	}
	rest := netloc[end+1:]
	if rest == "" {
		return true
	}
	if !strings.HasPrefix(rest, ":") || len(rest) == 1 {
		return false
	}
	for _, c := range []byte(rest[1:]) {
		if c < '0' || c > '9' {
			return false
		}
	}
	return true
}

// validName is `[a-z0-9._-]{1,253}` matched against the whole host.
func validName(host string) bool {
	if host == "" || len(host) > 253 {
		return false
	}
	for _, c := range []byte(host) {
		if (c < 'a' || c > 'z') && (c < '0' || c > '9') && c != '.' && c != '_' && c != '-' {
			return false
		}
	}
	return true
}

// parseIP is ipaddress.ip_address of a host with no zone.
func parseIP(host string) (netip.Addr, bool) {
	ip, err := netip.ParseAddr(host)
	if err != nil || ip.Zone() != "" {
		return netip.Addr{}, false
	}
	return ip, true
}

// Address is a host as an IP address: strict dotted or colon text, or any spelling inet_aton takes (one number, hex or octal
// parts), which is how the device's own resolver reads a name that looks like one.
func Address(host string) (netip.Addr, bool) {
	if ip, ok := parseIP(host); ok {
		return ip, true
	}
	if ip, ok := inetAton(host); ok {
		return ip, true
	}
	return netip.Addr{}, false
}

// inetAton is glibc's inet_aton for text without trailing characters: one to four parts, each a decimal, 0x hex or 0 octal
// number; the last part fills the bytes the others leave.
func inetAton(text string) (netip.Addr, bool) {
	parts := strings.Split(text, ".")
	if len(parts) == 0 || len(parts) > 4 {
		return netip.Addr{}, false
	}
	values := make([]uint64, len(parts))
	for i, part := range parts {
		base, digits := 10, part
		switch {
		case len(part) > 1 && part[0] == '0' && (part[1] == 'x' || part[1] == 'X'):
			base, digits = 16, part[2:]
		case len(part) > 1 && part[0] == '0':
			base, digits = 8, part[1:]
		}
		if part == "" || base == 16 && digits == "" {
			return netip.Addr{}, false
		}
		n, err := strconv.ParseUint(digits, base, 32)
		if err != nil {
			return netip.Addr{}, false
		}
		values[i] = n
	}
	last := len(values) - 1
	var word uint64
	for i := range last {
		if values[i] > 255 {
			return netip.Addr{}, false
		}
		word |= values[i] << (8 * (3 - i))
	}
	if values[last] >= 1<<(8*(4-last)) {
		return netip.Addr{}, false
	}
	word |= values[last]
	return netip.AddrFrom4([4]byte{byte(word >> 24), byte(word >> 16), byte(word >> 8), byte(word)}), true
}

// compressed is IPv6Address.compressed / IPv4Address.compressed: lower case, the longest run of zero groups as "::", an
// IPv4-mapped address in groups.
func compressed(ip netip.Addr) string {
	if ip.Is4() {
		return ip.String()
	}
	b := ip.As16()
	var groups [8]uint16
	for i := range groups {
		groups[i] = uint16(b[2*i])<<8 | uint16(b[2*i+1])
	}
	bestAt, bestLen := -1, 1 // a run of one group is never compressed
	for i := 0; i < 8; {
		if groups[i] != 0 {
			i++
			continue
		}
		j := i
		for j < 8 && groups[j] == 0 {
			j++
		}
		if j-i > bestLen {
			bestAt, bestLen = i, j-i
		}
		i = j
	}
	var out strings.Builder
	for i := 0; i < 8; i++ {
		if i == bestAt {
			out.WriteString("::")
			i += bestLen - 1
			continue
		}
		if out.Len() != 0 && !strings.HasSuffix(out.String(), ":") {
			out.WriteByte(':')
		}
		out.WriteString(strconv.FormatUint(uint64(groups[i]), 16))
	}
	return out.String()
}
