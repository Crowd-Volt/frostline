package ports

// FileLook is what a path is, as the core's own account sees it.
type FileLook struct {
	// Real is the path with its links resolved and a leading ~ expanded: the one that was judged and looked at.
	Real string
	// Account is the name of the account that looked, for a refusal to name.
	Account string
	Bytes   int64
	// Errno is the operating system's code when the path could not be looked at for a reason other than being absent or private.
	Errno  int
	Exists bool
	// Denied says the account may not look at the path.
	Denied bool
}

// FileWatch is how the core looks at a path a caller named (`wait --for file`): one read of the path, and the device folders a member
// may name. It changes nothing.
type FileWatch interface {
	// Look resolves path and says what it is.
	Look(path string) FileLook
	// DeviceTrees are the folders of the box's devices, each with its links resolved, by device name.
	DeviceTrees() (map[string]string, error)
}
