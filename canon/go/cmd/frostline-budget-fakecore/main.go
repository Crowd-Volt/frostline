// Command fakecore is the box service with a fake device port: tap and look are Go verbs whose device time is zero, so a
// call's wall time is the dispatch overhead alone (design §8). It serves --socket until SIGTERM. Test use only.
package main

import (
	"context"
	"flag"
	"fmt"
	"net"
	"os"
	"os/signal"
	"runtime/metrics"
	"strconv"
	"syscall"

	"frostline/adapters/sqlite"
	"frostline/api/local"
	"frostline/domain/model"
	"frostline/domain/request"
	"frostline/ports/fake"
	"frostline/schema"
	"frostline/service"
	"frostline/service/authz"
	"frostline/service/journal"
)

type noFacts struct{}

func (noFacts) InGroup(string, string) (bool, error) { return false, nil }
func (noFacts) MemberList() ([]string, error)        { return nil, nil }
func (noFacts) UID(string) (uint32, bool, error)     { return 0, false, nil }
func (noFacts) Owner(string) (string, bool, error)   { return "", false, nil }
func fakeReply(verb string) service.Handler {
	return func(_ context.Context, c *service.Request) (service.Reply, error) {
		_, _ = c.Stdout.Write([]byte(`{"ok":true,"cmd":"` + verb + `"}` + "\n"))
		return service.Reply{Code: 0}, nil
	}
}

func budgetTap(ctx context.Context, store *sqlite.Store) (service.Handler, error) {
	snapshot := model.Snapshot{
		Owner: "budget", Session: model.SessionKey{DeviceID: "budget", Generation: 1},
		Revision: 1, TimeScale: 1, Phase: model.PhaseReady,
	}
	if ok, err := store.CompareAndSwap(ctx, nil, &snapshot); err != nil || !ok {
		return nil, journal.Stale()
	}
	log := journal.New(store, fake.NewClock(0))
	return func(ctx context.Context, c *service.Request) (service.Reply, error) {
		id := model.RequestID(c.ID)
		plan := model.InputPlan{
			Session: snapshot.Session, Point: model.Point{X: 10, Y: 20, Space: model.SpaceDisplay},
			Hold: 80, Route: model.RouteControl, Wait: model.WaitImmediate,
		}
		_, err := log.Run(ctx, &journal.Mutation{
			Op:     request.Operation{Owner: snapshot.Owner, RequestID: id, Plan: plan},
			Budget: model.Budget{Deadline: 1},
			Recheck: func(ctx context.Context) error {
				live, found, loadErr := store.Load(ctx, snapshot.Session.DeviceID)
				if loadErr != nil || !found || live != snapshot {
					return journal.Stale()
				}
				return nil
			},
			Inject: func(context.Context) (model.ActionReceipt, error) {
				return model.DeliveredReceipt{Receipt: model.Receipt{Session: plan.Session, RequestID: id}}, nil
			},
		})
		if err != nil {
			_, _ = c.Stderr.Write([]byte(err.Error()))
			return service.Reply{Code: 1}, nil //nolint:nilerr // the failure is the reply
		}
		return fakeReply("tap")(ctx, c)
	}, nil
}

func reportResources() {
	requests := make(chan os.Signal, 1)
	signal.Notify(requests, syscall.SIGUSR1)
	go func() {
		sample := []metrics.Sample{{Name: "/gc/heap/allocs:objects"}}
		for range requests {
			metrics.Read(sample)
			var stats syscall.Rusage
			if syscall.Getrusage(syscall.RUSAGE_SELF, &stats) != nil {
				_, _ = os.Stdout.WriteString("budget-core unavailable\n")
				continue
			}
			_, _ = fmt.Fprintf(os.Stdout, "budget-core %d %d\n",
				sample[0].Value.Uint64(), stats.Utime.Nano()+stats.Stime.Nano())
		}
	}()
}

var _ authz.Facts = noFacts{}

func main() {
	socket := flag.String("socket", "", "socket path")
	collect := flag.Bool("collect", false, "emit handler resource counts")
	flag.Parse()
	keep, err := service.ParseEnvKeep([]byte(`["NO_COLOR"]`))
	if err != nil {
		os.Exit(2)
	}
	verbs := service.NewManifest([]service.Verb{
		{Name: "tap", Impl: service.ImplGo, Guard: service.Guard{DeviceGate: "owner", SharedBox: "member"}},
		{Name: "look", Impl: service.ImplGo, Guard: service.Guard{DeviceGate: "owner", SharedBox: "member"}},
	}, nil)
	ctx := context.Background()
	store, err := sqlite.Open(ctx, *socket+".sqlite", sqlite.Options{})
	if err != nil {
		os.Exit(2)
	}
	tapHandler, err := budgetTap(ctx, store)
	if err != nil {
		os.Exit(2)
	}
	if *collect {
		reportResources()
	}
	decoders := service.NativeDecoders(catalog()) // tap and look are native verbs: each takes the decoder the real service gives it
	natives, nativesErr := service.NewNatives(
		service.Native{Name: "tap", Handle: tapHandler, Repeat: service.Journaled, Gate: service.GrantRequired, OnLiveDevice: true},
		service.Native{Name: "look", Handle: fakeReply("look"), Repeat: service.ReadOnly, Gate: service.LateRead, Read: service.ReadOwn, OnLiveDevice: true})
	srv, err := service.NewServer(&service.Config{
		Admission: local.NewAdmission(local.StaticPolicy(local.Policy{SvcUID: uint32(os.Getuid())}), local.SystemAccounts()), //nolint:gosec // a uid
		Facts: noFacts{}, Verbs: verbs, Decoders: decoders,
		Natives: natives, EnvKeep: keep,
	})
	if err != nil || nativesErr != nil {
		os.Exit(2)
	}
	l, err := net.ListenUnix("unix", &net.UnixAddr{Name: *socket, Net: "unix"})
	if err != nil || local.PassSenders(l) != nil {
		os.Exit(2)
	}
	_ = srv.Step(service.EvOpened)
	_ = srv.Step(service.EvProbed)
	sigs := make(chan os.Signal, 1)
	signal.Notify(sigs, syscall.SIGTERM)
	go func() { <-sigs; srv.Stop(); _ = l.Close(); _ = store.Close(); os.Exit(0) }()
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
