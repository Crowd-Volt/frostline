package lifecycleverbs

import (
	"time"

	"frostline/ports"
	"frostline/service"
)

// refuseApp is frostline_core's Fail for a refusal of the caller's app, for the verb cmd: the JSON object on stdout with its
// class, the human words on stderr, and the exit of its class (usage and permission 2, busy 4, not-found 7, stage 125). extra
// is what the class adds to the object (the names `remove` could not find among).
func (r *Reads) refuseApp(c *service.Request, cmd string, started time.Time, e *ports.AppError, extra map[string]any) (service.Reply, error) {
	class := appClass(e.Class)
	f := service.Fail(class, e.What)
	f.Name, f.Cmd, f.Started, f.Next, f.Why = e.Class, cmd, true, e.Next, e.Why
	if f.Next == "" {
		f.Next = "frostline " + cmd + " --help"
	}
	if e.Why != "" {
		f.SetText("why", e.Why)
	} else {
		f.Why = hint(e.Class)
	}
	for k, v := range extra {
		f.Set(k, mustRaw(v))
	}
	f.SetMS(float64(r.now().Sub(started).Microseconds()) / 1000)
	return f.Reply(c, r.marks(c)), nil
}

// hint is frostline_human.HINTS' why for an error class that has one, whatever the verb: what the human text says when the
// error object does not (the JSON has no such key).
func hint(class string) string {
	switch class {
	case "busy":
		return "Another launch is using this box or device."
	case "not-found":
		return "Nothing on screen has that label."
	}
	return ""
}

// appClass is the class of an app's refusal: permission, stage, busy or not-found, and a usage error for any other.
func appClass(name string) service.Class {
	if name == string(service.ClassPermission) || name == string(service.ClassStage) || name == string(service.ClassBusy) || name == string(service.ClassNotFound) {
		return service.Class(name)
	}
	return service.ClassUsage
}
