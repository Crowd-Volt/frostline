package sqlite

import (
	"context"
	"database/sql"
	"errors"
	"fmt"
	"log/slog"
	"os"
	"strconv"
	"sync/atomic"
	"time"

	"frostline/internal/sampler"
)

// A checkpoint copies the WAL into the database and fsyncs both: with synchronous=NORMAL it is the store's only fsync, and on a
// saturated disk it takes seconds (12-07 lab 4: the store stood still 10 s; 12-11 lab 5: the core sat 3.3 s in fsync on the
// WAL; #3069: two of 370 relaunches failed, their `_session` calls waiting the client's whole 10 s). SQLite's own autocheckpoint
// runs it inside whichever commit takes the WAL past 1000 pages, on the one writer connection, so every write behind that commit
// waited for the disk. The core store turns it off (writerPragmas) and checkpoints on a connection of its own: a commit only
// appends to the WAL, and a slow fsync holds up the checkpointer alone. A PASSIVE checkpoint never waits for a writer and never
// holds one up.
//
// A PASSIVE checkpoint cannot copy the frames a reader still reads, and the WAL starts again from its head only once every frame
// is copied (SQLite's autocheckpoint is PASSIVE too, so this is not new). The writer cuts the WAL file back to
// CheckpointWALBytes each time it starts again (journal_size_limit), so the file stays near its cap once readers let go. A
// RESTART or TRUNCATE checkpoint would force that, but it holds the write lock while it waits for the readers: with a reader
// held, writes waited past their own 2 s busy wait and failed SQLITE_BUSY (TestAHeldReaderDoesNotLetTheWALGrowForever, tried
// 12-14), the stall this file takes off the request path. The checkpointer says so instead when readers keep frames for
// checkpointBehind runs in a row, or the file is past its cap.

// emptyWAL copies the whole WAL into the database and empties its file (a TRUNCATE checkpoint), once, while Open runs and
// before the store serves: the one time a TRUNCATE checkpoint holds no request's write out. A core that died with a long WAL
// (no close, so no checkpoint) starts with an empty one. It waits busyWait at most for another process's reader, and a WAL it
// cannot empty is left to the checkpointer.
func (s *Store) emptyWAL(ctx context.Context) {
	var busy, frames, copied int
	if err := s.db.QueryRowContext(ctx, `PRAGMA wal_checkpoint(TRUNCATE)`).Scan(&busy, &frames, &copied); err != nil {
		slog.Warn("store WAL not emptied at open; the checkpointer copies it", "err", err)
	}
}

// writerPragmas turns off the core store's autocheckpoint (only the checkpointer copies the WAL into the database) and cuts the
// WAL file back to walBytes whenever it starts again from its head.
func writerPragmas(walBytes int64) string {
	if walBytes <= 0 {
		walBytes = checkpointWALBytes
	}
	return "&_pragma=wal_autocheckpoint(0)&_pragma=journal_size_limit(" + strconv.FormatInt(walBytes, 10) + ")"
}

// The checkpointer runs after a number of write transactions it tunes so that each run finds about checkpointFrames WAL frames
// (SQLite's own autocheckpoint pace), and at least every checkpointEvery; a run with nothing new to copy writes nothing and syncs
// nothing. The pace matters: after each complete checkpoint the next commit starts the WAL again, and SQLite syncs the new WAL
// header in that commit, on the writer (lab 10, 12-14 A/B: 25 such fsyncs on the writer's WAL, up to 6.8 s, when the
// checkpointer ran every 200 commits). That sync is what keeps a power loss from replaying an old WAL over newer pages, so it
// stays (synchronous=NORMAL); the checkpointer only makes it no more frequent than SQLite's autocheckpoint did.
const (
	checkpointCommits  = 200  // the first run's count; then tuned between minCommits and maxCommits
	checkpointFrames   = 1000 // the WAL frames a run should find
	minCommits         = 16
	maxCommits         = 1 << 16
	checkpointEvery    = time.Minute
	checkpointWALBytes = 64 << 20
	checkpointBehind   = 3           // PASSIVE runs in a row that left frames behind before the log says so
	checkpointWarn     = time.Minute // the longest the log goes without a word on checkpoints that fail or a WAL kept
	// checkpointClose is how long a close waits for a checkpoint that runs. An fsync cannot be cut short: past this the close
	// goes on and the checkpointer's connection closes when its fsync returns.
	checkpointClose = time.Second
)

// checkpointer is the core store's own checkpoints.
type checkpointer struct {
	db *sql.DB
	// run is one PASSIVE checkpoint: the WAL's frames and how many of them are in the database now.
	run     func(ctx context.Context) (frames, copied int, err error)
	kick    chan struct{}
	stop    context.CancelFunc
	done    chan struct{}
	warned  time.Time // the last word in the log
	wal     string    // the WAL file's path
	commits atomic.Int64
	every   time.Duration
	after   atomic.Int64 // the write transactions between two runs (tuned)
	walCap  int64
	behind  int // PASSIVE runs in a row that left frames behind
}

// startCheckpointer opens the checkpointer's connection to the database at path (dsn) and starts it.
func startCheckpointer(ctx context.Context, path, dsn string, opts *Options) (*checkpointer, error) {
	c, err := newCheckpointer(ctx, path, dsn, opts)
	if err != nil {
		return nil, err
	}
	c.start(ctx)
	return c, nil
}

