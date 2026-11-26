package serve

import (
	"bufio"
	"bytes"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"os"
	"slices"
	"sync"
	"syscall"
	"time"

	"frostline/api/https"
)

const (
	journalFile = "uploads.jsonl"
	journalTemp = ".uploads.jsonl.tmp"
	// journalCompact is the size at which the log is rewritten as its live entries.
	journalCompact = 1 << 20
	// journalCap bounds the live entries kept (and so the restored holds): a bulk push of a bundle needs at most the core's
	// 10,000 blob entries in flight at once only in theory; the writer count is 8 per token.
	journalCap = 4096
	// journalTTL is how long a partial can wait: the core reaps an idle one after an hour.
	journalTTL = time.Hour
	// maxJournalFile is what Open reads.
	maxJournalFile = 8 << 20
)

// Journal is the file behind api/https.UploadJournal: one JSON line per upload request ("b") and per end ("e"), appended
// to dir/uploads.jsonl (0600 in 0700, owned by this account, a symlink refused), compacted on open and when it grows. It
// holds names, digests and numbers only. It is advisory (design W2-serve §2): a failed write is logged and lost, never
// fails an upload, and a line past journalCap or older than an hour is not restored.
type Journal struct {
	log     *slog.Logger
	now     func() time.Time
	f       *os.File
	live    map[journalKey]journalLine
	dir     string
	pending []https.PendingUpload
	size    int64
	mu      sync.Mutex
}

type journalKey struct {
	name string
	sha  string
	key  uint64
}

type journalLine struct {
	At    string `json:"at,omitempty"`
	Op    string `json:"op"`
	Token string `json:"token"`
	Key   string `json:"key"`
	Sha   string `json:"sha"`
	Total int64  `json:"total,omitempty"`
}

// OpenJournal reads dir/uploads.jsonl (creating it) and returns the journal with the uploads still pending. dir must exist,
// be private and be owned by this account.
func OpenJournal(dir string, log *slog.Logger, now func() time.Time) (*Journal, error) {
	if err := privateDir(dir); err != nil {
		return nil, fmt.Errorf("%w: %w", ErrAudit, err)
	}
	j := &Journal{dir: dir, log: log, now: now, live: make(map[journalKey]journalLine)}
	if j.now == nil {
		j.now = time.Now
	}
	path := dir + "/" + journalFile
	f, err := os.OpenFile(path, os.O_RDWR|os.O_APPEND|os.O_CREATE|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0o600) //nolint:gosec // the member's own file
	if err != nil {
		return nil, fmt.Errorf("%w: %w", ErrAudit, err)
	}
	info, err := f.Stat()
	if err != nil || !info.Mode().IsRegular() || info.Size() > maxJournalFile {
		_ = f.Close()
		return nil, fmt.Errorf("%w: the upload journal is not a regular file under %d bytes", ErrAudit, maxJournalFile)
	}
	if err = privateInfo(path, info, false); err != nil {
		_ = f.Close()
		return nil, fmt.Errorf("%w: %w", ErrAudit, err)
	}
	j.f, j.size = f, info.Size()
	j.replay(io.LimitReader(f, maxJournalFile))
	j.pending = j.snapshot()
	if err = j.compact(); err != nil {
		log.Warn("upload journal not compacted", "err", err)
	}
	return j, nil
}

// replay folds the log into the live entries; a line that does not parse (a torn last write) is skipped.
func (j *Journal) replay(r io.Reader) {
	sc := bufio.NewScanner(r)
	sc.Buffer(make([]byte, 0, 4096), 4096)
	for sc.Scan() {
		var l journalLine
		if json.Unmarshal(sc.Bytes(), &l) != nil {
			continue
		}
		key, ok := lineKey(&l)
		if !ok {
			continue
		}
		switch l.Op {
		case "b":
			if at, err := time.Parse(time.RFC3339Nano, l.At); err == nil && l.Total > 0 && at.Add(journalTTL).After(j.now()) {
				j.live[key] = l
			}
		case "e":
			delete(j.live, key)
		}
	}
}

func lineKey(l *journalLine) (journalKey, bool) {
	raw, err := hex.DecodeString(l.Key)
	if err != nil || len(raw) != 8 || len(l.Sha) != 64 || l.Token == "" || len(l.Token) > 64 {
		return journalKey{}, false
	}
	var k uint64
	for _, b := range raw {
		k = k<<8 | uint64(b)
	}
	return journalKey{name: l.Token, key: k, sha: l.Sha}, true
}

