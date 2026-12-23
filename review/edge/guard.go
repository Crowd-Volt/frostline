package main

import (
	"bytes"
	"errors"
	"fmt"
	"net"
	"net/http"
	"net/netip"
	"regexp"
	"strings"
)

// authedField marks a reply of the canvas server to a request whose token it checked and found good. It is the only thing that
// makes a browser's connection trusted here (admit). The edge takes it off every reply, so no page sees it, and off every
// request, so no page can send it on.
const authedField = "X-Frostline-Authed"

var tailnet = netip.MustParsePrefix("100.64.0.0/10")

// checkListen says why the edge may not listen on addr: loopback always; a tailnet address (100.64.0.0/10) only when asked;
// never a name, a public, private (RFC 1918) or unspecified address. The token and every screen cross this socket in clear.
func checkListen(addr string, onTailnet bool) error {
	host, _, err := net.SplitHostPort(addr)
	if err != nil {
		return err
	}
	ip, err := netip.ParseAddr(host)
	if err != nil || ip.Zone() != "" {
		return errors.New("-listen takes an address, not a name")
	}
	ip = ip.Unmap()
	switch {
	case ip.IsLoopback():
		return nil
	case onTailnet && ip.Is4() && tailnet.Contains(ip):
		return nil
	case onTailnet:
		return errors.New("-listen-tailnet takes a tailnet address (100.64.0.0/10) only")
	}
	return errors.New("-listen takes a loopback address; a tailnet one (100.64.0.0/10) with -listen-tailnet; never another")
}

// checkUpstream refuses an -upstream that another account could take. A name may resolve first to an address the canvas
// server does not bind: localhost is [::1] first, while live.py holds 127.0.0.1 only, and [::1] at that port is free for any
// account. A relay there gives live.py its own name, so it proves and the mark checks, and it is handed the page's token and
// input. So TCP takes an address, dialed as given, and never the unspecified one ([::] is dialed as [::1]). An abstract
// unix:@NAME has no file and no mode, so any account may bind it first. A unix:PATH, or an address that forwards to the canvas
// server, must be one only this account can open or bind.
func checkUpstream(addr string) error {
	if path, ok := strings.CutPrefix(addr, "unix:"); ok {
		if path == "" || strings.HasPrefix(path, "@") {
			return errors.New("-upstream unix:PATH takes a socket file in a folder only this account can open: an abstract " +
				"unix:@NAME has no file and no mode, and any account may bind it first")
		}
		return nil
	}
	return checkAddress("-upstream", addr)
}

// checkAddress refuses a HOST:PORT whose host is not an IP literal, or is the unspecified address: what the edge dials, and
// the name it proves the canvas server by (-upstream-host), are the canvas server's own address.
func checkAddress(flagName, addr string) error {
	host, _, err := net.SplitHostPort(addr)
	if err != nil {
		return fmt.Errorf("%s: %w", flagName, err)
	}
	ip, err := netip.ParseAddr(host)
	if err != nil || ip.Zone() != "" {
		return fmt.Errorf("%s takes an address (127.0.0.1:PORT), not a name: a name may lead to an address another account "+
			"can take (localhost to [::1])", flagName)
	}
	if ip.Unmap().IsUnspecified() {
		return fmt.Errorf("%s takes the canvas server's own address, not 0.0.0.0 or [::]: [::] is dialed as [::1], where any "+
			"account may listen", flagName)
	}
	return nil
}

// allowedHosts is every Host header the edge answers: its own address, localhost for loopback, and each name asked for.
// Anything else is a page of another site that a DNS name was made to point here (rebinding), and gets 421.
func allowedHosts(listening string, extra []string) map[string]bool {
	names := map[string]bool{strings.ToLower(listening): true}
	if host, port, err := net.SplitHostPort(listening); err == nil {
		if ip, err := netip.ParseAddr(host); err == nil && ip.Unmap().IsLoopback() {
			names["localhost:"+port] = true
		}
	}
	for _, h := range extra {
		if h = strings.ToLower(strings.TrimSpace(h)); h != "" {
			names[h] = true
		}
	}
	return names
}

// hostOK says whether a request names a host this edge answers. It needs exactly one Host field: two could be read two ways.
func (s *server) hostOK(request *head) bool {
	hosts := request.fields.Values("Host")
	return len(hosts) == 1 && s.hosts[strings.ToLower(strings.TrimSpace(hosts[0]))]
}

// refuseHost answers a request for another host, before any of it goes on.
func refuseHost(c net.Conn) {
	_, _ = c.Write([]byte("HTTP/1.1 421 Misdirected Request\r\nContent-Type: text/plain\r\nContent-Length: 39\r\nConnection: close\r\n\r\n" +
		"This server does not answer that host.\n"))
}

// bearer is the one way a request names its token, here and in the canvas server (live.py BEARER): the characters RFC 6750 gives a
// token, which ours are made of. The edge counts connections by this field's words, and the canvas server judges the token: read
// in two ways, one token would be another one here than there.
var bearer = regexp.MustCompile(`^Bearer [A-Za-z0-9._~+/-]+=*$`)

// misspelled is the status a request is refused with for how it is written, 0 for none: 400 when a line has a carriage return inside
// (the canvas server's parser ends the line there), 401 when it names a token in any way but the one, or two.
func misspelled(h *head) int {
	named := 0
	for i, line := range strings.Split(string(h.raw), "\n") {
		line = strings.TrimSuffix(line, "\r")
		if strings.Contains(line, "\r") {
			return http.StatusBadRequest
		}
		name, value, _ := strings.Cut(line, ":")
		if i == 0 || !strings.EqualFold(strings.TrimSpace(name), "Authorization") {
			continue
		}
		if named++; named > 1 || !bearer.MatchString(strings.TrimLeft(value, " \t")) {
			return http.StatusUnauthorized
		}
	}
	return 0
}

// refuseSpelling answers a request with the status of misspelled, before any of it goes on; a 401 in the canvas server's own words.
func refuseSpelling(c net.Conn, status int) {
	said := ""
	if status == http.StatusUnauthorized {
		said = `{"error": "token", "message": "This link has no valid token."}`
	}
	_, _ = fmt.Fprintf(c, "HTTP/1.1 %d %s\r\nContent-Type: application/json\r\nContent-Length: %d\r\nConnection: close\r\n\r\n%s",
		status, http.StatusText(status), len(said), said)
}

// rewrite is a head as it came, without the fields named (lowercase), and with host as its Host when host is not "". A field
// folded onto a second line is refused: a dropped field's fold would join the field before it.
func rewrite(h *head, host string, drop ...string) ([]byte, error) {
	var b bytes.Buffer
	lines := strings.Split(strings.TrimRight(string(h.raw), "\r\n"), "\n")
	for i, line := range lines {
		line = strings.TrimRight(line, "\r")
		if i > 0 {
			if strings.HasPrefix(line, " ") || strings.HasPrefix(line, "\t") {
				return nil, errors.New("a folded field")
			}
			name, _, _ := strings.Cut(line, ":")
			name = strings.ToLower(strings.TrimSpace(name))
			if (host != "" && name == "host") || containsFold(drop, name) {
				continue
			}
		}
		b.WriteString(line)
		b.WriteString("\r\n")
		if i == 0 && host != "" {
			b.WriteString("Host: " + host + "\r\n")
		}
	}
	b.WriteString("\r\n")
	return b.Bytes(), nil
}

func containsFold(list []string, name string) bool {
	for _, v := range list {
		if strings.EqualFold(v, name) {
			return true
		}
	}
	return false
}
