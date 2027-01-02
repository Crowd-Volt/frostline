package lazyre

import "testing"

func TestAPatternAnswersLikeTheCompiledOne(t *testing.T) {
	r := New(`(\w+)@(\w+)`)
	if !r.MatchString("a@b") || r.MatchString("a b") {
		t.Fatal("MatchString is not the pattern's")
	}
	if got := r.ReplaceAllString("x a@b y", "$2 of $1"); got != "x b of a y" {
		t.Fatalf("ReplaceAllString: %q", got)
	}
	if got := r.FindStringSubmatch("a@b"); len(got) != 3 || got[2] != "b" {
		t.Fatalf("FindStringSubmatch: %q", got)
	}
	if first, second := r.Regexp(), r.Regexp(); first != second {
		t.Fatal("the pattern is compiled at every use")
	}
}

// Only a test program compiles at once: there a mistake is found without a use.
func TestAMistakeIsFoundInATest(t *testing.T) {
	defer func() {
		if recover() == nil {
			t.Fatal("a pattern that does not compile was taken")
		}
	}()
	New(`(`)
}
