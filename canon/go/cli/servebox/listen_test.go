package servebox

import (
	"errors"
	"net/netip"
	"strings"
	"testing"
)

func ifaces(m map[string][]string) func() (map[string][]netip.Addr, error) {
	return func() (map[string][]netip.Addr, error) {
		out := map[string][]netip.Addr{}
		for name, list := range m {
			for _, a := range list {
				out[name] = append(out[name], netip.MustParseAddr(a))
			}
		}
		return out, nil
	}
}

// The default is the tailnet address of a tailscale interface, else loopback; an address that anyone can reach needs the
// explicit flag; a host name is never resolved.
func TestResolveListen(t *testing.T) {
	tail := ifaces(map[string][]string{"eth0": {"10.1.2.3", "100.64.9.9"}, "tailscale0": {"100.101.102.103", "fd7a:115c:a1e0::5"}})
	for name, c := range map[string]struct {
		want    string
		in      ListenInput
		exposed bool
		fails   bool
	}{
		"default with a tailnet":           {in: ListenInput{Interfaces: tail}, want: "100.101.102.103:7400"},
		"default with no tailscale":        {in: ListenInput{Interfaces: ifaces(map[string][]string{"eth0": {"100.64.9.9"}})}, want: "127.0.0.1:7400"},
		"default with no interfaces":       {in: ListenInput{}, want: "127.0.0.1:7400"},
		"an address alone":                 {in: ListenInput{Spec: "127.0.0.1"}, want: "127.0.0.1:7400"},
		"an address and port":              {in: ListenInput{Spec: "127.0.0.1:7411"}, want: "127.0.0.1:7411"},
		"a bracketed v6 loopback":          {in: ListenInput{Spec: "[::1]:7401"}, want: "[::1]:7401"},
		"a private address":                {in: ListenInput{Spec: "192.168.1.5:7400"}, want: "192.168.1.5:7400"},
		"a tailnet v6 address":             {in: ListenInput{Spec: "[fd7a:115c:a1e0::5]:7400"}, want: "[fd7a:115c:a1e0::5]:7400"},
		"all interfaces refused":           {in: ListenInput{Spec: "0.0.0.0:7400"}, fails: true},
		"all v6 interfaces refused":        {in: ListenInput{Spec: "[::]:7400"}, fails: true},
		"a public address refused":         {in: ListenInput{Spec: "203.0.113.7:7400"}, fails: true},
		"a public address when understood": {in: ListenInput{Spec: "203.0.113.7:7400", Public: true}, want: "203.0.113.7:7400", exposed: true},
		"a host name refused":              {in: ListenInput{Spec: "box.example:7400"}, fails: true},
		"a port out of range":              {in: ListenInput{Spec: "127.0.0.1:70000"}, fails: true},
		"port zero refused":                {in: ListenInput{Spec: "127.0.0.1:0"}, fails: true},
	} {
		got, err := ResolveListen(c.in)
		if c.fails {
			if !errors.Is(err, ErrListen) {
				t.Errorf("%s: %v %v", name, got, err)
			}
			continue
		}
		if err != nil || got.Addr.String() != c.want || got.Exposed != c.exposed {
			t.Errorf("%s: got %v exposed %t, err %v; want %s exposed %t", name, got.Addr, got.Exposed, err, c.want, c.exposed)
		}
	}
}

// Serve warns at start for every address a peer outside the box may reach without the flag (private, unique local and
// link-local, which on a cloud VM can be a public address's NAT target) and for a public one, never for loopback or the
// tailnet. A tailnet range on another interface than tailscale's is not the tailnet: 100.64.0.0/10 is carrier-grade NAT or a
// cloud's network, so it is exposed; fd7a:115c:a1e0::/48 is unique local.
func TestListenWarning(t *testing.T) {
	tail := ifaces(map[string][]string{"eth0": {"192.0.2.4", "100.64.9.9", "fd7a:115c:a1e0::9"}, "tailscale0": {"100.101.102.103", "fd7a:115c:a1e0::5"}})
	for spec, want := range map[string]string{
		"127.0.0.1:7400":           "",
		"[::1]:7400":               "",
		"100.101.102.103:7400":     "",
		"[fd7a:115c:a1e0::5]:7400": "",
		"100.64.9.9:7400":          "answers anyone",
		"100.101.102.104:7400":     "answers anyone",
		"[fd7a:115c:a1e0::9]:7400": "1:1 NAT",
		"192.0.2.4:7400":            "1:1 NAT",
		"172.16.5.5:7400":          "1:1 NAT",
		"192.168.1.10:7400":        "1:1 NAT",
		"[fd00::1]:7400":           "1:1 NAT",
		"169.254.1.1:7400":         "1:1 NAT",
		"[fe80::1]:7400":           "1:1 NAT",
		"[::ffff:192.0.2.4]:7400":   "1:1 NAT",
		"203.0.113.7:7400":         "answers anyone",
		"[2001:db8::7]:7400":       "answers anyone",
	} {
		l, err := ResolveListen(ListenInput{Interfaces: tail, Spec: spec, Public: true})
		if err != nil {
			t.Fatalf("%s: %v", spec, err)
		}
		got := l.Warning()
		if (want == "") != (got == "") || !strings.Contains(got, want) {
			t.Errorf("%s: warning %q, want one with %q", spec, got, want)
		}
		if want == "1:1 NAT" && !strings.Contains(got, "port 7400 closed in the cloud firewall") {
			t.Errorf("%s: warning %q does not say to keep the port closed", spec, got)
		}
		if box := l.BoxWarning(); want == "1:1 NAT" && !strings.Contains(box, "ports 7401 to 7499 closed in the cloud firewall") {
			t.Errorf("%s: box warning %q does not name the members' ports", spec, box)
		}
	}
}

// An explicit tailnet-range IPv4 address needs --i-understand-public unless a tailscale interface holds it, the rule the
// default address is picked by; the default tailnet address is marked as the tailnet.
func TestResolveListenTailnetOnlyOnTailscale(t *testing.T) {
	tail := ifaces(map[string][]string{"eth0": {"100.64.9.9"}, "tailscale0": {"100.101.102.103"}})
	for spec, refused := range map[string]bool{"100.101.102.103:7400": false, "100.64.9.9:7400": true, "100.101.102.104:7400": true} {
		l, err := ResolveListen(ListenInput{Interfaces: tail, Spec: spec})
		if refused != errors.Is(err, ErrListen) || (!refused && (l.Exposed || !l.Tailnet)) {
			t.Errorf("%s: %+v %v, want refused %t", spec, l, err, refused)
		}
		if !refused {
			continue
		}
		if err == nil || !strings.Contains(err.Error(), "--i-understand-public") || !strings.Contains(err.Error(), "is tailscaled up") {
			t.Errorf("%s: refusal %v does not ask about tailscaled before naming the flag", spec, err)
		}
		if l, err = ResolveListen(ListenInput{Interfaces: tail, Spec: spec, Public: true}); err != nil || !l.Exposed || l.Tailnet {
			t.Errorf("%s with the flag: %+v %v, want exposed", spec, l, err)
		}
	}
	if l, err := ResolveListen(ListenInput{Interfaces: tail}); err != nil || !l.Tailnet || l.Warning() != "" {
		t.Errorf("default: %+v %v", l, err)
	}
	if l, err := ResolveListen(ListenInput{Spec: "100.101.102.103:7400"}); !errors.Is(err, ErrListen) {
		t.Errorf("no interfaces read: %+v %v, want refused", l, err)
	}
}
