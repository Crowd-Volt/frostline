package servebox

import (
	"errors"
	"fmt"
	"net"
	"net/netip"
	"slices"
	"strconv"
	"strings"
)

// DefaultPort is the port of a single-user box's serve (design §4: 7401–7499 are the per-member ports the arbiter
// assigns).
const DefaultPort = 7400

// ErrListen reports an address serve will not listen on.
var ErrListen = errors.New("serve: listen address")

// Listen is where serve listens and how exposed that is.
type Listen struct {
	Addr netip.AddrPort
	// Exposed reports an address that is neither loopback, a private network nor the tailnet: the box answers anyone who can
	// reach it. It needs --i-understand-public, and serve warns about it when it starts (Warning).
	Exposed bool
	// Tailnet reports a tailnet address (100.64.0.0/10 or fd7a:115c:a1e0::/48) that sits on a tailscale* interface. The same
	// ranges elsewhere are not the tailnet: 100.64.0.0/10 is also carrier-grade NAT and some clouds' private networks.
	Tailnet bool
}

// Warning is what serve logs when it starts listening on l, or "" for loopback and the tailnet. A private, unique local
// (fc00::/7) or link-local address needs no flag, but it is not proof that only the private network reaches it: on a cloud
// VM the NIC's private address is the target of the public address's 1:1 NAT.
func (l Listen) Warning() string { return l.warning(fmt.Sprintf("port %d", l.Addr.Port())) }

// BoxWarning is Warning for every member's serve of a team box, which all listen on this address, each on its own port.
func (l Listen) BoxWarning() string {
	return l.warning(fmt.Sprintf("ports %d to %d", FirstMemberPort, LastMemberPort))
}

func (l Listen) warning(ports string) string {
	a := l.Addr.Addr().Unmap()
	switch {
	case l.Exposed:
		return fmt.Sprintf("serve listens on %s, which answers anyone who can reach this box (--i-understand-public)", a)
	case l.Tailnet || a.IsLoopback():
		return ""
	case a.IsPrivate() || a.IsLinkLocalUnicast():
		return fmt.Sprintf("serve listens on the private address %s: on a cloud VM a private address can be reachable from the "+
			"internet through the public address's 1:1 NAT; keep %s closed in the cloud firewall (or security group)", a, ports)
	}
	return ""
}

// Usage is the serve command's options.
const Usage = "frostline serve [--listen IP:PORT] [--i-understand-public]"

// ParseArgs reads the options of `frostline serve` (the words after it) into a ListenInput on this box's interfaces; an error
// is a usage message.
func ParseArgs(args []string) (ListenInput, error) {
	in := ListenInput{Interfaces: SystemInterfaces}
	for i := 0; i < len(args); i++ {
		arg := args[i]
		switch {
		case arg == "--i-understand-public":
			in.Public = true
		case arg == "--listen" && i+1 < len(args):
			i++
			in.Spec = args[i]
		case strings.HasPrefix(arg, "--listen="):
			in.Spec = strings.TrimPrefix(arg, "--listen=")
		default:
			return ListenInput{}, errors.New("unknown option " + arg)
		}
	}
	return in, nil
}

// ListenInput is what the caller gave and what the box offers.
type ListenInput struct {
	// Interfaces lists the box's interface addresses by interface name; production reads net.Interfaces.
	Interfaces func() (map[string][]netip.Addr, error)
	// Spec is --listen ("IP:PORT", "[::1]:7400", or "IP" for the default port); empty picks the default address.
	Spec string
	// Public is --i-understand-public.
	Public bool
	// Port is the member's assigned port on a team box (MemberPort); 0 means a single-user box, which serves DefaultPort and
	// may name any port. With a Port, an explicit --listen must name that very port.
	Port int
}

var (
	tailnet4 = netip.MustParsePrefix("100.64.0.0/10")
	tailnet6 = netip.MustParsePrefix("fd7a:115c:a1e0::/48")
)

