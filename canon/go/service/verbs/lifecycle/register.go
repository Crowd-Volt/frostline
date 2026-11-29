package lifecycleverbs

import (
	"time"

	"frostline/domain/status"
	"frostline/ports"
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

// Natives are the read verbs of the family for the core's registry: ps, devices and apps answer from the stored session records
// and the host's own facts, change nothing, and are late reads (each row is gated by the handler against its session's owner).
func Natives(reads *Reads) []service.Native {
	read := func(name string, handle service.Handler) service.Native {
		return service.Native{Name: name, Handle: handle, Repeat: service.ReadOnly, Gate: service.LateRead}
	}
	return []service.Native{read("apps", (&Apps{Reads: *reads}).Handle), read("devices", (&Devices{Reads: *reads}).Handle),
		read("ps", (&Ps{Reads: *reads}).Handle)}
}
