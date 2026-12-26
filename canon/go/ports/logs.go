package ports

import (
	"context"
	"io"

	"frostline/domain/model"
	"frostline/domain/status"
)

// SoloSession is the key of the solo session in the sessions LogHost.Sessions lists.
const SoloSession = "@solo"

// SoloDevice is the name the verbs give the session started without --device: status reports it, and a call that names it
// means that session. It is reserved: no device can be up under it.
const SoloDevice = "solo"

// LogFile is one log pinned for reading at offsets. It reads no further than the size it had when it was opened; a log that grows
// afterwards is read by the next call.
type LogFile interface {
	io.ReaderAt
	io.Closer
	Size() int64
	// Identity is the file's device and inode.
	Identity() (device, inode uint64)
}

// LogEntry is one entry of a folder of logs.
type LogEntry struct {
	Name string
	// Regular says the folder reports a plain file (an entry of unknown type is not).
	Regular bool
}

// LogRun is one run folder of the box.
type LogRun struct {
	Name string
	// Changed is when the folder last changed, in seconds since the epoch, for newest-first order.
	Changed float64
}

// RunLaunch is what the store recorded of a run's launch: where the app's logs are and the device it ran
// on. It is how a run stays readable after its device's next `up`.
type RunLaunch struct {
	AppRun model.GuestPath
	Device string
}

// RefusedPort is a port of this machine that a device's app asked for and was refused, although a program of the machine listens there: a
// device has a localhost of its own.
type RefusedPort struct {
	Protocol string
	// Asked is how the app named the machine: "localhost", or "address" for one of the machine's other addresses.
	Asked string
	Port  int
}

// LogHost is where `frostline logs` finds the records and the bytes it reads: the stored session records and who owns each run, the
// run folders, and the logs themselves, which are opened pinned beneath the box's state folder (the run's own files are the host's,
// the app's and the device's service logs are the guest's, and none of them is trusted).
type LogHost interface {
	// Session is the stored session record of a device ("solo" for the solo session) as it was written. A device with none matches
	// os.ErrNotExist.
	Session(ctx context.Context, device string) ([]byte, error)
	// Sessions are every stored session record by device key (SoloSession for the solo one).
	Sessions(ctx context.Context) (map[string][]byte, error)
	// RunOwner is the recorded owner of a run, "" when it has none.
	RunOwner(ctx context.Context, run string) (string, error)
	// RunDocReader is the store's documents about a run (the keys it holds, ...).
	RunDocReader
	// RunLaunch is the recorded launch of a run. found is false when none is recorded for the run, or its app-run
	// folder is gone or is a later one of the same name.
	RunLaunch(ctx context.Context, run string) (launch RunLaunch, found bool, err error)
	// Runs lists the run folders newest first; a name beginning with a dot is no run.
	Runs(ctx context.Context) ([]LogRun, error)
	// RunExists says whether name is a folder of the box's runs.
	RunExists(ctx context.Context, name string) (bool, error)
	// Entries lists a folder, sorted. A folder that is not there matches os.ErrNotExist.
	Entries(ctx context.Context, dir model.GuestPath) ([]LogEntry, error)
	// Open pins one log of a folder. A log that is not there matches os.ErrNotExist.
	Open(ctx context.Context, dir model.GuestPath, name string) (LogFile, error)
	// Where is the recorded path of a log in a folder, for the answer that says which file it read.
	Where(dir model.GuestPath, name string) string
	// Liveness is what the host knows of a session's supervisor.
	Liveness(pid int, ino uint64) status.Liveness
	// Secrets are the known secret values the scrubber removes (the lab fixtures' secrets.json).
	Secrets() [][]byte
	// StateDir is the box's state folder, whose runs folder holds the run records.
	StateDir() string
}