// ResolveListen picks the listen address. With no spec it is the box's tailnet address when there is one (an address in
// 100.64.0.0/10 or fd7a:115c:a1e0::/48 on a tailscale* interface), else loopback. Only an explicit --listen opens any other
// address, and an exposed one also needs --i-understand-public. A host name is refused: the listener must not depend on
// resolution.
func ResolveListen(in ListenInput) (Listen, error) {
	port := DefaultPort
	if in.Port != 0 {
		port = in.Port
	}
	if in.Spec == "" {
		return defaultListen(in.Interfaces, port)
	}
	addr, err := parseSpec(in.Spec, port)
	if err != nil {
		return Listen{}, err
	}
	if in.Port != 0 && int(addr.Port()) != in.Port {
		return Listen{}, fmt.Errorf("%w %s: this account's port is %d (an administrator assigns ports with `team add`)", ErrListen, addr, in.Port)
	}
	tail := onTailscale(in.Interfaces, addr.Addr())
	l := Listen{Addr: addr, Exposed: exposed(addr.Addr(), tail), Tailnet: tail}
	if l.Exposed && !in.Public {
		if a := addr.Addr(); tailnet4.Contains(a) || tailnet6.Contains(a) { // most often a tailnet address whose interface is not up
			return Listen{}, fmt.Errorf("%w %s is in the tailnet's range, but no tailscale interface of this box has it: is tailscaled up "+
				"(tailscale status)? Off tailscale this range is carrier-grade NAT or a cloud network, which answers anyone who can reach "+
				"this box: only then add --i-understand-public", ErrListen, addr)
		}
		return Listen{}, fmt.Errorf("%w %s answers anyone who can reach this box: bind a tailnet or loopback address, or add --i-understand-public", ErrListen, addr)
	}
	return l, nil
}

func parseSpec(spec string, defaultPort int) (netip.AddrPort, error) {
	if addr, err := netip.ParseAddr(strings.Trim(spec, "[]")); err == nil {
		return netip.AddrPortFrom(addr.Unmap(), uint16(defaultPort)), nil //nolint:gosec // G115: a port
	}
	host, port, err := net.SplitHostPort(spec)
	if err != nil {
		return netip.AddrPort{}, fmt.Errorf("%w %q: --listen takes an IP address and a port (127.0.0.1:7400), not a host name", ErrListen, spec)
	}
	addr, aerr := netip.ParseAddr(host)
	n, perr := strconv.Atoi(port)
	if aerr != nil || perr != nil || n < 1 || n > 65535 {
		return netip.AddrPort{}, fmt.Errorf("%w %q: --listen takes an IP address and a port (127.0.0.1:7400), not a host name", ErrListen, spec)
	}
	return netip.AddrPortFrom(addr.Unmap(), uint16(n)), nil //nolint:gosec // G115: checked above
}

// exposed is an address that is neither loopback, a private network (fc00::/7 includes the tailnet's IPv6 range), link-local nor
// an address of a tailscale interface: 100.64.0.0/10 on any other interface is carrier-grade NAT or a cloud's network.
func exposed(a netip.Addr, tailnet bool) bool {
	return !a.IsLoopback() && !a.IsPrivate() && !a.IsLinkLocalUnicast() && !tailnet
}

// onTailscale reports a tailnet address that sits on a tailscale* interface of the box (the rule defaultListen picks by).
func onTailscale(interfaces func() (map[string][]netip.Addr, error), a netip.Addr) bool {
	if interfaces == nil || (!tailnet4.Contains(a) && !tailnet6.Contains(a)) {
		return false
	}
	byName, err := interfaces()
	if err != nil {
		return false
	}
	for name, addrs := range byName {
		if strings.HasPrefix(name, "tailscale") && slices.Contains(addrs, a) {
			return true
		}
	}
	return false
}

func defaultListen(interfaces func() (map[string][]netip.Addr, error), port int) (Listen, error) {
	if interfaces != nil {
		if byName, err := interfaces(); err == nil {
			for name, addrs := range byName {
				if !strings.HasPrefix(name, "tailscale") {
					continue
				}
				for _, a := range addrs {
					if tailnet4.Contains(a) || tailnet6.Contains(a) {
						return Listen{Addr: netip.AddrPortFrom(a, uint16(port)), Tailnet: true}, nil //nolint:gosec // G115: a port
					}
				}
			}
		}
	}
	return Listen{Addr: netip.AddrPortFrom(netip.MustParseAddr("127.0.0.1"), uint16(port))}, nil //nolint:gosec // G115: a port
}

// SystemInterfaces reads the box's interface addresses.
func SystemInterfaces() (map[string][]netip.Addr, error) {
	ifaces, err := net.Interfaces()
	if err != nil {
		return nil, fmt.Errorf("serve: interfaces: %w", err)
	}
	out := make(map[string][]netip.Addr, len(ifaces))
	for i := range ifaces {
		addrs, aerr := ifaces[i].Addrs()
		if aerr != nil {
			continue
		}
		for _, a := range addrs {
			if p, perr := netip.ParsePrefix(a.String()); perr == nil {
				out[ifaces[i].Name] = append(out[ifaces[i].Name], p.Addr())
			}
		}
	}
	return out, nil
}
