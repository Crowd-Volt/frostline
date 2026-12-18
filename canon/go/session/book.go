package session

import (
	"slices"
	"sync"
)

// Book answers who owns a device (Owners, Holding, Client) from one read of the account's records, made at its first question:
// a call that asks for every row of a listing (`device list`) reads the record folders once, not once a row (#3410). Its answers
// are the store's (the same rules, on the records as they were at that read), so it is for one call that changes no ownership:
// a claim made after the read is not in it.
type Book struct {
	store   *Store
	records []filed
	once    sync.Once
}

// Book is a one-read view of the store's records for one call (Book).
func (s *Store) Book() *Book { return &Book{store: s} }

func (b *Book) read() []filed {
	b.once.Do(func() {
		if b.store != nil {
			b.records = b.store.records()
		}
	})
	return b.records
}

func (b *Book) owners(device string) []owner {
	if device == "" {
		return nil
	}
	if named, ok := NamedOwner(device); ok {
		return []owner{{id: named}}
	}
	if b.store == nil {
		return nil
	}
	return b.store.ownersIn(b.read(), device)
}

// Owners is Store.Owners from the book's read.
func (b *Book) Owners(device string) []ID {
	var ids []ID
	for _, owner := range b.owners(device) {
		if !slices.Contains(ids, owner.id) {
			ids = append(ids, owner.id)
		}
	}
	return ids
}

// Holding is Store.Holding from the book's read: the record of id in the first folder that has one.
func (b *Book) Holding(id ID, device string) (role, ends string) {
	if device == "" {
		return "", ""
	}
	if named, ok := NamedOwner(device); ok {
		if named == id {
			return "session", EndsSession
		}
		return "", ""
	}
	if b.store == nil || !Valid(string(id)) {
		return "", ""
	}
	for _, f := range b.read() {
		if f.record.ID == id {
			return b.store.holdingOf(f.record, device)
		}
	}
	return "", ""
}

// Client is Store.Client from the book's read. An a-ID's session record is read from the caller's folder as the store reads it:
// one file, not a folder.
func (b *Book) Client(device string) *Client {
	if b.store == nil {
		return nil
	}
	return b.store.clientOf(b.owners(device), func(o owner) *Record {
		for _, f := range b.read() {
			if f.record.ID == o.id && f.dir == o.dir {
				return f.record
			}
		}
		return b.store.readIn(o.dir, o.id)
	})
}
