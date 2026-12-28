//go:build !arm64

package main

import "unsafe"

// restSum: no rest on this machine (rest_arm64.go), so nobody asks.
func restSum(unsafe.Pointer) uintptr { return 0 }
