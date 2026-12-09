//go:build !linux

// Package extension finds the `frostline-NAME` programs the front may run. Only the box's front runs any.
package extension

// Shipped is empty off Linux: only the box's front runs extensions.
func Shipped(string) []Listed { return nil }
