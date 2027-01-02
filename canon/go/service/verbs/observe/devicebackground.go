package observeverbs

import (
	"context"
	"encoding/json"
	"fmt"
	"slices"
	"strconv"
	"strings"
	"time"

	"frostline/domain/nextstep"
	"frostline/domain/observe"
	"frostline/ports"
	"frostline/schema"
	"frostline/service"
)

// `device background-task [ID]`: run a background task of the app (BGTaskScheduler) now, or say which it registered. iOS runs one when it
// likes, and in a simulator never. The observer that the runtime loads into every app hands the app's own handler a task of Apple's class
// (runtime/linux-ui-observer/background_tasks.m). The answer comes from the app's process: its texts are cut and its lists bounded here.

const (
	taskWait       = 30.0 // seconds for the app to say that it is done: about what iOS gives an app refresh
	taskWaitMax    = 240.0
	taskAfterwards = 5 * time.Second // to say that it is done, once its time is over
	taskPoll       = 100 * time.Millisecond
	taskAskWait    = 10 * time.Second
	tasksMost      = 64
	taskNameMost   = 200
)

type taskRun struct {
	Kind    string  `json:"kind"`
	MS      float64 `json:"ms"`
	Done    bool    `json:"done"`
	Success bool    `json:"success"`
	Expired bool    `json:"expired"`
}

type taskAnswer struct {
	Runs       map[string]taskRun `json:"runs"`
	Status     string             `json:"status"`
	Registered []string           `json:"registered"`
	Modes      []string           `json:"modes"`
	Run        taskRun            `json:"run"`
}

// taskKind is the kind of a task that the call did not name: the app's Info.plist says it when it has one of the two.
func taskKind(modes []string) string {
	fetch, processing := slices.Contains(modes, "fetch"), slices.Contains(modes, "processing")
	switch {
	case fetch && !processing:
		return "refresh"
	case processing && !fetch:
		return "processing"
	}
	return ""
}

// taskSeconds are the two times of a call; the second is why they do not do.
func taskSeconds(args *schema.DeviceBackgroundTaskArgs) (wait, expire float64, wrong string) {
	wait = taskWait
	if args.Timeout != nil {
		wait = *args.Timeout
	}
	if !(wait >= 0.1 && wait <= taskWaitMax) {
		return 0, 0, fmt.Sprintf("--timeout is 0.1 to %g seconds", taskWaitMax)
	}
	expire = -1
	if args.ExpireAfter != nil {
		if expire = *args.ExpireAfter; !(expire >= 0 && expire < wait) {
			return 0, 0, fmt.Sprintf("--expire-after is 0 or more, and less than --timeout (%g s)", wait)
		}
	}
	return wait, expire, ""
}

func (v *Verbs) backgroundTask(ctx context.Context, c *service.Request) (service.Reply, error) {
	r := v.begin(c, "device background-task")
	args, ok := service.TypedArguments(c.Args).(*schema.DeviceBackgroundTaskArgs)
	if !ok {
		return r.failed(fail("usage", "invalid device background-task arguments")), nil
	}
	help := nextstep.Help("device background-task")
	id, kind := said(args.Task), said(args.Kind)
	wait, expire, wrong := taskSeconds(args)
	switch {
	case wrong != "":
	case len(id) > taskNameMost:
		wrong = fmt.Sprintf("an identifier has at most %d characters here", taskNameMost)
	case id == "" && (kind != "" || args.Timeout != nil || args.ExpireAfter != nil):
		wrong = "which task? device background-task alone lists those that the app registered"
	}
	if wrong != "" {
		return r.failed(fail("usage", wrong).WithStep(help)), nil
	}
	device, refused, ok := v.openedURL(ctx, c, r, "device background-task")
	if !ok {
		return refused, nil
	}
	defer device.Close()
	session := device.Session()
	if session.UnderTest {
		return r.failed(fail("unsupported", "A UI test runs on this device: its runner would answer. Start the app with frostline up for it.").WithStep(help)), nil
	}
	if exited, record := device.AppExited(ctx); exited {
		return r.failed(urlAppGone(&session, record)), nil
	}
	all, f := taskSay(ctx, device, "task-list", nil)
	if f != nil {
		return r.failed(f), nil
	}
	if id == "" {
		return r.finish(r.tasks(all)), nil
	}
	if f = taskKnown(all, id); f != nil {
		return r.failed(f), nil
	}
	if kind == "" {
		if kind = taskKind(all.Modes); kind == "" {
			return r.failed(fail("usage", "Is it an app refresh or a processing task? The app's Info.plist has both background modes, or none, and its handler takes one.").
				WithStep(nextstep.Frostline("device", "background-task", id, "--kind", "refresh").Or(nextstep.Frostline("device", "background-task", id, "--kind", "processing")))), nil
		}
	}
	if _, f = taskSay(ctx, device, "task-run", map[string]any{"id": id, "kind": kind}); f != nil {
		return r.failed(f), nil
	}
	run, f := v.taskRuns(ctx, device, id, wait, expire)
	if f != nil {
		if exited, record := device.AppExited(ctx); exited { // its handler brought it down
			f = urlAppGone(&session, record)
		}
		return r.failed(f), nil
	}
	return r.finish(newObject().set("ok", true).set("task", id).set("kind", kind).set("success", run.Success).set("expired", run.Expired).set("took_ms", min(max(int64(run.MS), 0), 1e9))), nil
}

