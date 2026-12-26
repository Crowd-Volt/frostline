package conditions

import (
	"context"
	"errors"
	"net"
	"net/netip"
	"testing"
)

// The relay dials from beside the device, where no wall is: a name of the app's choosing leads it to no server of this machine when the
// device has a localhost of its own, and to one as before when it has not.
func TestAWalledDevicesRelayReachesNothingOfThisMachine(t *testing.T) {
	l, err := (&net.ListenConfig{}).Listen(t.Context(), "tcp", ":0")
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = l.Close() }()
	port := l.Addr().(*net.TCPAddr).Port //nolint:forcetypeassert // a TCP listener's
	names := []string{"127.0.0.1", "127.0.0.2", "::ffff:127.0.0.1", "::1"}
	addresses, err := net.InterfaceAddrs()
	if err != nil {
		t.Fatal(err)
	}
	for _, a := range addresses {
		if ip, ok := a.(*net.IPNet); ok && !ip.IP.IsLinkLocalUnicast() {
			names = append(names, ip.IP.String())
		}
	}
	for _, walled := range []bool{false, true} {
		relay := NewRelay()
		if walled {
			relay.Wall(thisMachine)
		}
		reached := 0
		for _, name := range names {
			relay.resolve = func(context.Context, string, string) ([]netip.Addr, error) {
				return []netip.Addr{netip.MustParseAddr(name)}, nil
			}
			c, err := relay.dialHost(t.Context(), "inside.example.test", port)
			if err == nil {
				reached++
				_ = c.Close()
			}
			if walled && !errors.Is(err, errMachine) {
				t.Errorf("%s, with a localhost of its own: %v", name, err)
			}
		}
		if !walled && reached < 2 {
			t.Errorf("without one it reached %d of %v", reached, names)
		}
	}
	relay, noRoutes := NewRelay(), errors.New("no routes")
	relay.Wall(func() ([]netip.Prefix, error) { return nil, noRoutes })
	relay.resolve = func(context.Context, string, string) ([]netip.Addr, error) {
		return []netip.Addr{netip.MustParseAddr("192.0.2.1")}, nil
	}
	if _, err := relay.dialHost(t.Context(), "outside.example.test", port); !errors.Is(err, noRoutes) {
		t.Errorf("a relay that cannot tell what is this machine dialled: %v", err)
	}
}
