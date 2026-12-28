# An edit on the phone, by itself

`flb dev PATH` builds the app, shows it and stays in the terminal until Ctrl-C. Then save a Swift file:

```
flb: watching /projects/Hello (6 files); Ctrl-C ends this
flb: on the phone after 0.6 s: ContentView.body. What you see is right
flb: the finished app has taken the place of the live one, and shows the same
```

The first line after a save is a **live edit**: `flb` compiles only what changed and puts it into the app that runs, on the page where it is and with
its state. The real build follows beside it. When it has ended, the finished app takes the place of the live one, and `flb` compares both pictures; if
they ever differ it says so in capital letters. If you used the app since the edit, the finished one waits until you press Enter, so that no page is
taken away under your hands.

- **What goes live**: the body of a function, a property or a view, new functions, types and files, new `@State`, a default value, several files in
  one save.
- **What does not** is built, and `flb` says why: the body of an `init`, another return type, a picture, a table of words, the project itself, and
  every save while there is no SwiftUI on the page. Then the edit is on the phone when the build has ended, as with `flb run`.
- **What is not in the picture yet is named.** Code can be in the app and not on the page: what stands in `onAppear` runs when the page appears again,
  and a button's action when somebody presses it. `flb` knows for each changed block whether it has run since, and lists those that have not.
- **A mistake** is told with its file and line, and the app stays as it was before it. The next good save brings everything that was saved since. A
  warning of the build is said once, not after every save.
- A view that gets a new `@State` or another first value begins again with it; the rest of the app keeps its state.
- Live edits are for a Debug build of a project, a workspace, a Podfile or a folder of Swift files. `--no-live` builds each save, and so does
  `flb dev` for a Swift package that makes one program.
- `--json` writes all of it as one line of JSON each, for an agent or an editor.

**How fast:** twenty edits one after the other in each of two open-source apps, on a machine with 8 processors. 39 of the 40 went live, and the
finished app showed the same each time. In an app of 18 modules they were on the phone 1.2 s after the save in the middle (0.9 to 3.2 s), in a smaller
one 0.7 s (0.6 to 1.8 s). The one that could not go live was there with the build, after 19 s. The very first edit after an installation takes about
ten seconds more, once for each SDK. `flb dev` builds in a folder of its own, so the first one compiles everything once more, also after `flb run`.

## JavaScript, Flutter and Kotlin

An edit of **JavaScript** in a React Native or Expo app goes through Metro, which `flb dev` starts if none runs for this project, and ends with it. It
says when React has drawn the edit, or that no page uses it, or which component lost its state. What the native build reads (Swift, a pod, `app.json`)
is built.

For a **Flutter** app `flb dev` is `flb run --hot`: there you press `r` after a save.

An edit of **Kotlin** is built, and the app starts again with it.

## What is in the app meanwhile

The live app carries a small library of ours, in a copy that `flb` makes; the app that the build made never has it. The two talk over the own machine
only, and each proves to the other with a key of this one start that it is the right one.
