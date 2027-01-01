package main

import (
	"crypto/sha256"
	"fmt"
	"os"
	"slices"
	"strconv"
	"syscall"
	"unsafe"
)

// treeIdentityMain prints the identity of a tree of files and the number of its entries: what the runner's verdict store
// (ui-runtime-inputs/verdicts.py Store.tree_identity) computes, byte for byte, for the runner that goes on with its work meanwhile. A
// mount inside the tree, an entry that is gone by the time it is looked at and any other trouble is exit 1 without an answer: the store
// then looks for itself. TOKEN is the store's name for the file system, as Python writes it.
func treeIdentityMain(args []string) int {
	if len(args) != 2 {
		return usage()
	}
	digest, n, err := treeIdentity(args[0], args[1])
	if err != nil {
		logf("tree-identity: %v", err)
		return 1
	}
	fmt.Printf("%x %d\n", digest, n)
	return 0
}

// treeIdentity is the sha256 over one line for root and for every entry below it, in the order of the store's walk: the folder that was
// seen last comes first, and the names of a folder in their order.
func treeIdentity(root, token string) ([]byte, int, error) {
	h := sha256.New()
	buf := make([]byte, 0, 1<<16)
	line := func(path string, st *syscall.Stat_t) {
		buf = append(buf, path...)
		buf = append(buf, 0)
		buf = strconv.AppendUint(buf, uint64(st.Mode), 8)
		buf = append(buf, 0, '(')
		buf = append(buf, token...)
		for _, v := range [...]int64{int64(st.Ino), st.Size, st.Mtim.Nano(), st.Ctim.Nano()} { //nolint:gosec // an inode number, written as it is
			buf = append(buf, ", "...)
			buf = strconv.AppendInt(buf, v, 10)
		}
		buf = append(buf, ")\n"...)
		if len(buf) > 60000 {
			h.Write(buf)
			buf = buf[:0]
		}
	}
	var top syscall.Stat_t
	if err := syscall.Lstat(root, &top); err != nil {
		return nil, 0, err
	}
	line(".", &top)
	n := 0
	for stack := []string{""}; len(stack) > 0; {
		rel := stack[len(stack)-1]
		stack = stack[:len(stack)-1]
		below, err := treeFolder(root, rel, top.Dev, line)
		if err != nil {
			return nil, 0, err
		}
		n += below.entries
		stack = append(stack, below.folders...)
	}
	h.Write(buf)
	return h.Sum(nil), n, nil
}

type folderSeen struct {
	entries int
	folders []string
}

// treeFolder gives each entry of the folder REL of ROOT to LINE, in the order of the names, and answers which of them are folders.
func treeFolder(root, rel string, dev uint64, line func(string, *syscall.Stat_t)) (folderSeen, error) {
	var seen folderSeen
	fd, err := syscall.Open(root+"/"+rel, syscall.O_RDONLY|syscall.O_DIRECTORY|syscall.O_NOFOLLOW|syscall.O_CLOEXEC, 0)
	if err != nil {
		return seen, fmt.Errorf("%s: %w", rel, err)
	}
	folder := os.NewFile(uintptr(fd), rel) //nolint:gosec // a descriptor that open just answered
	defer func() { _ = folder.Close() }()
	names, err := folder.Readdirnames(-1)
	if err != nil {
		return seen, err
	}
	slices.Sort(names)
	prefix := rel
	if rel != "" {
		prefix += "/"
	}
	for _, name := range names {
		var st syscall.Stat_t
		if err := lstatAt(fd, name, &st); err != nil {
			return seen, fmt.Errorf("%s%s: %w", prefix, name, err)
		}
		if st.Dev != dev {
			return seen, fmt.Errorf("%s%s is on another file system", prefix, name)
		}
		line(prefix+name, &st)
		if st.Mode&syscall.S_IFMT == syscall.S_IFDIR {
			seen.folders = append(seen.folders, prefix+name)
		}
	}
	seen.entries = len(names)
	return seen, nil
}

// lstatAt is lstat of NAME in the folder FD: with the path, each look would walk down from the root again.
func lstatAt(fd int, name string, st *syscall.Stat_t) error {
	p, err := syscall.BytePtrFromString(name)
	if err != nil {
		return err
	}
	const noFollow = 0x100 // AT_SYMLINK_NOFOLLOW
	if _, _, e := syscall.Syscall6(sysFstatat, uintptr(fd), uintptr(unsafe.Pointer(p)), uintptr(unsafe.Pointer(st)), noFollow, 0, 0); e != 0 {
		return e
	}
	return nil
}
