// Command fakecore is the box service with a fake device port: tap and look are Go verbs whose device time is zero, so a
// call's wall time is the dispatch overhead alone (design §8). It serves --socket until SIGTERM. Test use only.
package main

import (
	"context"
	"flag"
	"net"
	"os"
	"os/signal"
	"strconv"
	"syscall"

	"frostline/api/local"
	"frostline/schema"
	"frostline/service"
	"frostline/service/authz"
)

type noFacts struct{}

func (noFacts) InGroup(string, string) (bool, error) { return false, nil }
func (noFacts) MemberList() ([]string, error)        { return nil, nil }
func (noFacts) UID(string) (uint32, bool, error)     { return 0, false, nil }
func (noFacts) Owner(string) (string, bool, error)   { return "", false, nil }
func fake(verb string) service.Handler {
	return func(_ context.Context, c *service.Call) service.Outcome {
		_, _ = c.Stdout.Write([]byte(`{"ok":true,"cmd":"` + verb + `"}` + "\n"))
		return service.Outcome{Code: 0}
	}
}

var _ authz.Facts = noFacts{}

func main() {
	socket := flag.String("socket", "", "socket path")
	flag.Parse()
	keep, err := service.ParseEnvKeep([]byte(`["NO_COLOR"]`))
	if err != nil {
		os.Exit(2)
	}
	verbs := service.NewManifest([]service.Verb{
		{Name: "tap", Impl: service.ImplGo, Guard: service.Guard{DeviceGate: "owner", SharedBox: "member"}},
		{Name: "look", Impl: service.ImplGo, Guard: service.Guard{DeviceGate: "owner", SharedBox: "member"}},
	}, nil)
	srv := service.NewServer(&service.Config{
		Policies: local.StaticPolicy(local.Policy{SvcUID: uint32(os.Getuid())}), //nolint:gosec // a uid
		Accounts: local.SystemAccounts(), Facts: noFacts{}, Verbs: verbs, Decoders: service.SchemaDecoders(catalog()),
		Handlers: map[string]service.Handler{"tap": fake("tap"), "look": fake("look")}, EnvKeep: keep,
	})
	l, err := net.ListenUnix("unix", &net.UnixAddr{Name: *socket, Net: "unix"})
	if err != nil || local.PassSenders(l) != nil {
		os.Exit(2)
	}
	_ = srv.Step(service.EvOpened)
	_ = srv.Step(service.EvProbed)
	sigs := make(chan os.Signal, 1)
	signal.Notify(sigs, syscall.SIGTERM)
	go func() { <-sigs; srv.Stop(); _ = l.Close(); os.Exit(0) }()
	_, _ = os.Stdout.WriteString("ready " + strconv.Itoa(os.Getpid()) + "\n")
	_ = srv.Serve(l)
}

func catalog() *schema.Catalog {
	c, err := schema.Commands()
	if err != nil {
		return &schema.Catalog{}
	}
	return &c
}
