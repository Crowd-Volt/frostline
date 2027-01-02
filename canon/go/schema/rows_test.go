package schema

import "testing"

// A grammar is decoded in the call that needs it, where a broken one could only be refused: every one is decoded here.
func TestEveryGrammarDecodes(t *testing.T) {
	t.Parallel()
	with := 0
	for i := range verbRows {
		row := &verbRows[i]
		if row.key != row.name {
			t.Errorf("%s: its name is %q", row.key, row.name)
		}
		if row.grammar == "" {
			continue
		}
		with++
		if g, err := row.decode(); err != nil || g == nil || g.Prog == "" {
			t.Errorf("%s: %v, grammar %+v", row.key, err, g)
		}
	}
	if with < 100 {
		t.Errorf("only %d verbs with a grammar", with)
	}
}

// Two catalogs share nothing that one could change for the other.
func TestACatalogIsIndependent(t *testing.T) {
	t.Parallel()
	first, err := Commands()
	if err != nil {
		t.Fatal(err)
	}
	second, err := Commands()
	if err != nil {
		t.Fatal(err)
	}
	tap, other := first.Parser("tap"), second.Parser("tap")
	if tap == nil || other == nil {
		t.Fatal("tap has no grammar")
	}
	tap.Arguments[0].Name = "changed"
	first.Verbs["tap"].Manifest[0] = 'x'
	if first.Parser("tap") != tap {
		t.Error("the same catalog answers with another grammar")
	}
	if other.Arguments[0].Name == "changed" || second.Verbs["tap"].Manifest[0] == 'x' {
		t.Error("a change of one catalog is seen in the other")
	}
}

func BenchmarkCommands(b *testing.B) {
	b.ReportAllocs()
	for b.Loop() {
		c, err := Commands()
		if err != nil || c.Parser("tap") == nil {
			b.Fatal(err)
		}
	}
}
