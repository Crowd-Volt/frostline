package locator

// Named is what the last-action record keeps of a visible node that has a name: the name (label, else text, else identifier) and
// the class and identifier the node's fingerprint is made of. An empty class or identifier is one the guest did not send.
type Named struct{ Name, Class, ID string }
