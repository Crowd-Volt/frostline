package lifecycleverbs

import (
	"sync/atomic"
	"testing"

	"frostline/api/wire"
	"frostline/service"
	agentsession "frostline/session"
)

// An agent's up that waits in line holds nothing meanwhile: the name is not its session's until the phone starts.
func TestAnUpInLineClaimsNothingWhileItWaits(t *testing.T) {
	quickLine(t)
	p := newPhones(soloKey)
	h := p.up()
	var held atomic.Bool
	asked := make(chan struct{}, 8)
	c := &service.Request{Output: wire.OutputJSON, Stdout: &syncText{}, Stderr: &syncText{}, Args: queueUpArgs(t, 600), Device: "b"}
	c.RunOwnerOnly, c.Session = true, "sessa"
	c.SetCustody(holdingA, func(string, *agentsession.Started) error {
		held.Store(true)
		asked <- struct{}{}
		return nil
	}, func(_, _, run string) error {
		held.Store(run != "")
		return nil
	}, nil)
	done := make(chan *service.Reply, 1)
	go func() {
		reply, err := h.Handle(t.Context(), c)
		if err != nil {
			t.Error(err)
		}
		done <- &reply
	}()
	<-asked
	p.inLine(t, h, 1)
	if held.Load() {
		t.Error("the up waits in line and holds the name for its session")
	}
	p.end(soloKey)
	if reply := answered(t, done); reply.Err != nil {
		t.Errorf("%s", reply.Err.Data)
	}
	select {
	case <-asked:
	default:
		t.Error("the phone started without a claim")
	}
}
