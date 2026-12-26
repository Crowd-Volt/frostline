package metrolog

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// The forms are Expo's (@expo/cli 55 and 57: MetroTerminalReporter, getStackAsFormattedLog) and Metro's own (metro 0.80 to 0.84: logToConsole).
const (
	expoStart = "\x1b[1miOS\x1b[0m Bundled 812ms node_modules/expo-router/entry.js (1204 modules)\n LOG  hello\n"
	expoPress = "\x1b[41m\x1b[1m ERROR \x1b[22m\x1b[49m [TypeError: undefined is not a function]\n\n\x1b[1mCode: index.tsx\x1b[22m\n" +
		"  10 |   const send = undefined;\n  11 |   return (\n> 12 |     <Pressable onPress={() => send()}>\n     |                                   ^\n  13 |       <Text>Send</Text>\n" +
		"\x1b[90mCall Stack\x1b[39m\n  onPress (app/index.tsx:12:35)\n  Pressability.onResponderRelease (node_modules/react-native/Libraries/Pressability/Pressability.js:612:9)\n" +
		"  Home (app/index.tsx:11:3)\n"
	// An app that dies at its start: its own error, twice, then one of React that only follows (Expo 58).
	expoDies = " ERROR  [TypeError: Cannot read property 'load' of undefined] \n\nCode: _layout.tsx\n  7 | const theme = undefined;\n> 8 | theme.load(\"paper\");\n    |           ^\n" +
		"Call Stack\n  <global> (src/app/_layout.tsx:8:11)\n  exports.useMemo (node_modules/react/cjs/react.development.js:1297:41)\n"
	reactFollows = " ERROR  [TypeError: Cannot read property 'ErrorBoundary' of undefined] \n\nCode: react.development.js\n  1296 |     exports.useMemo = function (create, deps) {\n" +
		"> 1297 |       return resolveDispatcher().useMemo(create, deps);\n       |                                         ^\nCall Stack\n  exports.useMemo (node_modules/react/cjs/react.development.js:1297:41)\n"
	expoRouter = " ERROR  [TypeError: Cannot read property 'name' of undefined] \n\nCode: sent.tsx\n> 11 |       <Text style={s.title}>{`Sent to ${card.person.name}`}</Text>\n     |  ^\nCall Stack\n  Sent (app/sent.tsx:11:52)\n" +
		" ERROR  The above error occurred in the <Sent> component.\n"
)

func one(t *testing.T, text string) (Row, *Error) {
	t.Helper()
	rows, last := parse(text)
	if len(rows) == 0 {
		t.Fatal("no row")
	}
	return rows[len(rows)-1], last
}

func written(v any) string { out, _ := json.Marshal(v); return string(out) }

func TestAnErrorHasItsMessageAndTheProjectsOwnLine(t *testing.T) {
	row, last := one(t, expoStart+expoPress)
	if want := `{"level":"error","message":"TypeError: undefined is not a function","at":"app/index.tsx:12","code":"\u003cPressable onPress={() =\u003e send()}\u003e",` +
		`"stack":["onPress (app/index.tsx:12:35)","Home (app/index.tsx:11:3)"]}`; written(row) != want {
		t.Errorf("the row is %s, want %s", written(row), want)
	}
	if last == nil || last.Message != row.Message || last.At != "app/index.tsx:12" || last.Code == "" {
		t.Errorf("the last error is %s", written(last))
	}
}

func TestTheComponentsUnderAnErrorAreNotItsPlace(t *testing.T) {
	// As Expo 58 writes it: a space behind the last frame, then the components around the one that failed, with code of their own.
	layout := "\nCode: _layout.tsx\n  3 | export default function Layout() {\n> 4 |   return <Stack />;\n    |          ^\n  5 | }\nCall Stack\n  Layout (src/app/_layout.tsx:4:10)\n"
	row, _ := one(t, expoStart+" ERROR  [TypeError: no name] \n\nCode: sent.tsx\n> 11 |     <Text>{card.person.name}</Text>\n     |                        ^\nCall Stack\n  Sent (src/app/sent.tsx:11:52) \n"+layout)
	if want := `{"level":"error","message":"TypeError: no name","at":"src/app/sent.tsx:11","code":"\u003cText\u003e{card.person.name}\u003c/Text\u003e","stack":["Sent (src/app/sent.tsx:11:52)"]}`; written(row) != want {
		t.Errorf("the row is %s, want %s", written(row), want)
	}
	// An error inside of a package has no place of its own: there the component is what helps.
	if row, _ = one(t, expoStart+strings.TrimSuffix(reactFollows, "\n")+" \n"+layout); row.At != "src/app/_layout.tsx:4" || row.Code != "return <Stack />;" {
		t.Errorf("the row is %s", written(row))
	}
}

