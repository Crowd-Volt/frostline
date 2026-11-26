package https

import (
	"context"
	"crypto/sha256"
	"errors"
	"fmt"
	"io"
)

// errUploadBusy is a chunk of a re-upload that arrived while another of the same blob was being read.
var errUploadBusy = errors.New("https: another chunk of this blob is being received")

// putBlob stores one upload request for grant (REVIEW-1671 finding 1): the credential's own upload goes to the core; a blob
// the core already holds for another credential is not a shortcut, the credential must send all of its bytes again, which
// serve hashes and discards (prove). A credential that holds no entry for the blob resumes nothing: it starts at offset 0.
func (s *Server) putBlob(ctx context.Context, grant Grant, d Digest, total, start int64, src io.Reader, n int64) (BlobState, error) {
	mine := s.uploadState(grant, d)
	switch {
	case mine.usable || mine.partial:
		return s.writeOwn(ctx, grant, d, total, start, src)
	case mine.proving:
		return s.prove(ctx, grant, d, total, start, src, n)
	case start != 0:
		return BlobState{}, fmt.Errorf("%w: this token has no upload of the blob to continue", ErrBlobRange)
	}
	cur, err := s.cfg.Blobs.Stat(ctx, d)
	if err != nil {
		return BlobState{}, err //nolint:wrapcheck // the store's own refusal
	}
	switch {
	case cur.Committed && cur.Size != total:
		return BlobState{}, ErrDigestMismatch
	case cur.Committed:
		return s.prove(ctx, grant, d, total, start, src, n)
	case cur.Offset > 0:
		return BlobState{}, fmt.Errorf("%w: another upload of this blob is in progress", ErrBlobRange)
	}
	return s.writeOwn(ctx, grant, d, total, start, src)
}

// writeOwn sends the credential's own bytes to the core and records what it now holds.
func (s *Server) writeOwn(ctx context.Context, grant Grant, d Digest, total, start int64, src io.Reader) (BlobState, error) {
	first := start == 0
	if first {
		if err := s.reserveUpload(grant, d); err != nil {
			return BlobState{}, err
		}
	}
	st, err := s.cfg.Blobs.Write(ctx, d, total, start, src)
	if err != nil {
		switch {
		case errors.Is(err, ErrDigestMismatch):
			if s.cfg.Journal != nil {
				s.cfg.Journal.End(grant, d) // the core discarded the partial
			}
		case first && errors.Is(err, ErrBlobRange):
			// The core refused the first byte: another upload of this blob is there, and none of it is ours. Give the
			// reservation back, so this credential neither reads that upload's progress nor appends to it, now or after a
			// restart (REVIEW-1676-1678-1679, #1678 finding 1).
			if s.endFirstWrite(grant, d, true) && s.cfg.Journal != nil {
				s.cfg.Journal.End(grant, d)
			}
			return st, err //nolint:wrapcheck // the store's own refusal
		}
		if first {
			s.endFirstWrite(grant, d, false)
		}
		return st, err //nolint:wrapcheck // the store's own refusal
	}
	if s.cfg.Journal != nil && !st.Committed {
		s.cfg.Journal.Begin(grant, d, total) // only a write the core accepted: the journal records ownership, not a claim
	}
	if merr := s.markUpload(grant, d, st.Committed); merr != nil {
		return BlobState{}, merr
	}
	if first {
		s.endFirstWrite(grant, d, false)
	}
	if st.Committed && s.cfg.Journal != nil {
		s.cfg.Journal.End(grant, d)
	}
	return st, nil
}

// prove hashes one chunk of a re-upload and discards it. Chunks must arrive in order from offset 0; the credential holds the
// blob once its bytes hash to the digest and the core still has the blob. Any failure forgets the proof, and the client,
// told "missing", starts again.
func (s *Server) prove(ctx context.Context, grant Grant, d Digest, total, start int64, src io.Reader, n int64) (BlobState, error) {
	p, err := s.proofFor(grant, d, total, start)
	if err != nil {
		return BlobState{}, err
	}
	if !p.mu.TryLock() {
		return BlobState{}, errUploadBusy
	}
	defer p.mu.Unlock()
	got, err := io.Copy(p.h, src)
	if err != nil || got != n {
		s.dropProof(grant, d)
		return BlobState{}, fmt.Errorf("https: re-upload chunk: %w", errors.Join(err, io.ErrUnexpectedEOF))
	}
	s.mu.Lock()
	p.off += got
	off := p.off
	s.mu.Unlock()
	if off < total {
		return BlobState{Offset: off, Size: total}, nil
	}
	var sum Digest
	copy(sum[:], p.h.Sum(nil))
	s.dropProof(grant, d)
	if sum != d {
		return BlobState{}, ErrDigestMismatch
	}
	cur, err := s.cfg.Blobs.Stat(ctx, d)
	if err != nil {
		return BlobState{}, err //nolint:wrapcheck // the store's own refusal
	}
	if !cur.Committed || cur.Size != total {
		return BlobState{}, fmt.Errorf("%w: the box no longer holds the blob", ErrBlobRange)
	}
	if merr := s.markUpload(grant, d, true); merr != nil {
		return BlobState{}, merr
	}
	return cur, nil
}

// proofFor finds the credential's proof of d, or starts one at offset 0.
func (s *Server) proofFor(grant Grant, d Digest, total, start int64) (*proof, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	e, err := s.entry(grant, d)
	if err != nil {
		return nil, err
	}
	if e.proof == nil {
		if start != 0 {
			return nil, fmt.Errorf("%w: this token has no upload of the blob to continue", ErrBlobRange)
		}
		e.proof = &proof{h: sha256.New(), total: total}
	}
	if e.proof.off != start || e.proof.total != total {
		return nil, fmt.Errorf("%w: the upload continues at byte %d", ErrBlobRange, e.proof.off)
	}
	if until := s.now().Add(s.cfg.Limits.ParkTTL); until.After(e.until) {
		e.until = until
	}
	return e.proof, nil
}

func (s *Server) dropProof(grant Grant, d Digest) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if e := s.holds[holdKey{name: grant.Name, key: grant.Key, sha: d}]; e != nil {
		e.proof = nil
	}
}
