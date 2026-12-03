package schema

// Owns reports whether name is a word of the CLI itself, so no extension answers it.
func (c *Catalog) Owns(name string) bool { return IsOperationWord(name) || c.Parser(name) != nil }
