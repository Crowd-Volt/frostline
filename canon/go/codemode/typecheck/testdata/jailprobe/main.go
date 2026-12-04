// Command jailprobe stands in for the compiler under its jail: it tries what the jail refuses and prints each outcome.
// compiler_linux_test.go builds it without cgo, so it needs no library outside the compiler's folder.
package main

import (
	"fmt"
	"os"
	"syscall"
)

func main() {
	_, err := os.ReadFile("/etc/hostname")
	report("file", err)
	for _, socket := range []struct {
		name         string
		family, kind int
	}{{"udp socket", syscall.AF_INET, syscall.SOCK_DGRAM}, {"unix socket", syscall.AF_UNIX, syscall.SOCK_STREAM}} {
		_, err = syscall.Socket(socket.family, socket.kind, 0)
		report(socket.name, err)
	}
	report("signal", syscall.Kill(os.Getppid(), 0))
}

func report(what string, err error) {
	said := "allowed"
	if err != nil {
		said = err.Error()
	}
	fmt.Printf("%s: %s\n", what, said)
}
