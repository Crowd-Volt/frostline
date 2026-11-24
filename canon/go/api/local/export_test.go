package local

// newTestPolicyFile watches a policy file the test's own user owns.
func newTestPolicyFile(path string) *PolicyFile { return &PolicyFile{path: path, anyOwner: true} }
