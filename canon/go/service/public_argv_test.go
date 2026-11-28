package service

import (
	"maps"
	"slices"
	"testing"

	"frostline/cli/argparse"
	"frostline/schema"
)

// Go round trips do not qualify a command for dispatch. A Python oracle and
// an authorization audit are required before setting an audit flag.
func TestEveryPublicLegacyRouteEncodesItsArguments(t *testing.T) {
	cat := catalog(t)
	// Grammars that need a positional, a required option, or a subcommand.
	custom := map[string][]string{
		"add":        {"/demo.app"},
		"appearance": {"dark"},
		"artifacts":  {"list", "--cursor=--device=foreign"},
		"data":       {"list"},
		"devices":    {"--", "types"},
		"find":       {"Continue"},
		"flow":       {"/flow"},
		"forward":    {"ls"},
		"frame":      {"status"},
		"motion":     {"list"},
		"multitouch": {"--surprise-key=--", "/gesture"},
		"net":        {"probe", "https://example.com/", "--contains=--"},
		"open-url":   {"https://example.com/"},
		"pinch":      {"1.5"},
		"posture":    {"portrait"},
		"push-file":  {"demo", "/source"},
		"record":     {"/out"},
		"remove":     {"demo"},
		"rotate":     {"left"},
		"snapshot":   {"list"},
		"take":       {"/out"},
		"tap-label":  {"Continue"},
		"test":       {"/suite.xctestrun"},
		"trust":      {"list"},
		"wait":       {"--for", "ready"},
		"wait-for":   {"Continue"},
		"watch":      {"--during", "steps.json", "--element", "Card"},
	}
	registered := SchemaDecoders(cat)
	count := 0
	for name, route := range publicLegacyRoutes(cat) {
		count++
		t.Run(name, func(t *testing.T) {
			if name == "forward" { // registered without being audited: only its two reads decode (forwardReadDecoder)
				if registered[name] == nil || route.audited {
					t.Fatalf("forward must be registered through its read decoder and stay out of the audited set")
				}
				return
			}
			if route.audited != (registered[name] != nil) {
				t.Fatalf("audit state does not match dispatch registration")
			}
			if cat.Parser(name) == nil {
				args, err := route.decoder([]byte("{}"))
				if err != nil || args == nil || len(args.Argv()) != 0 {
					t.Fatalf("invalid empty invocation: %v", err)
				}
				return
			}
			parsed, err := argparse.Parse(cat, append([]string{name}, custom[name]...), argparse.Options{})
			if err != nil {
				t.Fatal(err)
			}
			args, err := route.decoder(mustArgs(t, parsed.Args))
			if err != nil {
				t.Fatal(err)
			}
			again, err := argparse.Parse(cat, append([]string{name}, args.Argv()...), argparse.Options{})
			if err != nil {
				t.Fatalf("canonical argv %q: %v", args.Argv(), err)
			}
			if parsed.Verb != again.Verb || !sameArgs(parsed.Args, again.Args) {
				t.Fatalf("canonical argv %q changed %s to %s", args.Argv(), show(parsed.Args), show(again.Args))
			}
		})
		delete(custom, name)
	}
	if count != 56 || len(custom) != 0 {
		t.Fatalf("%d public routes, orphan fixtures: %v", count, custom)
	}
}

func TestLegacySubcommandEncodingRefusesUnknownSelectorsAndFields(t *testing.T) {
	route, ok := publicLegacyRoutes(catalog(t))["artifacts"]
	if !ok {
		t.Fatal("artifacts missing from the public legacy catalog")
	}
	for _, raw := range []string{
		`{"action":"list --device=foreign","cursor":"sample"}`,
		`{"action":"list","dest":"/caller-output"}`,
		`{"action":["list"],"cursor":"sample"}`,
	} {
		if _, err := route.decoder([]byte(raw)); err == nil {
			t.Errorf("unexpected successful encode for %s", raw)
		}
	}
}

func TestExactAuditedLegacySet(t *testing.T) {
	want := []string{"devices", "down", "wait-for", "wait-stable"} // look, screenshot and tap are native Go verbs now
	registered := slices.Sorted(maps.Keys(SchemaDecoders(catalog(t))))
	var got, coreOnly []string
	for _, name := range registered {
		if name == "forward" {
			continue // decoded by forwardReadDecoder, checked in forward_served_decoder_test.go; not an audited legacy route
		}
		status, _ := schema.CoreRoute(name)
		switch status {
		case schema.RoutePublic:
			got = append(got, name)
		case schema.RouteCore:
			coreOnly = append(coreOnly, name)
		default:
			t.Errorf("registered %s without a generated status", name)
		}
	}
	if !slices.Equal(coreOnly, []string{"add", "back", "flow", "key", "multitouch", "ps", "push-file", "record", "relaunch", "swipe", "tap-label", "test", "type", "up", "version", "wait"}) {
		t.Fatalf("core-only dispatch set %v", coreOnly)
	}
	if !slices.Equal(got, want) {
		t.Fatalf("audited dispatch set %v, want %v", got, want)
	}
	for _, name := range []string{"forward", "run", "mcp", "setup", "exec", "serve"} {
		if !legacyNever(name) {
			t.Errorf("%s must never be registered for legacy dispatch", name)
		}
	}
}

func TestNativeVerbsDecodeThroughTheGeneratedGrammar(t *testing.T) {
	got := slices.Sorted(maps.Keys(NativeDecoders(catalog(t))))
	if want := []string{"_blob", "_enroll", "_owner", "_session", "look", "screenshot", "tap", "ui-tree"}; !slices.Equal(got, want) {
		t.Fatalf("native decoders %v, want %v", got, want)
	}
}
