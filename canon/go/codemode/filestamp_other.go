//go:build !linux

package codemode

// fileStamp has no status change time to read here: nothing is reused, every run reads the kit.
func fileStamp(string) (string, bool) { return "", false }
