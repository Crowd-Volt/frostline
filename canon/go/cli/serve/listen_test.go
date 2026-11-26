package serve

import (
	"errors"
	"net/netip"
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
	tail := ifaces(map[string][]string{"eth0": {"10.1.2.3", "100.64.9.9"}, "tailscale0": {"100.101.102.103", "2001:db8::a:1"}})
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
		"a tailnet v6 address":             {in: ListenInput{Spec: "[2001:db8::a:1]:7400"}, want: "[2001:db8::a:1]:7400"},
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
