package lifecycleverbs

import (
	"context"

	"frostline/service"
)

// through applies the read stage to a call, as the pipeline does before the handler of a verb that declares Native.ReadsSession; the
// verbs that only poll the session (wait) get the gate alone.
func through(r *Reads, reads bool, c *service.Request) *service.Request {
	gate := &service.ReadGate{Host: r.StatusHost}
	c.Reads = gate
	if reads {
		gate.Admit(context.Background(), c)
	}
	return c
}

// testFamily is the family built from empty parts, for the tests that look at what its verbs declare.
func testFamily() service.Family {
	return (&Deps{Reads: &Reads{}, Store: &fakeStore{}, Down: &Down{}, Lent: &service.Lent{}, Host: &RuntimeReads{}, Record: &Record{}}).Family()
}
