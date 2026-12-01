package lifecycleverbs

import (
	"time"

	"frostline/domain/status"
	"frostline/ports"
	"frostline/render"
	"frostline/service"
	"frostline/service/authz"
)

// ReadsOf is the read verbs' view of one host: its store, kit, state folder and cgroups.
func ReadsOf(host ports.LifecycleHost, facts authz.Facts, serviceUID uint32) *Reads {
	return &Reads{
		Facts:       facts,
		Sessions:    host.Sessions,
		Owners:      host.DeviceOwners,
		RunOwners:   host.RunOwners,
		ClaimDevice: host.ClaimDevice,
		Profiles:    host.Profiles,
		Types:       host.DeviceTypes,
		Apps:        host.Apps,
		AppsDir:     host.AppsDir(),
		Procs:       host.DeviceProcs,
		HostCPUs:    host.HostCPUs,
		Forwards:    host.Forwards,
		BgFrozen:    host.BgFrozen,
		LaunchAlias: host.LaunchAlias,
		Judge: func() service.Judge {
			return service.Judge{Procfs: "/proc", BootID: service.HostBootID(), Now: time.Now()}
		},
		Marks: func(c *service.Request) status.Marks {
			locale := ""
			for _, k := range []string{"LC_ALL", "LC_CTYPE", "LANG"} {
				if v := c.Env[k]; v != "" {
					locale = v
					break
				}
			}
			return status.MarksFor(locale, host.LocaleInstalled)
		},
		ServiceUID: serviceUID,
		Now:        time.Now,
	}
}

// TestHost is what `test` needs of the host: the XCTest runner, the extractor of the caller's archives and the core's private folder
// for what it stages.
type TestHost struct {
	Runner  ports.TestRunner
	Extract ports.TreeExtractor
	Work    ports.Workspace
}

// RuntimeReads is what the read verbs that ask the device runtime take beyond the stored records: its state, its steps, the host
// facts status reads, and the kit's files.
type RuntimeReads struct {
	State  ports.Reader
	Files  ports.FileWatch
	Steps  ports.HostSteps
	Status ports.StatusHost
	Kit    render.KitFiles
}

// Deps is what the lifecycle family is built from: each verb's own dependencies by name, none positional.
type Deps struct {
	Reads  *Reads
	Store  ports.AppStore
	Warm   Warmer
	Budget Budget
	Down   *Down
	// Runtime boots and relaunches (up, relaunch).
	Runtime ports.Booter
	Tests   TestHost
	Files   ports.AppFiles
	// Saved is the saved app data and the snapshots of it (data, snapshot).
	Saved ports.SavedData
	Push  PushBudget
	// Lent is where up and down are made available to the verbs that run them as part of their own work.
	Lent   *service.Lent
	Host   *RuntimeReads
	Record *Record
	Flow   *Flow
}

// Family is the verbs of the lifecycle family for the core's registry. ps, devices and apps answer from the stored session records
// and the host's own facts, change nothing, and are late reads (each row is gated by the handler against its session's
// owner). add files a caller's app in the registry: it needs a grant, and an add of the same name converges on one registry
// entry (one atomic exchange under the install lock), so a repeat is safe. remove takes an app out by one rename under the
// same lock; removing what is gone answers not-found as the first time did, so a repeat is safe too. down stops a caller's device or devices.
// push-file puts a caller's files in an app's home: one rename or swap per source, so a repeat leaves the same files. up starts an app on a device and waits for it (a second up of the same app answers busy or already, so a repeat is safe), and relaunch
// restarts the app of the live session; both decide their device check late and share their device with the calls that stop them.
// test stages the caller's products and runs them on a device through the host's XCTest runner; it too decides its device check late.
func (d *Deps) Family() service.Family {
	store, warm, budget, down, rt, tests, files, push, lend, host, record := d.Store, d.Warm, d.Budget, d.Down, d.Runtime, d.Tests, d.Files, d.Push, d.Lent, d.Host, d.Record
	reads := *d.Reads // the verbs share one copy that knows the device runtime's steps
	reads.State, reads.Steps, reads.StatusHost = host.State, host.Steps, host.Status
	if down.Sessions != nil {
		reads.Changed = down.Sessions.Changed
	}
	add := &Add{Reads: reads, Store: store, Warm: warm, Budget: budget}
	remove := &Remove{Reads: reads, Store: store}
	pushFile := &Push{Reads: reads, Files: files, Budget: push}
	read := func(name string, handle service.Handler) service.Native { // the rows are judged one by one
		return service.Native{Name: name, Handle: handle, Repeat: service.ReadOnly, Gate: service.LateRead, Read: service.ReadOwn}
	}
	down.Reads = reads
	up := &Up{Runtime: rt, Sessions: down.Sessions, Add: add, Reads: reads}
	relaunch := &Relaunch{Runtime: rt, Add: add, Reads: reads}
	record.Reads, record.Sessions = reads, down.Sessions
	lend.LendLaunch(up.Handle, down.Handle)
	test := &Test{Budget: budget, Runner: tests.Runner, Sessions: down.Sessions, Extract: tests.Extract, Work: tests.Work, Reads: reads}
	verbs := []service.Native{(&Claim{Reads: reads}).Native(), up.Native(), relaunch.Native(), record.Native(), test.Native(), pushFile.Native(), {Name: "add", Handle: add.Handle, Repeat: service.Converges, Gate: service.GrantRequired},
		{Name: "remove", Handle: remove.Handle, Repeat: service.Converges, Gate: service.GrantRequired}, down.Native(),
		read("apps", (&Apps{Reads: reads}).Handle), read("devices", (&Devices{Reads: reads}).Handle), read("ps", (&Ps{Reads: reads}).Handle),
		(&Status{Reads: reads}).Native(), (&Stats{Reads: reads}).Native(), (&Wait{Reads: reads, Files: host.Files}).Native(), (&Version{Kit: host.Kit}).Native(), (&Data{Reads: reads, Saved: d.Saved}).Native(),
		(&Snapshot{Reads: reads, Saved: d.Saved}).Native(), (&Doctor{Reads: reads}).Native()}
	if d.Flow != nil {
		verbs = append(verbs, d.Flow.Native())
	}
	return service.Family{Name: "lifecycle", Verbs: verbs}
}
