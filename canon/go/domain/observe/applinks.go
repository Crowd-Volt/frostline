package observe

import (
	"strconv"
	"strings"
	"time"
)

// AppLinksMax is the most associated-domain entries the core takes from the app's observer, and AppLinkEntryMax the longest
// one: a host name is at most 253 bytes, and the prefix, a port and a mode suffix fit in the rest.
const (
	AppLinksMax     = 64
	AppLinkEntryMax = 320
)

// AppLink is one `applinks:` entry of an app's associated-domains entitlement, read into what a link is matched against.
type AppLink struct {
	Entry    string // the entry as the app declares it
	Host     string // lower case, without the wildcard
	Port     string // "" when the entry names none
	Wildcard bool   // `applinks:*.HOST`: HOST's subdomains, not HOST itself
}

// AppLinks keeps the entries of an app's associated-domains entitlement that are universal-link domains
// (`applinks:HOST[:PORT][?mode=MODE]`), in order, at most AppLinksMax of them. The observer in the app reports them, so the
// list is guest-written: anything not exactly that shape is dropped. A mode (developer, managed) is accepted and ignored:
// Frostline matches every mode: it trusts the app's own entitlement and fetches no site association file.
func AppLinks(entries []string) []AppLink {
	out := []AppLink{}
	for _, entry := range entries {
		if len(out) == AppLinksMax {
			break
		}
		if link, ok := appLink(entry); ok {
			out = append(out, link)
		}
	}
	return out
}

func appLink(entry string) (AppLink, bool) {
	if len(entry) > AppLinkEntryMax {
		return AppLink{}, false
	}
	rest, ok := strings.CutPrefix(entry, "applinks:")
	if !ok {
		return AppLink{}, false
	}
	if domain, mode, found := strings.Cut(rest, "?"); found {
		value, isMode := strings.CutPrefix(mode, "mode=")
		if !isMode || !validMode(value) {
			return AppLink{}, false
		}
		rest = domain
	}
	link := AppLink{Entry: entry}
	if host, port, found := strings.Cut(rest, ":"); found {
		if !validPort(port) {
			return AppLink{}, false
		}
		rest, link.Port = host, port
	}
	if host, wild := strings.CutPrefix(rest, "*."); wild {
		rest, link.Wildcard = host, true
	}
	host := strings.ToLower(rest)
	if !validHostName(host) {
		return AppLink{}, false
	}
	link.Host = host
	return link, true
}

func validMode(mode string) bool {
	for _, word := range strings.Split(mode, "+") {
		if word != "developer" && word != "managed" {
			return false
		}
	}
	return true
}

func validPort(port string) bool {
	if port == "" || len(port) > 5 || strings.ContainsFunc(port, func(r rune) bool { return r < '0' || r > '9' }) {
		return false
	}
	n, err := strconv.Atoi(port)
	return err == nil && n >= 1 && n <= 65535
}

// validHostName is a DNS name of at least two labels (ASCII: an internationalized name is in its punycode form), or an IPv4
// address.
func validHostName(host string) bool {
	if strings.Trim(host, "0123456789.") == "" { // all digits: an IPv4 address or nothing (a name's last label is never numeric)
		return validIPv4(host)
	}
	if len(host) > 253 {
		return false
	}
	labels := strings.Split(host, ".")
	if len(labels) < 2 {
		return false
	}
	for _, label := range labels {
		if label == "" || len(label) > 63 || label[0] == '-' || label[len(label)-1] == '-' {
			return false
		}
		for _, c := range label {
			if (c < 'a' || c > 'z') && (c < '0' || c > '9') && c != '-' {
				return false
			}
		}
	}
	return true
}

// validIPv4 is four decimal parts of 0-255, none with a leading zero.
func validIPv4(host string) bool {
	parts := strings.Split(host, ".")
	if len(parts) != 4 {
		return false
	}
	for _, part := range parts {
		n, err := strconv.Atoi(part)
		if err != nil || n > 255 || part == "" || len(part) > 3 || (len(part) > 1 && part[0] == '0') {
			return false
		}
	}
	return true
}

// UniversalLink says which of the app's entries an https link opens the app for, and false when none does (an http link never
// does). Of the entries that match, the most specific one wins, as on a device: an exact host before a wildcard, and a longer
// wildcard before a shorter one. An entry with a port matches a link that names that port; one without matches a link that
// names none or 443.
func UniversalLink(link string, links []AppLink) (AppLink, bool) {
	host, port, ok := httpsHost(link)
	if !ok {
		return AppLink{}, false
	}
	var best AppLink
	found := false
	for _, l := range links {
		if l.Port != port && (l.Port != "" || port != "443") {
			continue
		}
		if !l.Wildcard && host == l.Host || l.Wildcard && strings.HasSuffix(host, "."+l.Host) {
			if !found || moreSpecific(l, best) {
				best, found = l, true
			}
		}
	}
	return best, found
}

func moreSpecific(a, b AppLink) bool {
	if a.Wildcard != b.Wildcard {
		return !a.Wildcard
	}
	return len(a.Host) > len(b.Host)
}

// AppClaim is one installed app's universal-link domains: the entries its observer last reported, after it was installed.
type AppClaim struct {
	Bundle    string
	Installed time.Time // when the app was filed; zero when not known
	Links     []AppLink
}

// UniversalApp matches an https link against the app on the screen (apps[0]) and the other installed apps. Every claim is the app's
// own unverified word (no site association file is fetched), so no other app's claim overrules the screen's app: ok says the
// screen's app claims the link, with the entry that matched. rival is the other app with the strongest claim (the most specific
// entry, then the one installed last), -1 when none claims it; the caller only reports it.
func UniversalApp(link string, apps []AppClaim) (entry AppLink, ok bool, rival int, rivalEntry AppLink) {
	rival = -1
	for i := range apps {
		match, found := UniversalLink(link, apps[i].Links)
		switch {
		case !found:
		case i == 0:
			entry, ok = match, true
		case rival < 0 || claimBeats(&apps[i], match, &apps[rival], rivalEntry):
			rival, rivalEntry = i, match
		}
	}
	return entry, ok, rival, rivalEntry
}

// claimBeats says whether app a's matching entry ea is a stronger claim than app b's eb: the more specific entry, then the later
// install.
func claimBeats(a *AppClaim, ea AppLink, b *AppClaim, eb AppLink) bool {
	if moreSpecific(ea, eb) || moreSpecific(eb, ea) {
		return moreSpecific(ea, eb)
	}
	return a.Installed.After(b.Installed)
}

// httpsHost is an https link's host, lower case, and its port ("443" when it names none); ok is false for any other link.
func httpsHost(link string) (host, port string, ok bool) {
	if LinkScheme(link) != "https" {
		return "", "", false
	}
	rest, isHierarchical := strings.CutPrefix(link[len("https:"):], "//")
	if !isHierarchical {
		return "", "", false
	}
	authority := rest
	if at := strings.IndexAny(rest, "/?#"); at >= 0 {
		authority = rest[:at]
	}
	if at := strings.LastIndex(authority, "@"); at >= 0 {
		authority = authority[at+1:]
	}
	host, port = authority, "443"
	if name, p, found := strings.Cut(authority, ":"); found {
		if !validPort(p) {
			return "", "", false
		}
		host, port = name, p
	}
	host = strings.ToLower(strings.TrimSuffix(host, "."))
	if !validHostName(host) {
		return "", "", false
	}
	return host, port, true
}
