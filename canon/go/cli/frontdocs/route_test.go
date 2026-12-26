package frontdocs

import (
	"strings"
	"testing"

	"frostline/cli/argparse"
	"frostline/schema"
)

// `frostline help expo` said "did you mean report or expect?" to two of fifty agents: the front answers it, as it does `frostline expo`.
func TestHelpOfAReactNativeWordNamesRn(t *testing.T) {
	t.Parallel()
	catalog, err := schema.Commands()
	if err != nil {
		t.Fatal(err)
	}
	for _, word := range []string{"expo", "metro", "react-native", "reactnative"} {
		refused := HelpRefusal(&catalog, []string{"help", word, "--json"}, argparse.Options{})
		if refused == nil {
			t.Errorf("help %s goes to the tools behind the front", word)
			continue
		}
		if said := refused.Next.Said(""); refused.Message != "no verb '"+word+"'" || said.Next != "frostline rn --help" || !strings.Contains(said.Hint, "rn up opens the project") {
			t.Errorf("help %s: %q, %+v", word, refused.Message, said)
		}
	}
	for _, line := range [][]string{{"help", "tap"}, {"help"}, {"help", "exp"}} {
		if refused := HelpRefusal(&catalog, line, argparse.Options{}); refused != nil {
			t.Errorf("%v is refused here: %+v", line, refused)
		}
	}
}
