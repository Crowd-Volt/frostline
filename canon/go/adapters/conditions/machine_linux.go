package conditions

import (
	"fmt"
	"net/netip"
	"syscall"
)

// thisMachine is every address that ends at this machine: what the kernel's routes say, so also a range that is routed here and no
// interface has.
func thisMachine() ([]netip.Prefix, error) {
	raw, err := syscall.NetlinkRIB(syscall.RTM_GETROUTE, syscall.AF_UNSPEC)
	if err != nil {
		return nil, fmt.Errorf("the kernel's routes: %w", err)
	}
	messages, err := syscall.ParseNetlinkMessage(raw)
	if err != nil {
		return nil, fmt.Errorf("the kernel's routes: %w", err)
	}
	var out []netip.Prefix
	for i := range messages {
		m := &messages[i]
		if m.Header.Type != syscall.RTM_NEWROUTE || len(m.Data) < syscall.SizeofRtMsg {
			continue
		}
		switch m.Data[7] { // rtm_type
		case syscall.RTN_LOCAL, syscall.RTN_BROADCAST, syscall.RTN_ANYCAST:
		default:
			continue
		}
		attributes, err := syscall.ParseNetlinkRouteAttr(m)
		if err != nil {
			return nil, fmt.Errorf("the kernel's routes: %w", err)
		}
		for _, a := range attributes {
			if a.Attr.Type != syscall.RTA_DST {
				continue
			}
			if addr, ok := netip.AddrFromSlice(a.Value); ok {
				out = append(out, netip.PrefixFrom(addr, int(m.Data[1]))) // rtm_dst_len
			}
		}
	}
	return out, nil
}