func keyHex(k uint64) string {
	var raw [8]byte
	for i := 7; i >= 0; i-- {
		raw[i], k = byte(k), k>>8
	}
	return hex.EncodeToString(raw[:])
}

// snapshot lists the live entries oldest first, as api/https restores them.
func (j *Journal) snapshot() []https.PendingUpload {
	out := make([]https.PendingUpload, 0, len(j.live))
	for key, l := range j.live {
		at, err := time.Parse(time.RFC3339Nano, l.At)
		d, derr := https.ParseDigest(key.sha)
		if err != nil || derr != nil {
			continue
		}
		out = append(out, https.PendingUpload{At: at, Name: https.TokenName(key.name), Sha: d, Key: key.key, Total: l.Total})
	}
	slices.SortFunc(out, func(a, b https.PendingUpload) int { return a.At.Compare(b.At) })
	return out
}

// Pending lists the uploads that were in progress when the journal was opened.
func (j *Journal) Pending() []https.PendingUpload {
	j.mu.Lock()
	defer j.mu.Unlock()
	return slices.Clone(j.pending)
}

// Begin records an upload request of d by grant.
func (j *Journal) Begin(grant https.Grant, d https.Digest, total int64) {
	l := journalLine{At: j.now().UTC().Format(time.RFC3339Nano), Op: "b", Token: string(grant.Name), Key: keyHex(grant.Key), Sha: d.String(), Total: total}
	key, ok := lineKey(&l)
	if !ok {
		return
	}
	j.mu.Lock()
	defer j.mu.Unlock()
	if _, known := j.live[key]; !known && len(j.live) >= journalCap {
		return
	}
	j.live[key] = l
	j.write(&l)
}

// End records that the upload of d by grant ended.
func (j *Journal) End(grant https.Grant, d https.Digest) {
	l := journalLine{Op: "e", Token: string(grant.Name), Key: keyHex(grant.Key), Sha: d.String()}
	key, ok := lineKey(&l)
	if !ok {
		return
	}
	j.mu.Lock()
	defer j.mu.Unlock()
	if _, known := j.live[key]; !known {
		return
	}
	delete(j.live, key)
	j.write(&l)
}

// write appends one line, compacting first when the file is large. The caller holds j.mu.
func (j *Journal) write(l *journalLine) {
	line, err := json.Marshal(l)
	if err != nil || j.f == nil {
		return
	}
	line = append(line, '\n')
	if j.size+int64(len(line)) > journalCompact {
		if cerr := j.compact(); cerr != nil {
			j.log.Warn("upload journal not compacted", "err", cerr)
		}
	}
	n, werr := j.f.Write(line)
	j.size += int64(n)
	if werr != nil {
		j.log.Warn("upload journal write failed", "err", werr)
	}
}

// compact rewrites the file as its live entries, through a temporary file renamed over it. The caller holds j.mu (or owns j).
func (j *Journal) compact() error {
	var buf bytes.Buffer
	for _, l := range j.live {
		line, err := json.Marshal(l)
		if err != nil {
			return fmt.Errorf("serve: journal: %w", err)
		}
		buf.Write(append(line, '\n'))
	}
	tmp := j.dir + "/" + journalTemp
	if err := os.WriteFile(tmp, buf.Bytes(), 0o600); err != nil {
		return fmt.Errorf("serve: journal: %w", err)
	}
	if err := os.Rename(tmp, j.dir+"/"+journalFile); err != nil {
		_ = os.Remove(tmp)
		return fmt.Errorf("serve: journal: %w", err)
	}
	f, err := os.OpenFile(j.dir+"/"+journalFile, os.O_WRONLY|os.O_APPEND|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0) //nolint:gosec // the file just renamed
	if err != nil {
		return fmt.Errorf("serve: journal: %w", err)
	}
	if j.f != nil {
		_ = j.f.Close()
	}
	j.f, j.size = f, int64(buf.Len())
	return nil
}

// Close closes the file.
func (j *Journal) Close() error {
	j.mu.Lock()
	defer j.mu.Unlock()
	if j.f == nil {
		return nil
	}
	err := j.f.Close()
	j.f = nil
	if err != nil && !errors.Is(err, os.ErrClosed) {
		return fmt.Errorf("serve: journal: %w", err)
	}
	return nil
}
