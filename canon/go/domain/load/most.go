package load

import "fmt"

// How many devices one account may have up. The memory floor alone (MemReserve) lets a box be filled until little more than the floor
// is left, and devices grow after they started. MEASURED (31 GiB, a small app, ten devices that each took 1.4 GiB more): filled until the
// memory refused, two or three devices ended and the box stood still for up to 23 s; with 44 to 47 devices none ended and the box
// never stood still, nor with twice as many on 64 GB. So the count is what is known to hold there, and it follows the memory: a box with
// twice the memory has twice the count. Past 64 GB that is reckoned, not measured. The administrator may open it (Most.Opened); then the
// memory alone refuses.
const (
	// DeviceShare is the memory of the box for each device of the count: 47 on 32,012 MiB, sold as 32 GB.
	DeviceShare = 680 << 20
	// FewestDevices is the count on a smaller box: what every box allowed before the count followed the memory. There the memory refuses
	// before it.
	FewestDevices = 47
	// CoreDevices is the most one core keeps, opened or not: a control channel for each (frostline-core.service FileDescriptorStoreMax).
	CoreDevices = 248
)

// Most is how many devices one account may have up on this box. Opened: the administrator allowed as many as the memory lets in.
// Ignored says why the administrator's setting is there and does not count. The zero value is no count.
type Most struct {
	Ignored string
	N       int
	Opened  bool
}

// MostDevices is N on a box of memTotal bytes.
func MostDevices(memTotal int64, opened bool) int {
	if opened {
		return CoreDevices
	}
	return int(min(CoreDevices, max(FewestDevices, memTotal/DeviceShare)))
}

// OpenDevices is the administrator's command that opens the count. The file is read at each start of a device, so nothing starts again.
const OpenDevices = "echo memory | sudo tee /etc/frostline/pool/devices"

// DevicesFile is the administrator's setting: it holds the word DevicesWord. It lies in the one folder that the namespace service binds
// into the core's namespace (frostline_nsd.POOL_DIR), and that service reads it too.
const (
	DevicesFile = "/etc/frostline/pool/devices"
	DevicesWord = "memory"
)

// why says why one more is refused beside n devices, of which some are starting, and what opens the count.
func (m Most) why(n, starting int) string {
	are := "up"
	if starting > 0 {
		are = "up or starting"
	}
	if m.Opened {
		return fmt.Sprintf("%d of your devices are %s, the most that one account's core can keep", n, are)
	}
	out := fmt.Sprintf("%d of your devices are %s, and the count for this machine's memory is %d; more can be opened until the memory "+
		"refuses, but when many apps grow at once, some devices end and the machine can stand still for seconds (an administrator "+
		"allows it: %s)", n, are, m.N, OpenDevices)
	if m.Ignored != "" {
		out += "; the setting that is there does not count: " + m.Ignored
	}
	return out
}
