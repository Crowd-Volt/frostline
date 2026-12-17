package inputverbs

import (
	"frostline/schema"
	"frostline/service"
)

// Family is the input verbs the installed schema has the core serve (swipe, key with `key back`, type, gesture), ready to register: each one journaled (a repeated call is
// answered by the journal, not sent again) and run on the caller's live device. pages, when swipe is served, becomes find --scroll's swipe.
// first are the verbs the core builds itself (tap, whose handler needs its own target), registered ahead of the others.
func (v *Verbs) Family(catalog *schema.Catalog, pages *service.Lent, first ...service.Native) service.Family {
	out := first
	for _, verb := range []struct {
		handler Handler
		route   service.Route
		name    string
	}{{v.Swipe(), nil, "swipe"}, {v.Key(), nil, "key"}, {v.Type(), nil, "type"}, {v.Gesture(), GestureRoute, "gesture"}} {
		row, ok := catalog.Verbs[verb.name]
		if !ok || row.Impl != string(service.ImplGo) {
			continue
		}
		if verb.name == "swipe" && pages != nil {
			pages.Set(v.Pager(catalog))
		}
		out = append(out, service.Native{Name: verb.name, Handle: v.Serve(verb.handler), Route: verb.route, Repeat: service.Journaled})
	}
	if row, ok := catalog.Verbs["live"]; ok && row.Impl == string(service.ImplGo) {
		// a held session: its touches are journaled one by one, and the device's other calls run beside it
		out = append(out, service.Native{Name: "live", Handle: v.Serve(v.Live()), Repeat: service.Journaled, Concurrent: true, Stream: true})
	}
	if row, ok := catalog.Verbs["scene"]; ok && row.Impl == string(service.ImplGo) {
		// a held session for a drawn viewer: it reads the scene and sets the demand page (a lease a repeat renews), and the
		// device's other calls run beside it
		out = append(out, service.Native{Name: "scene", Handle: v.Serve(v.Scene()), Repeat: service.Converges, Concurrent: true, Stream: true})
	}
	return service.Family{Name: "input", Verbs: out}
}
