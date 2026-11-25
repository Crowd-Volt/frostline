package main

import "frostline/api/wire"

func runExtension(_ string, _ []string, _ wire.DeviceID, _ bool) (int, bool) {
	return 0, false
}