// taskRuns waits until the app says that the task is done, and tells it on the way that its time is over when the call wants that.
func (v *Verbs) taskRuns(ctx context.Context, device ports.URLDevice, id string, wait, expire float64) (taskRun, *service.Failure) {
	name := map[string]any{"id": id}
	began := v.Clock.Now()
	end := began.Add(time.Duration(wait * float64(time.Second)))
	told := expire < 0
	for {
		now, f := taskSay(ctx, device, "task-state", name)
		if f != nil {
			return taskRun{}, f
		}
		if now.Run.Done {
			return now.Run, nil
		}
		at := v.Clock.Now()
		switch {
		case !told && at.Sub(began).Seconds() >= expire:
			told = true
			if _, f = taskSay(ctx, device, "task-expire", name); f != nil {
				return taskRun{}, f
			}
			end = at.Add(taskAfterwards)
		case at.After(end):
			if expire >= 0 {
				return taskRun{}, fail("timeout", fmt.Sprintf("Its time was over, its expiration handler ran, and the task did not say within %g s that it is done: iOS ends such an app.", taskAfterwards.Seconds()))
			}
			return taskRun{}, fail("timeout", fmt.Sprintf("The handler ran and did not call setTaskCompleted within %g s: iOS ends an app whose time is over.", wait)).
				WithStep(nextstep.Frostline("device", "background-task", id, "--expire-after", "5").Hint("after a relaunch: does it stop when iOS says so?"))
		}
		if err := v.Clock.Wait(ctx, taskPoll); err != nil {
			return taskRun{}, readFailure(err)
		}
	}
}

// taskKnown refuses an identifier that the app did not register, and names those it did.
func taskKnown(all *taskAnswer, id string) *service.Failure {
	if slices.Contains(all.Registered, id) {
		return nil
	}
	if len(all.Registered) == 0 {
		return fail("not-found", "The app registered no background task (BGTaskScheduler.shared.register, before it finished launching).")
	}
	names := all.Registered[:min(len(all.Registered), 8)]
	quoted := make([]string, len(names))
	for i, name := range names {
		quoted[i] = strconv.Quote(taskName(name))
	}
	return fail("not-found", "The app registered no background task "+strconv.Quote(id)+"; it has "+strings.Join(quoted, ", ")+".").WithStep(nextstep.Frostline("device", "background-task"))
}

func taskName(name string) string {
	name = observe.TerminalText(name)
	if len(name) > taskNameMost {
		name = strings.ToValidUTF8(name[:taskNameMost], "") + "…"
	}
	return name
}

// tasks is the answer of a call without an identifier.
func (r *run) tasks(all *taskAnswer) *object {
	list := []map[string]any{}
	for _, id := range all.Registered[:min(len(all.Registered), tasksMost)] {
		one := map[string]any{"task": taskName(id)}
		if last, ran := all.Runs[id]; ran {
			one["running"] = !last.Done
			if last.Done {
				one["success"] = last.Success
			}
		}
		list = append(list, one)
	}
	out := newObject().set("ok", true).set("tasks", list)
	if kind := taskKind(all.Modes); kind != "" {
		out.set("kind", kind)
	}
	if len(all.Registered) > tasksMost {
		out.set("left_out", len(all.Registered)-tasksMost)
	}
	if len(list) != 0 {
		if first, same := list[0]["task"].(string); same && first == all.Registered[0] {
			return r.way(out, nextstep.Frostline("device", "background-task", first).Hint("runs it now"))
		}
	}
	return out
}

// taskSay sends the app's observer one command.
func taskSay(ctx context.Context, device ports.URLDevice, verb string, what map[string]any) (*taskAnswer, *service.Failure) {
	argument := ""
	if what != nil {
		argument = string(encode(what))
	}
	raw, err := device.Ask(ctx, verb, argument, taskAskWait, true)
	if err != nil {
		return nil, readFailure(err)
	}
	answer := &taskAnswer{}
	if json.Unmarshal(raw, answer) != nil {
		return nil, fail("device-failed", "The app's answer about its background tasks cannot be read.")
	}
	switch answer.Status {
	case "ok":
		return answer, nil
	case "not-linked":
		return nil, fail("not-found", "The app has no background tasks: it does not use BackgroundTasks (BGTaskScheduler).")
	case "not-registered":
		return nil, fail("not-found", "The app registered no such background task.").WithStep(nextstep.Frostline("device", "background-task"))
	case "running":
		return nil, fail("busy", "This task runs already: its handler has not said that it is done. A relaunch ends it.").WithStep(nextstep.Frostline("relaunch"))
	case "not-running":
		return nil, fail("not-found", "The task does not run any more.")
	case "no-expiration-handler":
		return nil, fail("no-expiration-handler", "The task runs on and has no expirationHandler: when its time is over iOS ends the app without a word to it.")
	}
	return nil, fail("unsupported", "The app's observer cannot run a background task.").WithStep(oldKitNext)
}

// taskHuman is the answer in words.
func taskHuman(reply *object) string {
	var said struct {
		Task, Kind string
		Tasks      []struct {
			Running, Success *bool
			Task             string
		}
		TookMS           int64 `json:"took_ms"`
		Success, Expired bool
	}
	if json.Unmarshal(encode(reply), &said) != nil {
		return ""
	}
	if said.Task == "" {
		if len(said.Tasks) == 0 {
			return "the app registered no background task"
		}
		out := "background tasks that the app registered:"
		for _, one := range said.Tasks {
			out += "\n  " + one.Task
			switch {
			case one.Running != nil && *one.Running:
				out += "   (runs)"
			case one.Success != nil && *one.Success:
				out += "   (ran, with success)"
			case one.Success != nil:
				out += "   (ran, without success)"
			}
		}
		return out
	}
	word, how := "✓ ", "with success"
	if !said.Success {
		word, how = "", "without success"
	}
	if said.Expired {
		how += ", after iOS said that its time is over"
	}
	return fmt.Sprintf("%s%s (%s) was done in %d ms, %s", word, said.Task, said.Kind, said.TookMS, how)
}
