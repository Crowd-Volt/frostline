package lifecycleverbs

import (
	"context"

	"frostline/service"
)

// through applies the read stage of a verb's declared policy to a call, as the pipeline does before the verb's handler.
func through(r *Reads, policy service.ReadPolicy, c *service.Request) *service.Request {
	gate := &service.ReadGate{Host: r.StatusHost, Facts: r.Facts}
	c.Reads = gate
	_ = gate.Admit(context.Background(), policy, c)
	return c
}

// testFamily is the family built from empty parts, for the tests that look at what its verbs declare.
func testFamily() service.Family {
	return (&Deps{Reads: &Reads{}, Store: &fakeStore{}, Down: &Down{}, Lent: &service.Lent{}, Host: &RuntimeReads{}, Record: &Record{}}).Family()
}
