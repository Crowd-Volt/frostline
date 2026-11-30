package lifecycleverbs

import (
	"bytes"
	"context"
	"encoding/json"
	"slices"
	"testing"
	"time"

	"frostline/domain/lifecycle"
	"frostline/domain/principal"
	"frostline/service"
	"frostline/service/authz"
)

// teamFacts is a team box with members alice and bob and an admin, carol.
type teamFacts struct{}

func (teamFacts) InGroup(user, group string) (bool, error) {
	return user == "carol" && group == authz.AdminGroup, nil
}
func (teamFacts) MemberList() ([]string, error) { return []string{"alice", "bob", "carol"}, nil }
func (teamFacts) UID(account string) (uint32, bool, error) {
	ids := map[string]uint32{"alice": 1001, "bob": 1002, "carol": 1003}
	id, ok := ids[account]
	return id, ok, nil
}
func (teamFacts) Owner(string) (string, bool, error) { return "", false, nil }

// The views of a team box as stock 4.38.6 shows them (lab 5, 11-29): a member and an admin see the devices they own, the
// service account and root see every device, and the solo session is no member's.
func TestTeamBoxViews(t *testing.T) {
	doc := func(id, prefix string) string {
		return `{"id":"` + id + `","state":"ready","prefix":"` + prefix + `","t_up":1000,"bound_end":1300,"supervisor_pid":4242,"supervisor_t":1099.5}`
	}
	docs := map[string]string{
		"alice": doc("sa", "/s/dn-aaaaaa/p"), "bob": doc("sb", "/s/dn-bbbbbb/p"), "carol": doc("sc", "/s/dn-cccccc/p"),
		soloKey: doc("so", "/s/dn-dddddd/p"),
	}
	reads := psReads(t, docs)
	reads.Facts = teamFacts{}
	reads.Owners = func(context.Context) (map[string]string, error) {
		return map[string]string{"alice": "alice", "bob": "bob", "carol": "carol"}, nil
	}
	reads.RunOwners = func(context.Context) (map[string]string, error) { return map[string]string{}, nil }
	reads.Procs = func(_ context.Context, sc lifecycle.ProcScope) ([]lifecycle.DeviceProc, error) {
		return nil, nil
	}
	reads.Now = func() time.Time { return time.Unix(1100, 0) }
	reads.BgFrozen = func() *lifecycle.BgPause { return nil }
	reads.HostCPUs = func() []int { return []int{0} }
	cases := []struct {
		want      []string
		name      string
		principal principal.Principal
	}{
		{[]string{"alice"}, "alice", principal.Principal{Role: principal.RoleMember, Account: "alice"}},
		{[]string{"bob"}, "bob", principal.Principal{Role: principal.RoleMember, Account: "bob"}},
		{[]string{"carol"}, "admin", principal.Principal{Role: principal.RoleAdmin, Account: "carol"}},
		{[]string{"alice", "bob", "carol", ""}, "service", principal.Principal{Role: principal.RoleService}},
	}
	for _, tc := range cases {
		for _, verb := range []string{"ps", "devices"} {
			var out bytes.Buffer
			c := call(&out)
			c.Team, c.Principal = true, tc.principal
			var o service.Reply
			if verb == "ps" {
				o, _ = (&Ps{Reads: reads}).Handle(context.Background(), c)
			} else {
				o, _ = (&Devices{Reads: reads}).Handle(context.Background(), c)
			}
			if o.Err != nil {
				t.Fatalf("%s %s: %v", tc.name, verb, o.Err)
			}
			var reply struct {
				Devices []struct {
					Device *string `json:"device"`
				} `json:"devices"`
			}
			if err := json.Unmarshal(out.Bytes(), &reply); err != nil {
				t.Fatalf("%s %s: %v: %s", tc.name, verb, err, out.String())
			}
			var got []string
			for _, d := range reply.Devices {
				name := ""
				if d.Device != nil {
					name = *d.Device
				}
				got = append(got, name)
			}
			slices.Sort(got)
			want := slices.Clone(tc.want)
			slices.Sort(want)
			if !slices.Equal(got, want) {
				t.Errorf("%s sees %v in %s, want %v", tc.name, got, verb, want)
			}
		}
	}
}

