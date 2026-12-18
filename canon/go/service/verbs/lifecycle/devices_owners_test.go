package lifecycleverbs

import (
	"bytes"
	"context"
	"fmt"
	"testing"

	"frostline/domain/lifecycle"
	"frostline/service"
	agentsession "frostline/session"
)

// countedBook is an agent session book that counts the questions put to it one device at a time (each reads every record folder,
// session.Store.owners) and the one-read books made of it.
type countedBook struct {
	store                          *agentsession.Store
	owners, holding, client, books int
}

func (b *countedBook) Owners(device string) []agentsession.ID {
	b.owners++
	return b.store.Owners(device)
}

func (b *countedBook) Holding(id agentsession.ID, device string) (role, ends string) {
	b.holding++
	return b.store.Holding(id, device)
}

func (b *countedBook) Client(device string) *agentsession.Client {
	b.client++
	return b.store.Client(device)
}

func (b *countedBook) Book() *agentsession.Book {
	b.books++
	return b.store.Book()
}

// bookAsked is what a list asked of a countedBook: questions a device at a time, and one-read books.
type bookAsked struct{ perDevice, books int }

func (b *countedBook) asked() bookAsked {
	return bookAsked{perDevice: b.owners + b.holding + b.client, books: b.books}
}

// ownersBook is an account where sessa's record names dev-1 (with its MCP client), sessb's connection names dev-2 and sessb's run
// started dev-3: the core's view of it.
func ownersBook(t *testing.T) *agentsession.Store {
	t.Helper()
	state := t.TempDir()
	open := func() *agentsession.Store {
		store, err := agentsession.Open(func(key string) string { return map[string]string{"FROSTLINE_STATE": state}[key] })
		if err != nil {
			t.Fatal(err)
		}
		return store
	}
	account := open()
	for id, named := range map[agentsession.ID]string{"sessa": "", "sessb": "dev-2"} {
		if _, err := account.Start(id, agentsession.StartOptions{Kind: agentsession.KindMCP, Keep: true, Named: named}); err != nil {
			t.Fatal(err)
		}
	}
	if _, err := account.Update("sessa", func(r *agentsession.Record) {
		r.Device, r.Client = "dev-1", &agentsession.Client{Name: "Claude Code", Version: "2.1"}
	}); err != nil {
		t.Fatal(err)
	}
	core := open().WithCurrent(func(string) (string, bool) { return "", false })
	if err := core.Claim("sessb", "dev-3", false); err != nil {
		t.Fatal(err)
	}
	return core
}

// #3410: `device list` asks who owns each row's device (an agent's rows, their role, the owner's MCP client) from one read of the
// agent session book (Request.OwnersOnce, session.Book), never one read a row: its answer is byte for byte the one the
// per-row lookups give, for a person, an agent session and a run of no session, at any row count.
func TestADeviceListReadsTheAgentSessionBookOnce(t *testing.T) {
	core := ownersBook(t)
	for _, rows := range []int{20, 300} {
		docs := map[string]string{}
		for _, d := range []string{"dev-1", "dev-2", "dev-3", "a-sessa", "a-sessb", "a-gone", "plain"} {
			docs[d] = `{"id":"s-` + d + `","device":"` + d + `","state":"ready","prefix":"/s/dn-aaaaaa/p","t_up":1000,"bound_end":1300}`
		}
		for i := range rows {
			d := fmt.Sprintf("proof-%04x", i)
			docs[d] = `{"id":"s-` + d + `","device":"` + d + `","state":"ended","t_up":900}`
		}
		for _, who := range []struct {
			name, session string
			agent         bool
		}{{"a person", "", false}, {"an agent of sessa", "sessa", true}, {"an agent of sessb", "sessb", true}, {"a run of no session", "", true}} {
			list := func(pass bool) (string, bookAsked) {
				t.Helper()
				book := &countedBook{store: core}
				reads := psReads(t, docs)
				reads.BgFrozen = func() *lifecycle.BgPause { return nil }
				reads.HostCPUs = func() []int { return []int{0} }
				var buf bytes.Buffer
				c := call(&buf)
				c.Args = decoded(t, "device list", `{"all":true}`)
				holding, client := service.OwnerLookups(book)
				c.SetCustody(holding, nil, nil, nil)
				c.AgentClient = client
				if pass {
					c.OwnerPass = func() (func(string, string) (string, string, bool), func(string) *agentsession.Client) {
						return service.OwnerLookups(book.Book())
					}
				}
				c.RunOwnerOnly, c.Session = who.agent, who.session
				if out, err := (&Devices{Reads: reads}).Handle(context.Background(), c); err != nil || out.Err != nil {
					t.Fatalf("%v %v", err, out.Err)
				}
				return buf.String(), book.asked()
			}
			before, perRow := list(false)
			after, once := list(true)
			if after != before {
				t.Errorf("%d rows, %s: the list read once is not the per-row list:\n%s\nper row:\n%s", rows, who.name, after, before)
			}
			if once.perDevice != 0 || once.books != 1 {
				t.Errorf("%d rows, %s: %d per-device questions and %d books, want 0 and 1", rows, who.name, once.perDevice, once.books)
			}
			if perRow.perDevice < rows {
				t.Errorf("%d rows, %s: the per-row list asked only %d times: the comparison counts nothing", rows, who.name, perRow.perDevice)
			}
		}
	}
	// the answers themselves, so that equal wrong lists fail too
	book := &countedBook{store: core}
	holding, client := service.OwnerLookups(book.Book())
	if c := client("dev-1"); c == nil || c.Name != "Claude Code" {
		t.Errorf("client of dev-1 = %+v", c)
	}
	for _, want := range []struct {
		device, caller, role string
		mine                 bool
	}{{"dev-1", "sessa", "session", true}, {"dev-2", "sessb", "session", true}, {"dev-3", "sessb", "started", true},
		{"dev-3", "sessa", "", false}, {"plain", "sessa", "", false}, {"plain", "", "", true}, {"dev-1", "", "", false}} {
		if role, _, mine := holding(want.device, want.caller); role != want.role || mine != want.mine {
			t.Errorf("holding(%s, %q) = %q %v, want %q %v", want.device, want.caller, role, mine, want.role, want.mine)
		}
	}
}
