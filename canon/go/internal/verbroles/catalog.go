package verbroles

import (
	"bytes"
	"encoding/json"
	"fmt"
	"slices"
	"strings"
)

// member is one key of a JSON object with its raw value, in file order.
type member struct {
	key   string
	value json.RawMessage
}

// members decodes one level of a JSON object keeping the key order of the file.
func members(raw json.RawMessage) ([]member, error) {
	decoder := json.NewDecoder(bytes.NewReader(raw))
	if token, err := decoder.Token(); err != nil || token != json.Delim('{') {
		return nil, fmt.Errorf("not an object")
	}
	var result []member
	for decoder.More() {
		token, err := decoder.Token()
		if err != nil {
			return nil, err
		}
		var value json.RawMessage
		if decodeErr := decoder.Decode(&value); decodeErr != nil {
			return nil, decodeErr
		}
		key, _ := token.(string)
		result = append(result, member{key, value})
	}
	return result, nil
}

func object(pairs []member) json.RawMessage {
	var out bytes.Buffer
	out.WriteByte('{')
	for i, pair := range pairs {
		if i > 0 {
			out.WriteByte(',')
		}
		key, _ := json.Marshal(pair.key)
		out.Write(key)
		out.WriteByte(':')
		out.Write(pair.value)
	}
	out.WriteByte('}')
	return out.Bytes()
}

func quote(text string) json.RawMessage {
	data, _ := json.Marshal(text)
	return data
}

// notManifest are the operation fields that are not the verb manifest (the guard, handler binding, policy and kit).
var notManifest = []string{
	"exposure", "site", "impl", "inherits", "core_route", "args", "cli", "agent", "routes", "guesses", "flag_guesses", "examples", "doc",
}

// Catalog is verbs.json v2 split into what the generated Go catalog needs.
type Catalog struct {
	Root         map[string]json.RawMessage
	Verbs        map[string]json.RawMessage // per verb: {name, impl, manifest, grammar, inherits}, the shape the renderers read
	CoreRoutes   json.RawMessage
	Uncatalogued json.RawMessage
	Env          json.RawMessage
	CodeMode     json.RawMessage // code_mode with surface.methods assembled from the operations' agent blocks
	GoVerbs      []string
	Names        []string // every operation path, front-only commands included
}

// Load splits the bytes of verbs.json.
func Load(data []byte) (*Catalog, error) {
	top, err := members(data)
	if err != nil {
		return nil, fmt.Errorf("verbs.json: %w", err)
	}
	fields := map[string]json.RawMessage{}
	for _, m := range top {
		fields[m.key] = m.value
	}
	c := &Catalog{Root: map[string]json.RawMessage{}, Verbs: map[string]json.RawMessage{}, Uncatalogued: fields["uncatalogued"], Env: fields["env_keep"]}
	if err = json.Unmarshal(fields["root"], &c.Root); err != nil {
		return nil, fmt.Errorf("root grammar: %w", err)
	}
	c.Root["extra_verbs"] = fields["root_extra_verbs"]
	ops, err := members(fields["operations"])
	if err != nil {
		return nil, fmt.Errorf("operations: %w", err)
	}
	routes := map[string]string{}
	var methods []member
	verbHints, flagHints := map[string]string{}, map[string]string{}
	meant := []json.RawMessage{} // the script prelude's guesses: [words, the call to write, the method it names]
	if raw := fields["flag_guesses_any"]; raw != nil {
		var anyVerb map[string]string
		if err = json.Unmarshal(raw, &anyVerb); err != nil {
			return nil, fmt.Errorf("flag_guesses_any: %w", err)
		}
		for flag, text := range anyVerb {
			flagHints["* "+flag] = text
		}
	}
	for _, op := range ops {
		parts, decodeErr := members(op.value)
		if decodeErr != nil {
			return nil, fmt.Errorf("operation %s: %w", op.key, decodeErr)
		}
		get := map[string]json.RawMessage{}
		for _, p := range parts {
			get[p.key] = p.value
		}
		c.Names = append(c.Names, op.key)
		var impl string
		_ = json.Unmarshal(get["impl"], &impl)
		if route, ok := get["core_route"]; ok {
			var text string
			_ = json.Unmarshal(route, &text)
			routes[op.key] = text
		}
		var path string
		if agent, ok := get["agent"]; ok {
			method, methodErr := methodOf(agent, get["exposure"])
			if methodErr != nil {
				return nil, fmt.Errorf("operation %s: %w", op.key, methodErr)
			}
			methods = append(methods, method)
			path = method.key
		}
		if guessErr := guesses(op.key, path, get, verbHints, flagHints, &meant); guessErr != nil {
			return nil, guessErr
		}
		if impl == "front" {
			continue
		}
		var manifest []member
		for _, p := range parts {
			if !slices.Contains(notManifest, p.key) {
				manifest = append(manifest, p)
			}
		}
		grammar := json.RawMessage("null")
		if cli, ok := get["cli"]; ok {
			var rebuilt []member
			rest, cliErr := members(cli)
			if cliErr != nil {
				return nil, fmt.Errorf("operation %s cli: %w", op.key, cliErr)
			}
			for _, p := range rest {
				if p.key == "groups" {
					rebuilt = append(rebuilt, member{"arguments", get["args"]})
				}
				rebuilt = append(rebuilt, p)
			}
			grammar = object(rebuilt)
		}
		inherits := json.RawMessage("null")
		if value, ok := get["inherits"]; ok {
			inherits = value
		}
		if impl == "go" {
			c.GoVerbs = append(c.GoVerbs, op.key)
		} else {
			impl = "legacy"
		}
		c.Verbs[op.key] = object([]member{{"name", quote(op.key)}, {"impl", quote(impl)}, {"manifest", object(manifest)}, {"grammar", grammar}, {"inherits", inherits}})
	}
	slices.Sort(c.GoVerbs)
	for key, table := range map[string]map[string]string{"verb_hints": verbHints, "flag_hints": flagHints} {
		if c.Root[key], err = json.Marshal(table); err != nil {
			return nil, err
		}
	}
	if c.CoreRoutes, err = json.Marshal(routes); err != nil {
		return nil, err
	}
	contract, err := members(fields["code_mode"])
	if err != nil {
		return nil, fmt.Errorf("code_mode: %w", err)
	}
	for i, m := range contract {
		if m.key != "surface" {
			continue
		}
		surface, surfaceErr := members(m.value)
		if surfaceErr != nil {
			return nil, surfaceErr
		}
		surface = append(surface, member{"methods", object(methods)})
		list, listErr := json.Marshal(meant)
		if listErr != nil {
			return nil, listErr
		}
		surface = append(surface, member{"guesses", list})
		contract[i].value = object(surface)
	}
	c.CodeMode = object(contract)
	return c, nil
}

