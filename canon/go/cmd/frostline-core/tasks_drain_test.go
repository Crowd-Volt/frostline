package main

import (
	"testing"
	"time"

	"frostline/service"
)

// L5: the start of a stop's job is a task of the core's drain (service.Tasks, hostfacts.Stopper.Background). A stop of the core
// waits for a start in flight, takes no task once it is stopping, and never waits for a job a start left running.
func TestTheCoresStopDrainsAJobStartButNotTheJob(t *testing.T) {
	tasks := &service.Tasks{}
	b := newBoxPark(t, 3*time.Second, nil, nil, nil, nil, func(cfg *service.Config, _ string) { cfg.Tasks = tasks })
	release, starting, job := make(chan struct{}), make(chan struct{}), make(chan struct{})
	defer close(job)
	if !tasks.Go(func() { close(starting); <-release }) { // a start in flight
		t.Fatal("a serving core refused a task")
	}
	if !tasks.Go(func() { go func() { <-job }() }) { // a start that left its job running: the task itself returns at once
		t.Fatal("a serving core refused a task")
	}
	<-starting
	stopped := make(chan time.Duration, 1)
	began := time.Now()
	go func() { b.srv.Stop(); stopped <- time.Since(began) }()
	select {
	case <-stopped:
		t.Fatal("the stop did not wait for the start in flight")
	case <-time.After(300 * time.Millisecond):
	}
	if tasks.Go(func() { t.Error("a task ran after the stop began") }) {
		t.Fatal("a stopping core took a task")
	}
	close(release)
	select {
	case took := <-stopped:
		if took > 2*time.Second {
			t.Errorf("the stop took %v after the start ended", took)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("the stop waited for the job, not just its start")
	}
}
