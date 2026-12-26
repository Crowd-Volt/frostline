package remote

import (
	"cmp"
	"slices"

	"frostline/domain/nextstep"
)

// InShell is the next step of a call that a context cannot carry: the same call in a shell on the box. verb is its command ("" for none), whose
// help can be read from here where the context was made over ssh and says how this machine reaches the box.
func (r *Resolved) InShell(verb string) nextstep.Step {
	there := "run the same command in a shell on " + r.boxName()
	if verb == "" || r.SSH == nil {
		return nextstep.Words(there)
	}
	return r.OverSSH(verb, "--help").Hint(there)
}

// OverSSH is a call of the box's own Frostline over ssh. ssh gives its words to one more shell there, so a word that needs quotes is not repeated.
func (r *Resolved) OverSSH(words ...string) nextstep.Step {
	if r.SSH == nil || slices.ContainsFunc(words, func(word string) bool { return nextstep.ShellQuote(word) != word }) {
		return nextstep.Words("run it in a shell on " + r.boxName())
	}
	return nextstep.Program("ssh", slices.Concat(r.SSH.Words(), []string{"frostline"}, words)...)
}

func (r *Resolved) boxName() string { return cmp.Or(HostName(r.URL), "the box") }