// A session is judged by its run's owner, as stock and `status` do (REVIEW-1782 S1): alice's device whose session belongs to
// carol's run is carol's row, not alice's. A run with no owner record is no member's, and a session with no run falls back to
// its device's owner.
func TestARowIsJudgedByItsRunsOwner(t *testing.T) {
	run := func(id string) string { return `"run":"/st/runs/` + id + `"` }
	doc := func(id, extra string) string {
		return `{"id":"` + id + `","state":"ready","prefix":"/s/dn-` + id + `/p","t_up":1000,"bound_end":1300,"supervisor_pid":4242,"supervisor_t":1099.5` + extra + `}`
	}
	reads := psReads(t, map[string]string{
		"u1001-x": doc("run-carol", ","+run("run-carol")),   // alice's device, carol's run
		"u1002-y": doc("run-bob", ","+run("run-bob")),       // bob's device and run
		"u1002-z": doc("run-none", ","+run("run-none")),     // bob's device, a run nobody owns
		"u1001-w": doc("nodir", `,"run":"/st/elsewhere/x"`), // a run path that is no run folder
		"carol":   doc("no-run", ""),                        // no run: the device's owner
	})
	reads.Facts = teamFacts{}
	reads.Owners = func(context.Context) (map[string]string, error) {
		return map[string]string{"u1001-x": "alice", "u1002-y": "bob", "u1002-z": "bob", "u1001-w": "alice", "carol": "carol"}, nil
	}
	reads.RunOwners = func(context.Context) (map[string]string, error) {
		return map[string]string{"run-carol": "carol", "run-bob": "bob"}, nil
	}
	reads.Procs = func(context.Context, lifecycle.ProcScope) ([]lifecycle.DeviceProc, error) { return nil, nil }
	reads.Now = func() time.Time { return time.Unix(1100, 0) }
	reads.BgFrozen = func() *lifecycle.BgPause { return nil }
	reads.HostCPUs = func() []int { return []int{0} }
	for _, tc := range []struct {
		name      string
		want      []string
		principal principal.Principal
	}{
		{"alice", nil, principal.Principal{Role: principal.RoleMember, Account: "alice"}},
		{"bob", []string{"u1002-y"}, principal.Principal{Role: principal.RoleMember, Account: "bob"}},
		{"carol", []string{"carol", "u1001-x"}, principal.Principal{Role: principal.RoleAdmin, Account: "carol"}},
		{"service", []string{"carol", "u1001-w", "u1001-x", "u1002-y", "u1002-z"}, principal.Principal{Role: principal.RoleService}},
	} {
		for _, verb := range []string{"ps", "devices"} {
			var out bytes.Buffer
			c := call(&out)
			c.Team, c.Principal = true, tc.principal
			if verb == "ps" {
				_, _ = (&Ps{Reads: reads}).Handle(context.Background(), c)
			} else {
				_, _ = (&Devices{Reads: reads}).Handle(context.Background(), c)
			}
			var reply struct {
				Devices []struct {
					Device string `json:"device"`
				} `json:"devices"`
			}
			if err := json.Unmarshal(out.Bytes(), &reply); err != nil {
				t.Fatalf("%s %s: %v: %s", tc.name, verb, err, out.String())
			}
			var got []string
			for _, d := range reply.Devices {
				got = append(got, d.Device)
			}
			slices.Sort(got)
			if !slices.Equal(got, tc.want) {
				t.Errorf("%s sees %v in %s, want %v", tc.name, got, verb, tc.want)
			}
		}
	}
}

// Code Mode sees no leftover whoever it runs as (REVIEW-1782 N1): a service or root caller in Code Mode has no rows, so no
// provenance for a stray process either.
func TestCodeModeSeesNoLeftover(t *testing.T) {
	reads := psReads(t, nil)
	reads.Facts = teamFacts{}
	reads.RunOwners = func(context.Context) (map[string]string, error) { return map[string]string{}, nil }
	reads.BgFrozen = func() *lifecycle.BgPause { return nil }
	for _, runOwnerOnly := range []bool{false, true} {
		var out bytes.Buffer
		c := call(&out)
		c.Team, c.RunOwnerOnly, c.Principal = true, runOwnerOnly, principal.Principal{Role: principal.RoleService}
		if _, err := (&Ps{Reads: reads}).Handle(context.Background(), c); err != nil {
			t.Fatal(err)
		}
		var reply struct {
			Leftover []json.RawMessage `json:"leftover"`
		}
		if err := json.Unmarshal(out.Bytes(), &reply); err != nil {
			t.Fatal(err)
		}
		if got := len(reply.Leftover) > 0; got == runOwnerOnly {
			t.Errorf("code mode %v: leftover rows %d", runOwnerOnly, len(reply.Leftover))
		}
	}
}
