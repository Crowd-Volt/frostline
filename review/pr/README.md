# pr: what did this pull request do to the app?

From an old and a new build of an app to one comment of at most ten lines and one page with the pictures of both sides. The preview
action uses it with `compare: changes` ([docs/previews.md](../../docs/previews.md#what-did-the-change-do)). Python 3 only.

```
play.py --before OLD.app --after NEW.app --out EVIDENCE --project OLD-CHECKOUT --pull PULL.json      # needs Frostline
say.py page    EVIDENCE --pull PULL.json --out OUT --number NUMBER                              # needs no device
say.py comment EVIDENCE --pull PULL.json --out OUT --page-url URL
moment.py      EVIDENCE --pull PULL.json [--marks MARKS.json] [--place PREFIX] [--memory DIR]   # needs no device
```

1. **`play.py` plays.** It finds the project's Maestro flows in the old checkout, puts those first that share words with the change
   (its title, its text, the files and lines it touches, and what a person reads on the pages that use those files), and has `frostline review` play each on both builds. A project without
   flows gets the pages that the [crawler](../map) finds in the old app. With `--new-project`, the flows that the pull request brings are played beside the old ones. The first ones are looked at with their movement; when time gets short
   the others go without it, and when it is up the flows that are left are named.
2. **`frostline review` sorts.** One folder per flow: every page on both sides, and every difference as a surprise, only moved, or
   something that comes and goes by itself. When something unexpected shows, or a side stops, it plays the old build twice more: what that does by itself is no surprise. `play.py --memory DIR` keeps
   such things for each flow, so that later runs know them.
3. **`asked.py` reads the pull request's title and text, as words.** A surprise that a sentence of them names becomes "asked for",
   and that sentence stands beside it. A crash, an error, a dead button, a slower page, a stop or text that can no longer be read is never asked for.
4. **`moment.py` gives one answer** for whoever shows the change to a person: was it reached, the one step where the two builds part, what else differs in order of harm, and what was
   set aside and why. Format `frostline.review-moment/1`, in [FORMAT.md](../FORMAT.md#the-one-answer-frostlinereview-moment1).
5. **`say.py` checks and tells.** It checks the sum of every file, then writes the page, `verdict.json` and `comment.md`.

## The verdict

| `verdict` | |
|---|---|
| `stopped` | the new app crashed, showed an error or did not get to the end, and the old one did |
| `surprises` | something changed that the pull request does not name |
| `slower` | a page comes clearly later than the old build's own spread |
| `asked` | what changed is what the pull request names |
| `same` | nothing changed on the pages that were looked at |
| `none` | no flow got to its end in the old build, so there is no answer |

What came in one play and not in another, or could not be measured, is no surprise. The comment, the page and `verdict.json` (`unsure`) say it as
"not certain", since a fault that comes now and then looks just so.

A flow that stops on the old build too says nothing about the change, and the page says that. When all of the project's flows do, the crawler looks for
the pages too.

## The evidence

```
from.json                     which commits, which builds, who built them, what was not looked at
flows/01-NAME/review.json     one answer, frostline.review-answer/1
flows/01-NAME/pictures/*.png
files.json                    the SHA-256 of each file above
```

**The evidence's number** is the SHA-256 of `files.json`. It stands under the page and in the comment. `say.py` refuses evidence with
another number, a file whose sum does not fit, a file that is not in the list, a link, an answer about other builds than `from.json`
names, and an answer that does not fit its format. The builds are named by what is in them, taken before they first ran.

The recordings themselves are not in the evidence, since they are large. Each answer holds their sums, and `play.py --recordings DIR`
keeps them. The preview action uploads them as an artifact of their own for seven days. With them anybody can make an answer again: put
`NN-NAME/takes` of the recordings into `flows/NN-NAME` of the evidence, and ask `frostline review --check flows/NN-NAME`. It needs no phone.

## What it proves, and what not

- The pictures come from one run, on the two builds whose sums stand on the page, and nobody changed them since: the number, and with
  `preview/say` GitHub's signature on it (`gh attestation verify`, the command stands on the page).
- That the new build is the pull request's commit is the word of the job that built it. The page says who that was.
- The new app runs on the machine that writes the evidence, inside the phone. The proof is as good as the phone's walls.
- It looks at what the flows pass, on one iPhone. The page lists what it did not look at. Read "nothing else changed" with that list.
