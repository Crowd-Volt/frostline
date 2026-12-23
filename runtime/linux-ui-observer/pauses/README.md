# How long does a pause take?

`App.swift` waits in every way an app can (Swift's `Task.sleep` and both clocks, `asyncAfter`, a dispatch timer, `Timer`, a semaphore's timeout, `Thread.sleep`, and a timeout racing against work), for 1 s and for 10 ms, and writes one row for each. `run.py` starts it on a phone, prints the rows and fails when one is wrong.

```
python3 run.py Pauses.app pauses
```

Build `App.swift` as an app of its own: it is one file and needs no project.

Run it when `../swift_deadline.m`, a timer of the workqueue (`../../arm-workqueue`) or the version of the runtime changes. GitHub's check has no phone, so nothing runs it by itself.

Why it exists: Swift's runtime turns a deadline into ticks of Apple's clock, ours counts nanoseconds, and `swift_deadline.m` puts that right. When it finds nothing to put right, every Swift pause ends at once, and an app that pauses in a loop keeps a core busy. No picture shows that.
