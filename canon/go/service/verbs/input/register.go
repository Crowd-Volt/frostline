package inputverbs

import (
	"time"

	"frostline/domain/model"
	"frostline/schema"
	"frostline/service"
)

// Natives are the input verbs the installed schema has the core serve, ready to register: each one journaled (a repeated call is
// answered by the journal, not sent again) and run on the caller's live device. pages, when swipe is served, becomes find --scroll's swipe.
func (v *Verbs) Natives(catalog *schema.Catalog, pages *service.PageSlot) []service.Native {
	var out []service.Native
	for _, verb := range []struct {
		handler Handler
		name    string
	}{{v.Swipe(), "swipe"}, {v.Key(), "key"}, {v.Back(), "back"}, {v.Type(), "type"}, {v.Multitouch(), "multitouch"}, {v.TapLabel(), "tap-label"}} {
		row, ok := catalog.Verbs[verb.name]
		if !ok || row.Impl != string(service.ImplGo) {
			continue
		}
		if verb.name == "swipe" && pages != nil {
			pages.Set(v.Pager(catalog))
		}
		out = append(out, service.Native{Name: verb.name, Handle: v.Serve(verb.handler), Repeat: service.Journaled,
			Gate: service.GrantRequired, OnLiveDevice: true, NothingRunning: nothingRunning})
	}
	return out
}

// nothingRunning is a member's input on their default device when nothing was ever started there: "no app is running".
func nothingRunning(call *service.Request) service.Reply {
	return writeTapFailure(call, time.Now(), &TapNoSession{Device: model.DeviceID(call.Device)})
}
