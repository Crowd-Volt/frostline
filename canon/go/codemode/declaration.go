package codemode

// Declaration is the TypeScript signature of the device method at path (frostline_code_mode.declaration, prefix d.), whatever
// the kit's capabilities: the broker prints it for any catalogued method a call names. False when there is no such method.
func (s *Surface) Declaration(path string) (string, bool) {
	method, ok := s.methods.lookup(path)
	if !ok {
		return "", false
	}
	return declaration(path, method, "d."), true
}
