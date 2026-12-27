package session

import (
	"slices"
	"sync"
)

// Book answers who owns a device (Owners, Holding, Client) from one read of the account's records, made at its first question:
// a call that asks for every row of a listing (`device list`) reads the record folders once, not once a row (#3410). Its answers
// are the store's (the same rules, on the records as they were at that read), so it is for one call that changes no ownership:
// a claim made after the read is not in it. A read that fails (Store.records) makes every device not an a-ID the unreadableID
// session's, as the store's own answers do.
type Book struct {
	err     error
	store   *Store
	before  marks // the marks of the moment before the read (Store.owners)
	records []filed
	once    sync.Once
}

// Book is a one-read view of the store's records for one call (Book).
func (s *Store) Book() *Book { return &Book{store: s} }

func (b *Book) read() ([]filed, error) {
	b.once.Do(func() {
		if b.store != nil && !b.store.unopened() {
			b.before = marksNow()
			b.records, b.err = b.store.records()
			if b.err == nil && b.before.ended() { // read once more, as Store.owners does
				b.before = marksNow()
				b.records, b.err = b.store.records()
			}
		}
	})
	return b.records, b.err
}

// marked is device's mark for the records of the book: a pass that ends after the read changes nothing in them.
func (b *Book) marked(device string) bool { return b.before.has(device) || unsettledNow(device) }

func (b *Book) owners(device string) []owner {
	if device == "" {
		return nil
	}
	if named, ok := NamedOwner(device); ok {
		return []owner{{id: named}}
	}
	if b.store == nil || b.store.unopened() { // nil spelled out for nilaway
		return unreadable // no store: who owns the device is not known (Store.owners)
	}
	records, err := b.read()
	if err != nil {
		return unreadable
	}
	return b.store.ownersIn(records, device, b.marked(device))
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
	if b.store == nil || b.store.unopened() || !Valid(string(id)) {
		return "", ""
	}
	records, _ := b.read() // a read that failed holds nothing: the call's own rows and devices are refused too
	for _, f := range records {
		if f.record.ID == id {
			return b.store.holdingOf(f.record, device, b.marked(device))
		}
	}
	return "", ""
}

// Client is Store.Client from the book's read. An a-ID's session record is read from the caller's folder as the store reads it:
// one file, not a folder.
func (b *Book) Client(device string) *Client {
	if b.store == nil || b.store.unopened() { // nil spelled out for nilaway
		return nil
	}
	records, _ := b.read()
	return b.store.clientOf(b.owners(device), func(o owner) *Record {
		for _, f := range records {
			if f.record.ID == o.id && f.dir == o.dir {
				return f.record
			}
		}
		return b.store.readIn(o.dir, o.id)
	})
}
