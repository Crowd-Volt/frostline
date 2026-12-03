package observeverbs

import "frostline/service"

// handler is the registered handler of a verb, for the tests that call one directly.
func (v *Verbs) handler(name string) service.Handler {
	if name == "wait-for" || name == "wait-stable" || name == "wait" { // the screen forms of the one verb
		return v.serveWait
	}
	for _, native := range v.Family().Verbs {
		if native.Name == name {
			return native.Handle
		}
	}
	return nil
}
