package callerio

import (
	"context"

	"frostline/domain/capturefolder"
	"frostline/domain/motion"
)

// What `frostline motion` asks of the caller's folder: a capture is the caller's own, written with the
// caller's umask (a Code Mode run's is 077, so every file is owner-only), and the core's readers open a fixed set of names
// (domain/capture). The walks send those and nothing else, and an owner-only file among them is sent, not left out.

type folderReadersKey struct{}

type folderReaders struct {
	opens func(name string, dir bool) bool
	// none is the refusal of a remote call's folder that holds none of them, in the reader's words; nil: the bundle's own.
	none func(path string) error
}

// readersOf is the readers of the verb the grammar names, nil for a verb whose folders go whole.
func readersOf(prog string) *folderReaders {
	if prog != "frostline motion" {
		return nil
	}
	return &folderReaders{opens: capturefolder.MotionFile, none: func(path string) error {
		return &InputRefusal{Message: (&motion.ErrNoExport{Where: path}).Error()}
	}}
}

func withFolderReaders(ctx context.Context, readers *folderReaders) context.Context {
	return context.WithValue(ctx, folderReadersKey{}, readers)
}

// readersFrom is the readers a walk under ctx sends, nil for a tree that goes whole.
func readersFrom(ctx context.Context) *folderReaders {
	readers, _ := ctx.Value(folderReadersKey{}).(*folderReaders)
	return readers
}
