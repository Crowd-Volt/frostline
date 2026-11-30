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
	Runner    ports.TestRunner
	Extract   ports.TreeExtractor
	StageRoot string
	// HeadlessRoot is where `test --headless` stages: the device runs those products where they are, so unlike StageRoot it
	// must not be a folder the namespace guard hides from the device's tree.
	HeadlessRoot string
}

// RuntimeReads is what the read verbs that ask the device runtime take beyond the stored records: its steps, the host facts status
// reads, and the kit's files.
type RuntimeReads struct {
	Steps  ports.HostSteps
	Status ports.StatusHost
	Kit    render.KitFiles
}

// Natives are the verbs of the family for the core's registry. ps, devices and apps answer from the stored session records
// and the host's own facts, change nothing, and are late reads (each row is gated by the handler against its session's
// owner). add files a caller's app in the registry: it needs a grant, and an add of the same name converges on one registry
// entry (one atomic exchange under the install lock), so a repeat is safe. remove takes an app out by one rename under the
// same lock; removing what is gone answers not-found as the first time did, so a repeat is safe too. down stops a caller's device or devices.
// push-file puts a caller's files in an app's home: one rename or swap per source, so a repeat leaves the same files. up starts an app on a device and waits for it (a second up of the same app answers busy or already, so a repeat is safe), and relaunch
// restarts the app of the live session; both decide their device check late and share their device with the calls that stop them.
// test stages the caller's products and runs them on a device through the host's XCTest runner; it too decides its device check late.
func Natives(reads *Reads, store ports.AppStore, warm Warmer, budget Budget, down *Down, rt ports.Booter, tests TestHost, files ports.AppFiles, push PushBudget, lend *service.PageSlot, host *RuntimeReads, record *Record) []service.Native {
	reads.Steps, reads.StatusHost = host.Steps, host.Status
	add := &Add{Reads: *reads, Store: store, Warm: warm, Budget: budget}
	remove := &Remove{Reads: *reads, Store: store}
	pushFile := &Push{Reads: *reads, Files: files, Budget: push}
	read := func(name string, handle service.Handler) service.Native {
		return service.Native{Name: name, Handle: handle, Repeat: service.ReadOnly, Gate: service.LateRead}
	}
	down.Reads = *reads
	up := &Up{Runtime: rt, Sessions: down.Sessions, Add: add, Reads: *reads}
	relaunch := &Relaunch{Runtime: rt, Add: add, Reads: *reads}
	record.Reads, record.Sessions = *reads, down.Sessions
	lend.Lend("up", up.Handle)
	lend.Lend("down", down.Handle)
	test := &Test{Budget: budget, Runner: tests.Runner, Sessions: down.Sessions, Extract: tests.Extract, StageRoot: tests.StageRoot, HeadlessRoot: tests.HeadlessRoot, Reads: *reads}
	return []service.Native{(&Claim{Reads: *reads}).Native(), up.Native(), relaunch.Native(), record.Native(), test.Native(), pushFile.Native(), {Name: "add", Handle: add.Handle, Repeat: service.Converges, Gate: service.GrantRequired},
		{Name: "remove", Handle: remove.Handle, Repeat: service.Converges, Gate: service.GrantRequired}, down.Native(),
		read("apps", (&Apps{Reads: *reads}).Handle), read("devices", (&Devices{Reads: *reads}).Handle), read("ps", (&Ps{Reads: *reads}).Handle),
		(&Status{Reads: *reads}).Native(), (&Stats{Reads: *reads}).Native(), (&Wait{Reads: *reads}).Native(), (&Version{Kit: host.Kit}).Native(), (&Data{Reads: *reads}).Native(),
		(&Snapshot{Reads: *reads}).Native(), (&Doctor{Reads: *reads}).Native()}
}