// start runs the checkpointer until close.
func (c *checkpointer) start(ctx context.Context) {
	run, stop := context.WithCancel(context.WithoutCancel(ctx)) // it outlives the open that starts it; close stops it
	c.stop = stop
	go c.loop(run)
}

// newCheckpointer is startCheckpointer before it starts.
func newCheckpointer(ctx context.Context, path, dsn string, opts *Options) (*checkpointer, error) {
	db, err := sql.Open("sqlite", dsn)
	if err != nil {
		return nil, fmt.Errorf("sqlite: open checkpointer: %w", err)
	}
	db.SetMaxOpenConns(1)
	db.SetMaxIdleConns(1)
	db.SetConnMaxLifetime(0)
	if err := db.PingContext(ctx); err != nil {
		return nil, errors.Join(fmt.Errorf("sqlite: open checkpointer: %w", err), db.Close())
	}
	c := &checkpointer{db: db, wal: path + "-wal", every: opts.CheckpointEvery, walCap: opts.CheckpointWALBytes,
		kick: make(chan struct{}, 1), stop: func() {}, done: make(chan struct{})}
	c.after.Store(int64(opts.CheckpointCommits))
	c.run = c.checkpoint
	if c.every <= 0 {
		c.every = checkpointEvery
	}
	if c.after.Load() <= 0 {
		c.after.Store(checkpointCommits)
	}
	if c.walCap <= 0 {
		c.walCap = checkpointWALBytes
	}
	return c, nil
}

// committed counts a write transaction and wakes the checkpointer at every after-th. nil (a token database) counts nothing.
func (c *checkpointer) committed() {
	if c == nil || c.commits.Add(1) < c.after.Load() {
		return
	}
	select {
	case c.kick <- struct{}{}:
	default:
	}
}

// loop runs a checkpoint when committed kicks it and at least every c.every (a write-behind: the WAL's copy is coalesced into
// one run, and nothing waits for it), until ctx ends.
func (c *checkpointer) loop(ctx context.Context) {
	defer close(c.done)
	_ = sampler.Wake(ctx, sampler.WriteBehind, c.every, func() <-chan struct{} { return c.kick }, func(ctx context.Context) (bool, error) {
		c.commits.Store(0)
		if err := c.once(ctx); err != nil && ctx.Err() == nil && c.warn() {
			slog.Warn("store checkpoint failed; the WAL grows until one succeeds", "err", err)
		}
		return false, nil
	})
}

// once is one PASSIVE checkpoint. It says so when readers keep the WAL's frames from it run after run, or the file is past its cap.
func (c *checkpointer) once(ctx context.Context) error {
	frames, copied, err := c.run(ctx)
	if err != nil {
		return err
	}
	if frames > copied {
		c.behind++
	} else {
		c.behind = 0
	}
	c.pace(frames)
	if size := c.walBytes(); (c.behind >= checkpointBehind || size > c.walCap) && c.warn() {
		slog.Warn("store WAL kept by readers; it is copied and cut back when they end", "bytes", size, "wal_frames", frames,
			"wal_copied", copied, "runs", c.behind)
	}
	return nil
}

// pace tunes the commits between runs so that a run finds about checkpointFrames frames: twice as many when this one found under
// half of them, half as many when it found over twice as many.
func (c *checkpointer) pace(frames int) {
	switch after := c.after.Load(); {
	case frames < checkpointFrames/2:
		c.after.Store(min(after*2, maxCommits))
	case frames > checkpointFrames*2:
		c.after.Store(max(after/2, minCommits))
	}
}

// warn says whether the log may have another word now (one a checkpointWarn).
func (c *checkpointer) warn() bool {
	if time.Since(c.warned) < checkpointWarn {
		return false
	}
	c.warned = time.Now()
	return true
}

// walBytes is the WAL file's size, 0 when it cannot be read.
func (c *checkpointer) walBytes() int64 {
	fi, err := os.Stat(c.wal)
	if err != nil {
		return 0
	}
	return fi.Size()
}

// checkpoint is c.run: PRAGMA wal_checkpoint(PASSIVE) on the checkpointer's own connection.
func (c *checkpointer) checkpoint(ctx context.Context) (frames, copied int, err error) {
	var busy int
	if err := c.db.QueryRowContext(ctx, `PRAGMA wal_checkpoint(PASSIVE)`).Scan(&busy, &frames, &copied); err != nil {
		return 0, 0, fmt.Errorf("sqlite: checkpoint: %w", err)
	}
	return frames, copied, nil
}

// close stops the checkpointer and closes its connection. It waits checkpointClose at most for a checkpoint that runs (an
// interrupted copy ends at once, an fsync does not); past that the connection closes when the checkpoint returns.
func (c *checkpointer) close() error {
	if c == nil {
		return nil
	}
	c.stop()
	select {
	case <-c.done:
	case <-time.After(checkpointClose):
		go func() {
			<-c.done
			_ = c.db.Close()
		}()
		return nil
	}
	if err := c.db.Close(); err != nil {
		return fmt.Errorf("sqlite: close checkpointer: %w", err)
	}
	return nil
}
