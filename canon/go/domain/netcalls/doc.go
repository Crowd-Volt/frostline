// Package netcalls is what the core knows of an app's HTTP calls: the fakes that answer in a server's place (`net fake`), the calls
// the app's observer reports (`net calls`), and what of them is hidden before anybody reads them (Veil). It does no I/O.
package netcalls
