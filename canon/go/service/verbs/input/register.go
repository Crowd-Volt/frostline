package inputverbs

import (
	"slices"

	"frostline/schema"
	"frostline/service"
)

// Native lists the input verbs the installed schema has the core serve.
func Native(catalog *schema.Catalog) []string {
	var out []string
	for _, name := range []string{"swipe", "key", "back", "type"} {
		if verb, ok := catalog.Verbs[name]; ok && verb.Impl == string(service.ImplGo) {
			out = append(out, name)
		}
	}
	return out
}

// Register adds the handlers and decoders of the named verbs to the core's configuration, whose maps exist.
func (v *Verbs) Register(cfg *service.Config, catalog *schema.Catalog, names []string, pages *service.PageSlot) {
	handlers := map[string]Handler{"swipe": v.Swipe(), "key": v.Key(), "back": v.Back(), "type": v.Type()}
	if pages != nil && slices.Contains(names, "swipe") {
		pages.Set(v.Pager(catalog))
	}
	for _, name := range names {
		if handler, ok := handlers[name]; ok {
			cfg.Handlers[name] = v.Serve(handler)
			cfg.Decoders[name] = service.SchemaDecoder(catalog, name)
		}
	}
}
