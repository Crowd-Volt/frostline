//go:build linux

package serve

import (
	"errors"
	"strings"
	"testing"

	"frostline/api/https"
	"frostline/cli/rn"
)

// One laptop `rn up` opens Metro's forward and up to rn.MaxBackends more, all on the laptop's one token: the pipe's defaults
// take them all, refuse the next as the account's limit, and the refusal names the commands that end each kind of forward.
func TestForwardPipeTakesOneRNSessionOnOneToken(t *testing.T) {
	p := &ForwardPipe{}
	for i := range 1 + rn.MaxBackends {
		if err := p.acquire(); err != nil {
			t.Fatalf("forward %d of one rn up (Metro + %d ports): %v", i+1, rn.MaxBackends, err)
		}
	}
	err := p.acquire()
	if err == nil || !errors.Is(err, https.ErrPipeBusy) {
		t.Fatalf("a forward past the account's limit: %v, want ErrPipeBusy", err)
	}
	for _, want := range []string{"this account has 8 forwards open", "frostline --device NAME down", "frostline net forward PORT --end"} {
		if !strings.Contains(err.Error(), want) {
			t.Fatalf("the refusal lacks %q: %v", want, err)
		}
	}
	p.release()
	if err = p.acquire(); err != nil {
		t.Fatalf("a forward after one ended: %v", err)
	}
}