// parse is a log's rows and the last error since the app was loaded.
func parse(text string) ([]Row, *Error) {
	rows, loaded := split(text, "")
	return rows, newest(rows[loaded:], nil)
}

func TestTheLastErrorIsTheOneThatSaysWhy(t *testing.T) {
	for name, c := range map[string]struct{ text, message, at string }{
		"React's words about it after it": {expoStart + expoRouter, "TypeError: Cannot read property 'name' of undefined", "app/sent.tsx:11"},
		"told twice, once with its place": {expoStart + " ERROR  [TypeError: x is not a function]\n\nCall Stack\n  go (src/a.ts:4:2)\niOS  ERROR  Unhandled JS Exception: TypeError: x is not a function\n",
			"TypeError: x is not a function", "src/a.ts:4"},
		"at the start of the app": {"iOS Bundled 45ms index.js (1 module)\niOS  ERROR  Unhandled JS Exception: [runtime not ready]: Error: Cannot find native module 'ExpoWidgets'\n" +
			" ERROR  [runtime not ready]: Error: Cannot find native module 'ExpoWidgets'\n", "Error: Cannot find native module 'ExpoWidgets'", ""},
		"its own error, then those of React that follow": {expoStart + expoDies + expoDies + reactFollows, "TypeError: Cannot read property 'load' of undefined", "src/app/_layout.tsx:8"},
		"a later one of its own, without a place":        {expoStart + expoDies + " LOG  on we go\n" + reactFollows, "TypeError: Cannot read property 'ErrorBoundary' of undefined", ""},
		"React Native's own command line":                {" BUNDLE  ./index.js\n\n ERROR  TypeError: undefined is not a function, js engine: hermes\n", "TypeError: undefined is not a function", ""},
		"React Native 0.76":                              {" (NOBRIDGE) LOG  Bridgeless mode is enabled\n (NOBRIDGE) ERROR  Error: no\n", "Error: no", ""},
		"a file that Metro cannot read": {expoStart + " ERROR  SyntaxError in app/sent.tsx: /work/fern/app/sent.tsx: Unexpected token (1:22)\n\n> 1 | export const shared = ;\n    |                       ^\n",
			"SyntaxError in app/sent.tsx: /work/fern/app/sent.tsx: Unexpected token (1:22)", "app/sent.tsx:1"},
		"a promise that nothing waited for, after another error": {expoStart + expoPress + " ERROR  [Error: Uncaught (in promise, id: 0): \"Error: no server\"] \n", "Error: no server", ""},
		"the same as a warning, React Native 0.76":               {expoStart + expoPress + " (NOBRIDGE) WARN  Possible unhandled promise rejection (id: 3):\nError: no server\n", "Error: no server", ""},
		"a screen that was loaded later":                         {expoStart + "iOS Bundled 24ms app/sent.tsx (3 modules)\n" + expoRouter, "TypeError: Cannot read property 'name' of undefined", "app/sent.tsx:11"},
	} {
		if _, last := parse(c.text); last == nil || last.Message != c.message || last.At != c.at {
			t.Errorf("%s: %s", name, written(last))
		}
	}
}

// The words are those of React 19 and React Native 0.88, as Expo's terminal had them on 12-26: a warning is an ERROR line too.
func TestAWarningThatConsoleErrorPrintsIsNotTheAppsError(t *testing.T) {
	warnings := []string{
		"Each child in a list should have a unique \"key\" prop.\n\nCheck the render method of `RCTView`. It was passed a child from Plants. See https://react.dev/link/warning-keys for more information.",
		"Warning: Each child in a list should have a unique \"key\" prop.%s\n",
		"Cannot update a component (`App`) while rendering a different component (`Plants`). To locate the bad setState() call inside `Plants`, follow the stack trace",
		"VirtualizedLists should never be nested inside plain ScrollViews with the same orientation",
		"Could not save the plant: 500", "[1, 2]", "[\"Error: a\"]", "{\"error\": \"no\"}",
		"[auth] going on without a login", "[Layout children]: No route named \"x\" exists", "[auth] 2 of 3 [ok]",
		"Login Error: wrong password", "API Error: 500",
	}
	for _, text := range warnings {
		rows, last := parse(expoStart + " ERROR  " + text + "\n")
		if last != nil || rows[len(rows)-1].Level != "error" {
			t.Errorf("%q: %s of %s", text, written(last), written(rows))
		}
		if _, last = parse(expoStart + expoPress + " ERROR  " + text + "\n"); last == nil || last.At != "app/index.tsx:12" {
			t.Errorf("%q hides the error before it: %s", text, written(last))
		}
	}
	const missing = "TypeError: Cannot read property 'save' of undefined"
	for text, want := range map[string]string{
		" ERROR  [no water left] \n":                 "no water left", // throw "no water left"
		" ERROR  Could not save [" + missing + "]\n": "Could not save [" + missing + "]",
		" ERROR  [PaymentDeclined: card]\n":          "PaymentDeclined: card",
		" ERROR  [no water\nleft] \n":                "no water",
		" ERROR  [TypeError: a[0] is no function]\n": "TypeError: a[0] is no function",
		" ERROR  [api] failed [" + missing + "]\n":   "[api] failed [" + missing + "]",
		" ERROR  Invariant Violation: no view\n":     "Invariant Violation: no view",
		// a promise that nothing waited for: React Native 0.88, and the warning of 0.76
		" ERROR  Uncaught (in promise, id: 0): \"" + missing + "\"\n":                        missing,
		" ERROR  [Error: Uncaught (in promise, id: 0): \"" + missing + "\"] \n":              missing,
		" (NOBRIDGE) WARN  Possible unhandled promise rejection (id: 3):\n" + missing + "\n": missing,
	} {
		if _, last := parse(expoStart + text); last == nil || last.Message != want {
			t.Errorf("%q: %s, want %q", text, written(last), want)
		}
	}
}

