# Pull request previews

For each pull request, run the app at the base commit and at the head, on GitHub's free arm64 Linux runner. Then see which
screens the pull request changed: one static page with before and after pictures, the accessibility tree's diff for each
changed screen, and the steps that broke.

- [What did the change do?](#what-did-the-change-do)
- [How it works](#how-it-works)
- [React Native and Expo: no Mac per pull request](#react-native-and-expo-no-mac-per-pull-request)
- [Native apps](#native-apps)
- [iPhone and iPad beside each other](#iphone-and-ipad-beside-each-other)
- [An app with a backend](#an-app-with-a-backend)
- [Keep the base's screens](#keep-the-bases-screens)
- [Inputs and outputs](#inputs-and-outputs)
- [What counts as a change](#what-counts-as-a-change)
- [Fork pull requests and the comment](#fork-pull-requests-and-the-comment)
- [How long it takes](#how-long-it-takes)
- [Limits](#limits)

## What did the change do?

With a Frostline that has `frostline review`, the preview answers that question (`compare: changes`, and `auto` takes it by itself). It
plays your flows on both builds and sorts what differs:

- **Surprises**: what changed though the pull request does not name it. Each has one picture of both sides and a link.
- **Slower**: a page that comes later than before, by more than the old build's own spread.
- **Asked for**: what the pull request's title or text names. The sentence that names it stands beside it.
- **Only moved**: the same thing at another place.

The comment has at most ten lines, stays one comment and is renewed on each push. The page shows both builds as one phone that splits only
where they differ, and lets you step through a movement picture by picture. It names both builds by what is in them, says who
built them, and lists what was not looked at.

```yaml
      - uses: crowd-volt/frostline/preview@SHA
        with:
          base-app: apps/base/MyApp.app
          head-app: apps/head/MyApp.app
          base-project: base                   # the old checkout, where your Maestro flows are
          head-project: head                   # only to say which flows the pull request changes
```

- **Your flows, or a crawler.** It takes the Maestro files in `.maestro`, `e2e` or `flows` of the **old** commit, or those you name in
  `flows`. A pull request cannot choose how it is looked at. Flows that share words with the change come first. A
  project without flows gets the pages that a crawler finds; it types nothing, so it stops at a sign-in page. When
  none of your flows gets to its end in the old app, the crawler looks too, and if nothing gets through, the comment says that there is no answer.
- **Time.** `minutes` (10) is for all flows together. The flows nearest to the change are looked at with their movement, frame by frame. When time gets
  short, the others go without it: once on each side when nothing differs, and once more to see a difference again. A flow that would not
  end in time is not begun. The comment says how many of your flows were played, and the page names the rest. `minutes: 20` plays more of them.
- **More looks.** When the change touches colours, the nearest flow is played in dark mode too, and with large text when it touches the size of things.
  `rounds: dark, large-text` does both for each flow.
- **What it cannot do yet:** `device-types`, `forward`, `before-flow` and `keep-base` belong to the comparison by tree, below. `auto` takes
  that one when you set any of them.
- **An app that shows other data each time** shows differences that no pull request made. A difference has to show twice, which sets
  aside what comes and goes; a live server's news needs a fixed backend.

### Strangers' pull requests

A fork's pull request runs a stranger's code. To comment on those too, use two workflows, both ready to copy:

| | [`app-review-build.yml`](../canon/ci/examples/app-review-build.yml) | [`app-review.yml`](../canon/ci/examples/app-review.yml) |
|---|---|---|
| Starts | on the pull request | when the first is done, always from your main branch |
| Runs | the pull request's build | your main branch's steps and flows, and the pull request's app inside a phone |
| Has | no secret, a token that can only read | a token that can comment and sign, in a job that runs nothing of the pull request |

`preview/find` asks GitHub which pull request the build belongs to. `preview/say` checks every sum, signs the evidence's number with GitHub's
[attestations](https://docs.github.com/en/actions/concepts/security/artifact-attestations), and renews the comment. When the pull request has a newer commit by then,
it says nothing. When there is no answer, the comment says that. Each new commit first takes the answer of the one before down, since a pull request can
stop its own build: that job runs on `pull_request_target`, checks out nothing and runs nothing of the pull request.

- **The title and the text are words.** They are compared with what changed and shown as text. They are never a command and never an
  instruction, and they cannot hide a crash, an error, a dead button or a slower page. In the comment the app's own words stand in “ ”.
- **Pictures in the comment** are off: it has links. They need an address, so `pictures-branch: frostline-review` with `contents: write` puts
  them on a branch of their own in your repository, where everybody who can read the repository can see them.
- **What you still trust:** the job that built the app, for the claim that it is that commit, and the walls of the phone it ran in.
  [review/pr/README.md](../review/pr/README.md) has the evidence's format and says what it proves.

## How it works

This is the comparison by tree (`compare: states`).


`crowd-volt/frostline/preview` installs Frostline, then for the base and then the head:

1. It gets the app. A React Native project's JavaScript is put into one prebuilt release build (`frostline rn push`). A native
   app uses the build your own CI made.
2. It starts the app on a device and runs your Maestro flow. Each `takeScreenshot` step names a state.
3. It packs the run as a [review bundle](review.md): each state's picture and accessibility tree, and the steps between states.

Then [`review/preview/diff.py`](../review/preview/README.md) compares the two bundles state by state. A state's key is a hash
of its normalised accessibility tree. The job uploads the page as an artifact and posts one comment on the pull request,
which it updates on each push.

## React Native and Expo: no Mac per pull request

A Linux runner cannot run Xcode. A release build carries its JavaScript, though, and `frostline rn push` replaces that
JavaScript on Linux ([React Native](react-native.md#release-builds-without-a-mac)). So a Mac builds the app **once**: a
Release build for the arm64 simulator, the **shell**. Every pull request that changes only JavaScript then runs without a Mac.

1. **Build the shell on macOS** whenever native code changes: a native package, its version, `app.json`, a config plugin or
   `ios/`. Keep it where the preview job can download it, such as a release asset:

   ```sh
   npx expo prebuild -p ios --no-install && (cd ios && pod install)
   xcodebuild build -workspace ios/MyApp.xcworkspace -scheme MyApp -configuration Release -sdk iphonesimulator \
     -destination 'generic/platform=iOS Simulator' ARCHS=arm64 ONLY_ACTIVE_ARCH=NO CODE_SIGNING_ALLOWED=NO -derivedDataPath build
   tar -C build/Build/Products/Release-iphonesimulator -czf shell.tgz MyApp.app
   gh release upload frostline-shell shell.tgz --clobber
   ```

2. **Run the preview on every pull request:**

   ```yaml
   # .github/workflows/preview.yml
   name: preview
   on: pull_request
   permissions:
     contents: read
     pull-requests: write          # the comment; a fork's pull request gets a read-only token and no comment
   jobs:
     preview:
       runs-on: ubuntu-24.04-arm
       timeout-minutes: 45
       steps:
         - uses: actions/checkout@v5
           with: { path: head, persist-credentials: false }
         - uses: actions/checkout@v5
           with: { path: base, ref: "${{ github.event.pull_request.base.sha }}", persist-credentials: false }
         - uses: actions/setup-node@v5
           with: { node-version: 22 }
         - run: (cd base && npm ci) && (cd head && npm ci)
         - run: gh release download frostline-shell -p shell.tgz -D "$RUNNER_TEMP" && tar -xzf "$RUNNER_TEMP/shell.tgz" -C "$RUNNER_TEMP"
           env: { GH_TOKEN: "${{ github.token }}" }
         - uses: crowd-volt/frostline/preview@v0.4.0      # pin the commit SHA of the release you reviewed
           with:
             rn-shell: ${{ runner.temp }}/MyApp.app
             base-project: base
             head-project: head
             base-flow: base/.maestro/preview.yaml
             head-flow: head/.maestro/preview.yaml
   ```

The base's push records the native code it fits. The head is pushed into the base's app, so a pull request that changes
native code stops with `rn push: the project's native code changed since this shell was built (...)`. That pull request
needs a new shell from a Mac.

## Native apps

The pull request's own CI builds the base and the head on macOS (`xcodebuild ... -sdk iphonesimulator ARCHS=arm64`) and
uploads both `.app` folders as artifacts. The preview job downloads them (`actions/download-artifact` with `run-id`) and
passes them as `base-app` and `head-app`:

```yaml
      - uses: crowd-volt/frostline/preview@v0.4.0
        with:
          base-app: apps/base/MyApp.app
          head-app: apps/head/MyApp.app
          base-flow: base/flows/preview.yaml
          head-flow: head/flows/preview.yaml
```

## iPhone and iPad beside each other

A change that is right on an iPhone can break the iPad's layout. Name the devices, and each commit's app runs your flow on all
of them:

```yaml
      - uses: crowd-volt/frostline/preview@v0.4.0
        with:
          device-types: iphone-17, ipad-a16
          # ... the app and the flows, as above
```

The page then shows each state once, with every device beside the others and before and after for each. All pictures of a row
have one scale. What does not fit in a row at a readable size, such as an iPad after two iPhones, goes on in the next. A state
that changed on one device only shows one picture of the others. The comment has a column for each device, and the result says
each by its name: "iPhone 17: No change in 3 states. iPad (A16): Changes 1 screen."

- `frostline device types` lists the names. A name this release does not have stops the job before it starts anything.
- The flow is the same on every device. It must work on all of them: a tab bar at the bottom of an iPhone is at the top of an
  iPad, so tap labels, not points. A step that finds nothing breaks the run on that device, and with it the preview.
- An app made for iPhone only does not start on an iPad, and the job says so.
- Each device is one more start and one more run of the flow for each commit, one after the other.

## An app with a backend

Live data makes every screen look changed. Run the backend, or a mock of it, on the runner, and give both commits the same data:

```yaml
      - run: (cd head/mock-server && npm start > "$RUNNER_TEMP/mock.log" 2>&1 &)      # listens on 127.0.0.1:3000
      - uses: crowd-volt/frostline/preview@v0.4.0
        with:
          forward: 3000                        # the app's own http://localhost:3000 reaches the runner's port 3000
          before-flow: node head/seed.mjs      # the same data before each run of a flow
          # ... the app and the flows, as above
```

- **`forward`** sends the app's requests to `localhost:PORT` to `127.0.0.1:PORT` on the runner, for each port you name. An app that has a
  `localhost` of its own ([below](#fork-pull-requests-and-the-comment)) reaches only these. The job starts the servers before the action. **Release 0.2.0 cannot map the
  app's `localhost`** (0.3.0 can). With it the app reaches the ports at the device's own address, which the action prints (`127.150.2.3:3000`), and
  the app must be built to ask there.
- **`before-flow`** runs before each run of a flow: the base's, the head's, a second try of either, and each device's. Without it, what the base's
  run did (a notification it read, a post it sent) is still there when the head runs, and shows as a change.

## Keep the base's screens

Each push to a pull request records the same base again. When the app shows the same data every time, that is not needed:

```yaml
      - uses: crowd-volt/frostline/preview@v0.4.0
        with:
          keep-base: true
          # ... the app and the flows, as above
```

The first run records the base and keeps it in the actions cache. The pull request's next runs take it, start the base's app no
more, and the page says so, with a link to the run: "The base did not run in this job. Run 51390532670 of this pull request recorded its
screens on 2026-12-23 at 17:17 UTC, at commit d586adcb0695, ..."

**A kept base is as trustworthy as every earlier push of that pull request:** the code of each ran in the job that kept it and could have
changed it, so that a later page says "No change" where there is one. Without `keep-base` each page stands on its own run.

- **Only for data that stays the same.** A live server's answers change, a kept base does not: the page would show changes your pull
  request did not make. A screen that shows today's date in a picture or a calendar ages too.
- **With `forward` or `before-flow`, give the data a name** instead of `true`. The action cannot see what your server answers, and
  the server is often the pull request's own. A hash of its files does it: `keep-base: ${{ hashFiles('head/mock-server/**') }}`.
  With only `true` the base is recorded each time.
- **What must be the same:** the base's commit, every file of the app, the flow and the flows it can run, the device and the other words
  `frostline up` gets, Frostline's switches in the job's environment (`FROSTLINE_...`, `DARLING...`), the kit with its iOS, `forward`,
  `before-flow`, the time zone and the preview's own scripts. Otherwise the base is recorded anew. A native app built again from the same
  commit is seldom the same to the byte: keep its build by commit too.
- **What is kept:** for each device, the pictures of the states, their accessibility trees and a record of the flow: the same files as
  in the bundles' artifact. No variable of the runner is in it, and a flow that reads one is not kept. Anyone who can read the
  repository can open a pull request and read a cache, so show no private data in a preview.
- **Who can write one:** only the run of an open pull request from the repository's own branches. For a fork's the base is recorded each
  time, as it is for a run after the merge and for every other event. GitHub keeps what such a job saves to that one pull request:
  ["It cannot be restored by the base branch or other pull requests targeting that base branch"](https://docs.github.com/en/actions/reference/workflows-and-actions/dependency-caching#restrictions-for-accessing-a-cache).
- A kept base that is missing, damaged or of a broken run is never used, and the job goes on as without it. GitHub removes a cache that nobody
  used for 7 days.

## Inputs and outputs

| Input | Default | What it does |
| --- | --- | --- |
| `rn-shell`, `base-project`, `head-project` | | React Native: the release build, and the two checkouts with their dependencies installed |
| `rn-entry-file`, `rn-hermesc` | | as in the [CI action](ci.md#inputs-and-outputs) |
| `base-app`, `head-app` | | instead of `rn-shell`: a native app's two simulator builds |
| `base-flow`, `head-flow` | a smoke flow | the Maestro flow each commit runs. The smoke flow launches the app, waits for it to settle and names one state, `launch` |
| `device-types` | iPhone 17 | the devices to run on, by comma or line: `iphone-17, ipad-a16`. [More](#iphone-and-ipad-beside-each-other) |
| `forward` | | ports of servers on this runner that the app reaches at its own `localhost`: `3000`, or `3000,4000` |
| `before-flow` | | a bash command run before each run of a flow, to put the backend back to one known state |
| `keep-base` | `false` | `true`, or a name for the data: keep the base's screens for the pull request's next runs. [More](#keep-the-bases-screens) |
| `compare` | `auto` | `changes`, `states` (by tree) or `auto`. [More](#what-did-the-change-do) |
| `flows`, `minutes`, `rounds`, `built-by` | | with `changes`: the flow files of the old checkout, the time for all of them (10), further looks (`auto`), and what the page says of who built the new app |
| `ignore` | | regular expressions, one per line, for more text the app changes by itself |
| `comment` | `true` | post and update one summary comment (only on a pull request from this repository's own branch) |
| `fail-on-broken` | `true` | fail the job when the head's flow breaks |
| `artifact` | `frostline-preview` | the page artifact's name, before `-JOB-ATTEMPT`; the bundles go in `NAME-bundles-JOB-ATTEMPT` |
| `install`, `cache`, `make-room`, `version` | | as in the [CI action](ci.md#inputs-and-outputs) |

Outputs: `verdict`, `sentence`, `page-url` and `bundles-url`, and with `changes` also `evidence-artifact` and `evidence-number`. The verdict is `clean`, `changed`
or `broken`, and with `changes` it is `same`, `asked`, `slower`, `surprises`, `stopped`, or `none` when there is no answer.

The page artifact holds `index.html`, `assets/`, `diff.json` and `summary.md`. Download it, unzip it and open `index.html`.
The page loads nothing from the network.

The head of the page says what changed in words, a line for each screen: "**Settings**: “58.0.9” is now “59.0.2”". The comment's
table says the same. A text counts as the successor of another one when both stand at the same height in rows of the same role.

## What counts as a change

Every phone starts with a fixed status bar: 9:41, full signal, Wi-Fi and battery. The clock is then the same in both pictures of
a pair. An iPad's status bar also shows the date, and that stays the real one. The app itself still sees the real time.

Two states are the same when their normalised accessibility trees hash the same. The diff drops the status bar. It replaces
clock times, dates, weekdays, timestamps, relative times ("5 min ago", a feed's "· 22s"), UUIDs and long hex ids with tokens, plus whatever your
`ignore` patterns match. It rounds every position to 4 points. A changed label, a new or missing element, and an element
that moved by more than about 2 points all count. A screen that an open sheet fully covers does not count a second time under
the sheet: the run's pictures must show that nothing of it is left in sight. A sheet that turned see-through or no longer covers
is a change. A colour, a font or an image's pixels do not count: the tree does not
carry them. [review/preview/README.md](../review/preview/README.md) has the full rules and the `diff.json` format.

A text that a token stands for is not a change, but the page names it: one quiet line per screen lists the rows that differ only
in an age, a time, a date, an id or an ignored text ("30s" → "60s"). Look there when your change is to such a text.

States pair by their flow name first, then by an equal tree, then by the most elements in common. A state the head flow
still declares but never reached, because the run broke first, is **not reached**, never **removed**.

## Fork pull requests and the comment

The workflow runs on `pull_request`, never `pull_request_target`, and uses no secrets. For a fork's pull request, GitHub
makes the token read-only. The fork's code (its `npm ci`, its JavaScript and its flows) runs only on the runner, with
nothing to steal.

On a runner of your own, other programs may listen on `localhost`, and an app reaches them as it does in Apple's Simulator. Give
the fork's app a `localhost` of its own, in a step before the action. Then it reaches only the ports in `forward`:

```yaml
      - run: mkdir -p ~/.config/frostline && touch ~/.config/frostline/own-localhost
```

It needs nftables on the runner (`frostline doctor` says so when it is missing) and a kit whose `frostline up --help` names
`--own-localhost`. An older kit ignores the file and says nothing.

The action comments only when the pull request comes from a branch of the same repository. For a fork's pull request the
result is the job summary, plus the page artifact on the run.

To comment on fork pull requests too, use the two workflows [above](#strangers-pull-requests).

## How long it takes

MEASURED 2026-12-21 on GitHub's free `ubuntu-24.04-arm` runner (public repository: 4 vCPU, 16 GiB), Frostline 0.2.0, the
Ignite Expo boilerplate (Expo 55, React Native 0.83) and a 3-state flow:

| | Run 1 | Run 2 | Run 3 (this release's code) |
| --- | --- | --- | --- |
| Checkout, `npm ci` of both commits, the shell's download | 39 s | 22 s | 22 s |
| Install Frostline (make room, kit, Apple's runtime) | 231 s | 186 s | 166 s |
| Base: `rn push`, first `up`, flow | 175 s (39 + 100 + 32) | 203 s (28 + 62 + 111, broke) | 118 s (29 + 63 + 24) |
| Head: `rn push`, `up`, flow | 73 s (20 + 21 + 29) | 55 s (25 + 9 + 19) | 63 s (25 + 13 + 23) |
| Diff and page | 0.1 s | 0.0 s | 0.0 s |
| **Whole job** | **8 min 48 s** | **7 min 55 s** | **6 min 19 s** |

The base's first `up` and flow carry the runner's one-time work on its first launch, 60 to 100 s. In run 2 that work fell
inside the flow, and its 60 s wait for the first screen ran out. The action now runs a broken side once more, and the page
says so. Runs 1 and 3 found the same result: the welcome screen changed and the other 2 states kept their keys.

## Limits

- **JavaScript only for React Native without a Mac.** A native change needs a new shell. The job stops and says so.
- **Flows name the states.** Without a flow, the preview compares only the first screen. A screen your flow does not
  visit is not compared.
- **The tree, not the pixels.** A colour, an image or a font change that leaves the accessibility tree alone is not
  reported. An app that varies its own labels (random content, live data) needs `ignore` patterns or
  [a fixed backend](#an-app-with-a-backend).
- **Flake.** A flow step that times out on a slow runner breaks that side's run. The page then shows the broken step, and
  the states after it are *not reached*. Re-run the job.
- **Fork pull requests get no comment** from this one workflow ([two do](#strangers-pull-requests)).
- **The state map seam.** A crawler (`frostline map crawl`) can stand in for the flow on either side once it exists
  ([review/preview/README.md](../review/preview/README.md#the-state-map-seam)). It is not built yet.
