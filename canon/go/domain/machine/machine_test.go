package machine_test

import (
	"errors"
	"testing"

	"frostline/domain/machine"
)

type tag string

func (t tag) String() string { return string(t) }

func TestTableIsClosed(t *testing.T) {
	table := machine.New(machine.R[tag, tag]("a", "go", "b"), machine.R[tag, tag]("b", "back", "a"))
	if err := table.Err(); err != nil {
		t.Fatal(err)
	}
	if to, err := table.Next("a", "go"); err != nil || to != "b" {
		t.Fatalf("a on go: %s, %v", to, err)
	}
	_, err := table.Next("a", "back")
	var illegal *machine.IllegalTransition
	if !errors.As(err, &illegal) || illegal.State != "a" || illegal.Event != "back" || err.Error() != "a cannot accept back" {
		t.Fatalf("illegal pair: %v", err)
	}
	if !table.Allows("b", "a") || table.Allows("a", "a") {
		t.Fatal("Allows disagrees with the rows")
	}
	rows := table.Rows()
	rows[0].To = "z"
	if to, _ := table.Next("a", "go"); to != "b" {
		t.Fatal("Rows exposed the table")
	}
}

func TestDuplicateRowsAreReported(t *testing.T) {
	table := machine.New(machine.R[tag, tag]("a", "go", "b"), machine.R[tag, tag]("a", "go", "c"))
	if table.Err() == nil {
		t.Fatal("duplicate accepted")
	}
	if to, _ := table.Next("a", "go"); to != "b" {
		t.Fatal("the first row must win")
	}
}