func TestAnErrorBeforeTheAppWasLoadedAnewIsOver(t *testing.T) {
	rows, last := parse(expoStart + expoPress + expoStart + " WARN  SafeAreaView has been deprecated\n")
	if last != nil || len(rows) != 4 || rows[1].Level != "error" || rows[3].Level != "warn" {
		t.Errorf("%s and %s", written(last), written(rows))
	}
	if _, last = parse(expoStart + expoPress + "iOS Bundling failed 30ms index.ts (1 module)\n"); last == nil {
		t.Error("a load that failed took the error away")
	}
}

// The app's first file has the name that package.json gives it, and a page that is loaded later may be called index.
func TestALoadIsOneOfTheAppsOwnFirstFile(t *testing.T) {
	load := func(file string) string { return "iOS Bundled 8ms " + file + " (3 modules)\n" }
	for _, first := range []string{"node_modules/expo/AppEntry.js", "src/bootstrap.ts", "my app/index.js", "node_modules/expo-router/entry.js"} {
		if _, last := parse(load(first) + expoPress + load(first)); last != nil {
			t.Errorf("%s was loaded anew: %s", first, written(last))
		}
		for _, later := range []string{"app/settings/index.tsx", "node_modules/date-fns/index.js"} {
			if _, last := parse(load(first) + expoPress + load(later)); last == nil {
				t.Errorf("%s after %s took the error away", later, first)
			}
		}
	}
	name := filepath.Join(t.TempDir(), "metro.log") // the start is out of the window that is read
	for text, want := range map[string]bool{expoPress + load("app/index.tsx"): true, expoPress + load("src/bootstrap.ts"): false} {
		if err := os.WriteFile(name, []byte(load("src/bootstrap.ts")+strings.Repeat(" LOG  more\n", window/10)+text), 0o600); err != nil {
			t.Fatal(err)
		}
		if read, err := Read(name, 0, ""); err != nil || read == nil {
			t.Errorf("not read: %v", err)
		} else if !read.Cut || (read.Last != nil) != want {
			t.Errorf("%s, want an error: %v", written(read.Last), want)
		}
	}
}

func TestOneErrorEndsWhereTheNextLineOfThePackagerBegins(t *testing.T) {
	rows, _ := parse(expoPress + "› Reloading apps\nplain words\n LOG  {\n  \"a\": 1\n}\n" + strings.Repeat("x\n", 200))
	if len(rows) != 2 || rows[1].Message != "{\n  \"a\": 1\n}" {
		t.Errorf("%s", written(rows))
	}
}

func TestReadKeepsWhatHoldsThePatternAndTellsTheErrorAllTheSame(t *testing.T) {
	name := filepath.Join(t.TempDir(), "metro.log")
	if err := os.WriteFile(name, []byte(expoStart+expoPress+" LOG  half"), 0o600); err != nil {
		t.Fatal(err)
	}
	read, err := Read(name, 0, "hello")
	if err != nil || len(read.Rows) != 1 || read.Last == nil || read.Cut {
		t.Fatalf("%v: %s", err, written(read))
	}
	if err = os.Symlink(name, name+".link"); err != nil {
		t.Fatal(err)
	}
	if _, err = Read(name+".link", 0, ""); err == nil {
		t.Error("a link was followed")
	}
}
