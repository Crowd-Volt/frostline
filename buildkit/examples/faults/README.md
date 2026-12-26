# Nineteen apps with one mistake each

Each of these apps does one thing and makes one mistake with it. In the configuration `Release` the mistake is there, in `Mended` it is not: the two differ in one
line of `Config/NAME.xcconfig`, or behind `#if MENDED`. The button "Try" does the thing, and the text above it says what came of it.

Which step on the way to an iPhone catches which mistake? We counted on one Linux server, on 2026-12-26 and 27. A *right* is
what Apple calls an entitlement.

| App | Its mistake | `flb ipa` warns | Simulated phone, iOS 26.5 | Real iPhone software, iOS 27.2.1 | What happens |
|---|---|---|---|---|---|
| BackgroundPlace | follows the place in the background without saying so | yes | yes | yes | CoreLocation ends the app itself, on both |
| Camera | asks for the camera without saying what for | yes | no | yes | iOS ends the app when it asks; the simulated phone neither asks nor ends it |
| FileName | a file name in another case | no | no | yes | the simulated phone finds a file whatever the case of its name, as a Mac does |
| Health | no right to Health | yes | no answer | yes | refused without the entitlement; the simulated phone has no Health, so it cannot tell |
| MakesCode | writes a program into memory and runs it | no | no | yes | iOS ends an app that runs code which was not signed with it; the simulated phone lets it run |
| MissingLibrary | a framework that is linked and not in the app | yes | yes | yes | the app ends before its first screen |
| PhoneOnly | a crash in the code that only the iPhone build has | no | no | yes | the build for the simulator does not have this code at all |
| Push | no right to push messages | yes | yes | yes | iOS says that there is no `aps-environment` |
| SameName | a library that has the identifier of the app | yes | no | no | the installer of an iPhone refuses it; neither phone here has that installer |
| SharedFolder | no right to the shared folder | yes | no | yes | the simulated phone gives every app the folder of every group |
| SharedKeychain | no right to the shared keychain group | no | yes | yes | refused with error -34018 on both |
| SharedTmp | writes to /tmp | no | no | yes | an app on an iPhone writes only into its own folders |
| SlowStart | needs 45 seconds before its first screen | no | no | yes | iOS ends an app that has shown nothing for about 20 seconds; a simulator waits |
| TooMuchMemory | takes 4 GB of memory | no | no | yes | iOS ends an app that takes more than its share, 3 GB on this iPhone; the simulated phone has no such limit |
| TooNew | made for a newer iOS than that of the phone | no | yes | yes | refused before it is installed, on both |
| UnknownRight | claims a right that nobody gave it | no | no | no | only Apple knows which entitlements it gave to whom; both phones believe all of them |
| WritesIntoApp | keeps a file in its own bundle | no | yes | yes | an app cannot change itself; the simulated phone has it on a read-only disk |
| WrongProcessor | a ready-made library for arm64e only | yes | no | no | an iPhone XS or newer loads such a library, and so does this one; an older iPhone does not |
| WrongSystem | a ready-made library for the simulator only | yes | no | yes | refused before it is installed, with the name of the file; the build for the simulator has the right one |

The build names 9 of the nineteen, the simulated phone catches 6, the real software 16, and 1 no step here shows.

- A mistake counts as **caught** when the mended app works in each of three runs and the app with the mistake in none. **No answer** means that the mended app does not
  work there either, so something else is missing. No two runs of one app differed. In one of the 114 runs on the real software the phone itself did not start;
  `table.py` starts it again then.
- The apps for the real software are the `.ipa` files that `flb ipa` made, the others come from `flb build`, both in the same configuration.
- **"No" in the last but one column does not mean that an iPhone takes the app.** Apple's own software answers there, but it runs on a server, over a kernel and an
  installer that are not Apple's. They believe any signature and any entitlement, and what they say about memory, unsigned code, files and a newer iOS comes from rules
  that were written after Apple's. Whether an iPhone and the App Store take an app, only Apple's own check says.

Count again:

```bash
python3 table.py build OUT                                   # both configurations of each app, for an iPhone and for the simulator
python3 table.py run OUT --phone simulated                   # three runs each; --app NAME for one app alone
python3 table.py run OUT --phone real --at-once 3            # where the real software is set up
python3 table.py show OUT
```

`table.py` starts an app, presses the button and reads the text. What the phone said in each run lies in `OUT/evidence`.