// methodOf assembles a Code Mode method of the contract from an operation's agent block: the path is the key, `doc` is the
// description, and the operation's exposure leads.
func methodOf(agent, exposure json.RawMessage) (member, error) {
	parts, err := members(agent)
	if err != nil {
		return member{}, err
	}
	var path string
	method := []member{{"exposure", exposure}}
	for _, p := range parts {
		switch p.key {
		case "path":
			if unmarshalErr := json.Unmarshal(p.value, &path); unmarshalErr != nil {
				return member{}, unmarshalErr
			}
		case "doc":
			method = append(method, member{"description", p.value})
		default:
			method = append(method, p)
		}
	}
	if strings.TrimSpace(path) == "" {
		return member{}, fmt.Errorf("agent block without path")
	}
	return member{path, object(method)}, nil
}

// guesses reads an operation's `guesses` and `flag_guesses` into the three hint tables: the CLI's verb hints and flag hints (the
// Go front and frostline_cliux.py) and the script prelude's list.
func guesses(path, method string, op map[string]json.RawMessage, verbHints, flagHints map[string]string, meant *[]json.RawMessage) error {
	var list []struct {
		Cli   string   `json:"cli"`
		Call  string   `json:"call"`
		Words []string `json:"words"`
	}
	if raw, ok := op["guesses"]; ok {
		if err := json.Unmarshal(raw, &list); err != nil {
			return fmt.Errorf("operation %s guesses: %w", path, err)
		}
	}
	for _, guess := range list {
		if guess.Cli != "" {
			for _, word := range guess.Words {
				verbHints[word] = guess.Cli
			}
		}
		if guess.Call != "" {
			if method == "" {
				return fmt.Errorf("operation %s: a call guess needs an agent block", path)
			}
			entry, err := json.Marshal([]string{strings.Join(guess.Words, " "), guess.Call, method})
			if err != nil {
				return err
			}
			*meant = append(*meant, entry)
		}
	}
	if raw, ok := op["flag_guesses"]; ok {
		var flags map[string]string
		if err := json.Unmarshal(raw, &flags); err != nil {
			return fmt.Errorf("operation %s flag_guesses: %w", path, err)
		}
		for flag, text := range flags {
			flagHints[path+" "+flag] = text
		}
	}
	return nil
}

// Words renders the Go table of the first word of every operation (`state push` is state): the words the front answers as its own.
func Words(names []string) string {
	seen := map[string]bool{}
	var words []string
	for _, name := range names {
		if word := strings.Fields(name)[0]; !seen[word] {
			seen[word] = true
			words = append(words, word)
		}
	}
	slices.Sort(words)
	var result strings.Builder
	result.WriteString("\nvar operationWords = map[string]bool{\n")
	for _, word := range words {
		fmt.Fprintf(&result, "%q: true,\n", word)
	}
	result.WriteString("}\n")
	return result.String()
}

// Tables renders the Go tables of the catalog: the core admission of every verb, the declared roles and authz sets, and the
// words the front answers as its own.
func (c *Catalog) Tables() (string, error) {
	routes, err := Routes(c.CoreRoutes, c.Verbs)
	if err != nil {
		return "", err
	}
	roles, err := Render(c.Verbs)
	if err != nil {
		return "", err
	}
	return routes + roles + Words(c.Names), nil
}

// Dispatch is core-dispatch.json: the core admission of each verb and the verbs the Go core serves (no step among them).
func (c *Catalog) Dispatch() ([]byte, error) {
	var routes map[string]string
	if err := json.Unmarshal(c.CoreRoutes, &routes); err != nil {
		return nil, err
	}
	served := slices.DeleteFunc(slices.Clone(c.GoVerbs), func(name string) bool { return strings.HasPrefix(name, "_") })
	out, err := json.Marshal(struct {
		Verbs map[string]string `json:"verbs"`
		Go    []string          `json:"go"`
	}{routes, served})
	return append(out, '\n'), err
}
