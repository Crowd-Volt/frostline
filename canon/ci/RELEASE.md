# Cutting a release from public main

> **Agents, read this before any command on this page.** The GitHub login on the build machine is the maintainer's own.
> An approval given with it from there proves nothing about a person. No agent ever approves a release run, starts one
> without the word of the person who owns the release, or changes the rules of the `release` environment.

A release of this repository is built from a commit of its `main` on the box. The box checks it and uploads it as an
unsigned draft. A GitHub Actions workflow then checks the draft again, signs it and publishes it. No other repository is
involved, and the box holds no right to sign.

| Tool | Where it runs | What it does |
| --- | --- | --- |
| `canon/ci/release_cut.py` | the box, as the release user | runs every check; with `--go`, uploads an **unsigned draft** |
| `canon/darling/core_check.py` | the box | compares the core with a second build of it, and with the last release's |
| `canon/darling/pack_source.py` | the box | packs the source of the Darling core and names it in the kit |
| `canon/ci/release_proof.py` | the box | puts the results of the checks into one receipt; it runs no check |
| `.github/workflows/release-sign.yml` → `canon/ci/release_publish.py` | GitHub Actions, `release` environment | checks the draft again from scratch, logs in to Azure only then, signs `SHA256SUMS` last, publishes, reads back, and says what state the release is in |
| `canon/ci/release_checks.py` | both | the shared checks |
| `canon/ci/release_sign.py` | the workflow | asks Azure Key Vault for the signature; `check` compares the vault key with `release-key.pub` |

The signature is ES256 over the SHA-256 of `SHA256SUMS`, written in DER. Users check it with
`openssl dgst -sha256 -verify release-key.pub -signature SHA256SUMS.sig SHA256SUMS`.

## Two numbers

A release has two numbers, and they are not the same:

- **The tag**, `vX.Y.Z`, is the version people read: v0.2.0, then v0.3.0.
- **The kit's number** is in the names of the files: `frostline-kit-canon4.38.48.tar`, `install-canon4.38.48.sh`,
  `frostline-sample-paritylab-canon4.38.48.tar.gz`. The next kit is 4.38.49, whatever the tag says.

The installer reads its number out of its own file name. An installed Frostline compares it with its own number, and
refuses a lower one as an older release. The kits before v0.1.0 already had numbers from 4 on. So a kit named after the
tag, `canon0.3.0`, would be older than the 4.38.48 that everybody has: no one could update to it, and the release could
not be repaired afterwards.

That is why the kit's number only ever goes up, and only by one step: after 4.38.48 comes 4.38.49, 4.39.0 or 5.0.0, and
nothing else. A slip such as 45.38.49 could never be taken back, because everybody who installs it is ahead of every later
release. The number is the `release` in `canon/darling/series-at.json` (step 1). Both tools read it from the commit, demand
it in every file name and every identity file of the kit, and refuse a number that is not the next one after the highest
published so far.

## What is trusted, and what is shown

The signature says: these files passed the checks of `release_checks.py`, and a person approved it. The workflow repeats every
check, but it does not build the kit again. So the release rests on **the build machine**: whoever controls it while the kit
is built can put anything into a compiled file or into the build's own records, and no check here would see it. A compiled
file is looked at by its first four bytes only, so it may hold anything, a script too; and `install.sh` starts one of them,
`stack/tools/frostline-goru`, as root. What they cannot do is change one of the commit's scripts, or have the kit start
another one (`release_kit_files.py`).

What the workflow shows by itself, from the files and the commit:

- the installer is the commit's `install.sh` with the kit's name and sha256 filled in, byte for byte;
- CanvasKit's two files have the sha256 values the commit pins, and so have the files of the sample app;
- the source archive holds every patch of the core as the commit has it, and the source beside them;
- the kit is the one its own records describe: every file has the digest they list;
- every script, unit, page and source file in the kit is the commit's, byte for byte and in its place. That holds for the
  `install/install.sh` in it too, which `frostline update` runs with sudo. Other people's files (TypeScript, the Skia headers,
  CanvasKit) have the digests the commit pins. Eight texts are the builder's own, and the check makes each of them again from
  the commit and compares it:

  | In the kit | Why it is no file of the commit |
  | --- | --- |
  | `bin/frostline` | the command of an installed kit; a checkout has none |
  | `install/systemd/frostline-gc.service`, `.timer` | the daily cleanup |
  | `infra/runtime-verdict10/arm-cpu-query/workspace.py` | the commit's script, writing into the state folder of an installed kit |
  | `infra/runtime-verdict10/ui-frame-probe/run.py` | the commit's script, reading its harness from the kit and asking no git |
  | `infra/runtime-verdict10/ui-runtime-inputs/inputs.py` | the commit's script, asking no git and naming no file the kit lacks |
  | `infra/runtime-verdict10/app-runner/README` | one line that says why its folder is empty |
  | `frostline/PROVIDER-HEAD` | the commit's id |

- the lists by which `frostline setup` lays iOS out (`derive/`, `infra/runtime-transfer/`) are the commit's, with a sha256 in
  each of their holes and nothing else, so no path and no link in them is new. Our own libraries under `derive/` have the
  sha256 values that the commit's lists hold;
- the kit's recipe, `stack/core.json`, names the kit's own three scripts to start, with their digests, and no other file. The
  one download it names is the commit's.

What it takes from the kit's own records, written on the build machine:

- the kit was built from this commit, from a checkout with nothing changed;
- the core was built from these patches and pinned inputs;
- the core was built twice with the same exported and imported symbols, and compared with the core of the last release.

`PROOF-RECEIPT.json` is weaker still. It is the word of the people who ran the checks of the table below. No tool runs them
again, and the signature does not cover the file, which says both itself.

## Who runs what

**On the box: the release user.** This is an ordinary account (uid is not 0) that owns its own fresh clone of the
repository. It is not a root-owned checkout: run as the user, git refuses a root-owned checkout ("dubious ownership").
`release_cut.py` refuses to run as root, and root's `gh` is not signed in anyway. The user's `gh` is signed in as a
maintainer with write access to the repository, either through `gh auth login` (credentials in `~/.config/gh`) or
through `GH_TOKEN` exported in the release shell.

```sh
git clone https://github.com/<owner>/<repo>.git ~/release-<X.Y.Z> && cd ~/release-<X.Y.Z> && git checkout <commit>
python3 canon/ci/release_cut.py ...          # re-executes itself as /usr/bin/python3 -I -B
```

The tool refuses to start if any of these are set: `LD_*`, `PYTHON*`, `SSL_*`, `OPENSSL_*`, `GH_CONFIG_DIR`,
`GH_ENTERPRISE_TOKEN`, `GH_HOST`, `GH_REPO`, `REQUESTS_CA_BUNDLE`, `CURL_CA_BUNDLE` and `XDG_CONFIG_HOME`. Each one changes
which code, trust anchors or account a tool would use. The tool runs `/usr/bin/git`, `/usr/bin/gh`,
`/usr/bin/openssl` and `/usr/bin/python3` with an environment built from an allowlist: `PATH=/usr/bin:/bin`, `HOME`,
`LANG`, and `GH_TOKEN` when it is set. git runs without system or user config, without fsmonitor and without hooks.

**In GitHub: the release environment.** Somebody starts the `release-sign` workflow from `main`. Before the job runs, the
`release` environment's required reviewer approves it. The run's name shows the reviewer the tag and the sha256 of
`SHA256SUMS`: they approve only when both are the ones they were told. Only this workflow, from `main`, in that environment
can act as the Azure identity that may sign. No tool here asks who started the run or who approved it. Two forms work, and
the environment's rule `prevent_self_review` must fit the one in use:

- **One person does both**, in the browser: starts the run and approves it. `prevent_self_review` is `false`.
- **Another account starts it**, and the reviewer approves it in the browser. `prevent_self_review` can be `true`.

A run started with the login of the build machine counts as started by the owner of that login. With
`prevent_self_review` set, that person cannot approve it. In either form the approval is the one step that a person has to
do themselves, in the browser. An approval sent with a login that agents can use is not one.

## Signing: GitHub OIDC to Azure Key Vault

The release key is an ECDSA P-256 key in a Premium vault's HSM. It cannot be exported, and every signature is in the
vault's audit log. One Azure identity may sign, a user-assigned managed identity with these properties:

- it holds **Key Vault Crypto User** on the release key alone, and no other role on the vault or above it;
- its only credential is a federated credential whose subject names this repository, the `release` environment and the
  workflow file `release-sign.yml` on `main`. No client secret exists.

So a signature needs a run of this repository's `release-sign` workflow that the `release` environment admitted. The build
machine's own identity has no role on the key.

### Setting it up

An owner runs this once, after the review, **in this order**. A workflow that names an environment which does not exist
makes GitHub create it without any rule. If the Azure side came first, anybody with write access could sign from any branch
in the time between. Every `<...>` is a placeholder.

**1. The environment, with its rules.** It admits `main` only, needs the reviewer, and lets no admin past the rules. Fill in
`prevent_self_review` for the form in use ("Who runs what"). GitHub's page does not document `can_admins_bypass`, and a
change of the rules that leaves it out sets it back to `true`: send the whole object every time, and read it back.

```sh
repo=<owner>/<repo>
gh api -X PUT "repos/$repo/environments/release" --input - <<'JSON'
{"wait_timer": 0, "prevent_self_review": <true or false>, "can_admins_bypass": false,
 "reviewers": [{"type": "User", "id": <reviewer-user-id>}],
 "deployment_branch_policy": {"protected_branches": false, "custom_branch_policies": true}}
JSON
gh api -X POST "repos/$repo/environments/release/deployment-branch-policies" -f name=main -f type=branch

# check: false, the reviewer, and main alone. Still true: untick "Allow administrators to bypass configured protection rules"
# in the browser (Settings, Environments, release), and read it again
gh api "repos/$repo/environments/release" --jq '.can_admins_bypass, (.protection_rules[] | {type, prevent_self_review, reviewers: [.reviewers[]?.reviewer.login]})'
gh api "repos/$repo/environments/release/deployment-branch-policies" --jq '.branch_policies[] | {name, type}'
```

**2. The login names the workflow file too.** By default the subject of a run's login names the repository and the
environment, and any workflow on `main` could use the environment. With `job_workflow_ref` in it, it names the file as well.
This setting is for the whole repository. No other workflow here logs in anywhere (`export.py` check 6).

```sh
gh api -X PUT "repos/$repo/actions/oidc/customization/sub" --input - <<'JSON'
{"use_default": false, "use_immutable_subject": true, "include_claim_keys": ["repo", "context", "job_workflow_ref"]}
JSON
gh api "repos/$repo/actions/oidc/customization/sub"     # check: the three keys, use_immutable_subject true
# repo:<owner>@<owner-id>/<repo>@<repo-id>, so that a repository of the same name made later is another one
prefix=$(gh api "repos/$repo/actions/oidc/customization/sub" --jq .sub_claim_prefix)
name=$(gh api "repos/$repo" --jq .full_name)            # as GitHub spells it: capitals count
subject="$prefix:environment:release:job_workflow_ref:$name/.github/workflows/release-sign.yml@refs/heads/main"
echo "$subject"
```

**3. The Azure identity, its credential, its one role.**

```sh
sub=<subscription-id>; rg=<resource-group>; id=<identity-name>
az identity create --subscription "$sub" -g "$rg" -n "$id" -l <location>
az identity federated-credential create --subscription "$sub" -g "$rg" --identity-name "$id" -n github-release-sign \
  --issuer https://token.actions.githubusercontent.com --subject "$subject" --audiences api://AzureADTokenExchange
principal=$(az identity show --subscription "$sub" -g "$rg" -n "$id" --query principalId -o tsv)
key_scope="$(az keyvault show --subscription "$sub" -n <vault-name> --query id -o tsv)/keys/<key-name>"
az role assignment create --assignee-object-id "$principal" --assignee-principal-type ServicePrincipal \
  --role "Key Vault Crypto User" --scope "$key_scope"

# check: the key's crypto roles, inherited ones included, are this identity's alone
az role assignment list --scope "$key_scope" --include-inherited --query "[].{who:principalId, role:roleDefinitionName, at:scope}" -o table
# check: the build machine's identity holds nothing on the vault
az role assignment list --assignee <vm-identity-object-id> --all --query "[?contains(scope, '<vault-name>')]" -o table   # empty
```

**4. The environment's secrets.** The vault's name is one of them, because the value of a variable is shown in the log of
every run, and the log is public.

```sh
gh secret set AZURE_CLIENT_ID --env release -R "$repo"        # az identity show ... --query clientId -o tsv
gh secret set AZURE_TENANT_ID --env release -R "$repo"
gh secret set AZURE_SUBSCRIPTION_ID --env release -R "$repo"
gh secret set FROSTLINE_RELEASE_VAULT --env release -R "$repo"
gh secret set RELEASE_SCRUB_WORDS --env release -R "$repo" < <private word list file>
```

**GitHub's "immutable releases" stays off** for now. With it on, nobody can change a release once it is public, and that is
good for whoever downloads it. But then the workflow could not withdraw one either: it deletes the signature and moves the
release back to draft when what GitHub shows is not what it checked. Turn it on when a few releases have gone through and
the withdrawal is no longer needed, and take the withdrawal out of `release_publish.py` in the same change.

### When the login refuses

The subject of the credential must equal the name the run comes with, byte for byte. If it does not, the step `azure/login`
fails with a number such as `AADSTS700213`. That is the right way to fail: nothing was signed or uploaded, and the draft is as
it was. Whoever holds the Azure side mends it. An agent may read the two lines and say what differs; it changes nothing.

1. In the log of that step, under `Federated token details`, take the line `subject claim - ...`: the name the run came with.
2. Read what Azure expects:

   ```sh
   az identity federated-credential show --subscription "$sub" -g "$rg" --identity-name "$id" -n github-release-sign --query subject -o tsv
   ```

3. Compare them.
   - **Only the spelling differs** (a capital letter), and the run's name holds this repository, `environment:release` and
     `release-sign.yml@refs/heads/main`: give Azure the run's name. The two numbers behind `@` are GitHub's ids of the owner
     and of the repository, and are no spelling: another number is another repository. Ours is 1501292216, as in
     `release_checks.py` (`REPO_ID`).

     ```sh
     az identity federated-credential update --subscription "$sub" -g "$rg" --identity-name "$id" -n github-release-sign \
       --issuer https://token.actions.githubusercontent.com --audiences api://AzureADTokenExchange --subject '<the name from the log>'
     ```

   - **The workflow file is not in the run's name.** GitHub's pages describe `job_workflow_ref` for reusable workflows only. Never
     give Azure a name without the file: any workflow on `main` could then sign. Repeat part 2 with `workflow_ref` in place of
     `job_workflow_ref`, in the list of keys and in `subject`, and update the credential as above.
   - **Anything else differs**, such as another repository, branch or environment: change nothing, and find out who started that run.
4. Start the workflow again. The reviewer approves the new run.

### Who can sign, then

These are the only paths to a signature:

- a `release-sign` run on `main` that the reviewer approves;
- anyone who can change that: a repository admin can change the environment's rules, and the login on the build machine is an
  admin's (see the first lines of this page). Nor do GitHub's rules demand a review for a change of `main`. A run uses the
  commit `main` had **when it was started**, for the workflow and for the tools alike, whatever `main` has when it is approved.
  So whoever approves a run also vouches for the commit that the run's page names: look that it is the one you expect;
- an Azure principal that can create role assignments on the vault.

The workflow's job has `id-token: write` and `contents: write`, and nothing else. Its actions are pinned by commit. It logs in
to Azure after every check of the draft has passed, right before it signs: no such login exists while the draft's files are
opened. (The right to ask GitHub for one, `id-token: write`, belongs to the whole job, though, so code that took over the
`check` step could ask for it. The tools that `check` starts are not given it: they get `HOME`, `LANG` and `GH_TOKEN` of the
job's environment and nothing else. But they run as the same user.) `export.py` check 6 allows those two write permissions in `release-sign.yml` alone, and only while the file has the
sha256 it names (`SIGN_WORKFLOW_SHA256`). No other workflow may use the environment `release` either. The check reads the
files as YAML, so that another spelling of a key is the same key. So a change to the workflow shows up in two files, and
`test_release_publish.py` says what must still be true of it.

## The box's metadata guard (defence in depth)

The box no longer signs, but its VM identity may hold other rights, so the guard stays. `/etc/imds-guard.nft` lets only
uid 0 reach `169.254.169.254`. Measured on the box: an ordinary user got no answer, and neither did a container on Docker's
default bridge network or the device slice. Root got 200. The guard does **not** stop these, which all reach the metadata
service as the VM identity:

- `docker run --network host` (any member of the docker group);
- passwordless sudo;
- the LXC host and sibling containers.

Check the table itself, not the unit's state. `/etc/nftables.conf` starts with `flush ruleset`, so any reload of
`nftables.service` empties the guard while its unit still reads active:

```sh
sudo nft list table inet imds_guard     # the table and its rules, not "No such file or directory"
```

## Before a release is unlocked

Two locks guard a release, and both must be open:

- **The code lock.** `release_checks.LOCKED` names what is missing, or is `None` when it is open. While it names something,
  `release_cut.py --go` and the workflow both refuse. Opening it is a reviewed pull request that sets it to `None`. A release is
  cut from a checkout of its own commit, so the lock has to be open in that commit.
- **The box lock.** `release_cut.py --go` also refuses unless `FROSTLINE_RELEASE_GO_UNLOCKED=1` is set in the release shell.

Before the first release, both of these must be done:

1. **The review of these tools.** The code lock stays until the person who owns the release has read them.
2. **The setup above**, in its order. The first signing run checks it end to end. If the vault key is not `release-key.pub`,
   openssl refuses the signature and nothing is uploaded.

## What a release has to pass

The tools check the files themselves ("What is trusted, and what is shown"). What they cannot check is that the kit works. That is this table. Each row is
run by its own script on the machine it needs, on **the files of the release** and not on an earlier build:

| Row | What has to work |
| --- | --- |
| `first-install` | the install line on an empty machine |
| `update-little-room` | an update from the last release with too little room: it says so and changes nothing |
| `update-much-room` | an update from the last release with room |
| `update-while-in-use` | the same while somebody starts a device |
| `rollback` | back to the last release after the update |
| `settings` | `frostline up settings`, a tap, `frostline down` |
| `react-native` | a React Native app starts and answers taps |
| `https-page` | a web page over HTTPS, in many starts |
| `xctest` | a logic, a hosted and a UI test through `frostline test xctest` |
| `prebuilt-fit` | every prebuilt part of the kit fits the sources beside it |

`release_proof.py` puts the results into `PROOF-RECEIPT.json` (step 3). It refuses a row that is missing, failed, or ran on
other files. Without the receipt, `release_cut.py --go` and the workflow both refuse. The receipt is uploaded with the
draft and published with the release, so its commands name no machine, person or home folder. `SHA256SUMS` cannot list it,
because the receipt names the digest of `SHA256SUMS`.

The receipt says what somebody ran, in their own words. It is not proof against somebody who writes a false row, no tool runs
the checks again, and the signature does not cover it. The file says so in its field `about`.

## One release, step by step

1. **Claim the number.** Open a pull request that writes the kit's next number and what the core changes against the last
   release (`canon/darling/core-changes.json`: `core_check.py` says what is missing in it), and nothing else. Then merge it:

   ```sh
   python3 canon/darling/core_public.py series-at --release 4.38.49 --private-commit "$(git rev-parse origin/main)"
   ```

   This is the kit's number, not the tag's version ("Two numbers"). `private_commit` keeps its old name: for a public
   release it names the commit of `main` the claim was written on. The record pins every core patch and the scripts that
   build the core. If one of them changes on `main` afterwards, the core build refuses the old claim: write a new one.

   From this commit until the release is published, **nobody merges a change under `.github/workflows`**. GitHub does not let
   a workflow's token make a tag at a commit whose workflow files differ from the ones on the default branch. The tools
   compare the two, and refuse before anything is signed.
2. **Build on the box**, from a clean checkout of the commit to release, in the capped device slice
   ([canon/docs/DEV-BOX.md](../docs/DEV-BOX.md)). Every folder below lies outside the checkout, and `ASSETS` gets the files
   of the release and nothing else. The commands run in this order, in one shell, from the checkout:

   ```sh
   X=4.38.49                                 # the kit's number
   B=~/frostline-build                       # BUILDING.md's folder
   LAST=~/release-last; LAST_TAG=v0.2.0      # the last release's files
   ASSETS=~/release-assets
   RUNTIME=<RuntimeRoot folder>; SDK=<iPhoneSimulator.sdk folder>
   XCODE=<Xcode.app, or its iPhoneSimulator.platform folder>
   mkdir -p "$LAST" "$ASSETS" "$B"/download "$B"/sample
   gh release download "$LAST_TAG" -R <owner>/<repo> -D "$LAST"
   (cd "$LAST" && openssl dgst -sha256 -verify "$OLDPWD"/canon/ci/release-key.pub -signature SHA256SUMS.sig SHA256SUMS && sha256sum -c --quiet SHA256SUMS)
   tar -xf "$LAST"/frostline-kit-canon*.tar -C "$B"/download --strip-components=3 --wildcards './stack/setup/layouts*' './stack/setup/manifests*'
   tar -xzf "$LAST"/frostline-sample-paritylab-canon*.tar.gz -C "$B"/sample
   ```

   `download` now holds the folders `layouts/` and `manifests/`, which let a new machine fetch the iOS runtime from Apple. They
   are not in the repository, and the last release's fit as long as the iOS version is the same. Without them the builder
   makes a kit that cannot download the runtime, and the tools here refuse it.

   **The core.** Run parts 1 to 4 of the commands in [BUILDING.md](../../BUILDING.md) section 5. Then build the same core
   once more, in another folder and with another number of jobs, compare the two with each other and with the last
   release's, and pack the source:

   ```sh
   python3 canon/darling/core_public.py compose --source "$ARM_BOOTSTRAP_PRIVATE"/src/darling-pub --out "$B"/core-again
   python3 canon/darling/core_public.py build --out "$B"/core-again --link-root "$RUNTIME" --jobs 3
   python3 canon/darling/core_check.py --core "$B"/core --again "$B"/core-again --last-kit "$LAST"/frostline-kit-canon*.tar --out "$B"/core/core_check.json
   python3 canon/darling/pack_source.py --core "$B"/core --assets "$ASSETS"
   ```

   `core_check.py` refuses a core that has other symbols than the last one and does not name each of them, with its reason, in
   `core-changes.json`. `pack_source.py` refuses when the checkout is not the one the core was built from. It runs before the
   kit is built, because the kit names the archive with its sha256 (`stack/SOURCE-OFFER.json`).

   **The recording.** A kit carries every compile step that a start of a device makes, recorded once for each kind of start in
   `canon/stack/kit/variants.txt`. Real devices record them on the build machine, with a kit of the same commit
   installed that has no recording yet. An earlier kit's recording does not fit: a step is found by the sha256 of its sources.
   Every recording starts its devices without the prepared iOS cache; `build.sh --record-prebuilt` sees to that itself. The
   box makes that cache in the background, and what a recording does must not depend on whether it was ready.

   ```sh
   # small test bundles of our own, for the three test runs among them
   python3 canon/stack/kit/xct-fixtures/build.py --native-build "$B"/compiler --out "$B"/xct
   # the kit without a recording, and its install. Exit 4 is expected: its first start has nothing recorded
   python3 canon/stack/kit/kit_inputs.py write "$B"/inputs-bootstrap.json runtime="$RUNTIME" sdk="$SDK" xct=build derived="$B"/derived \
     core="$B"/core cache="$B"/cache work="$B"/work download="$B"/download
   FROSTLINE_KIT_RELEASE=release-bootstrap bash canon/stack/kit/build.sh --inputs "$B"/inputs-bootstrap.json --out "$B"/out-bootstrap --bootstrap
   sudo bash "$B"/out-bootstrap/install.sh --yes --kit "$B"/out-bootstrap/frostline-kit-canon4.12.tar --keep-prev --no-warm \
     --toolchain "$B"/compiler --xctest-platform "$XCODE"
   # the recording, into the folder the devices of this account write to
   STORE=~/.local/state/frostline/tmp/frostline-prebuilt-record
   rm -rf "$STORE" && mkdir -p "$STORE"
   bash canon/stack/kit/build.sh --record-prebuilt "$B"/sample/frostline-sample-paritylab/ParityLab.app --record "$STORE" \
     --record-xct "$B"/xct:LogicTests --record-xct "$B"/xct:HostedTests --record-ui "$B"/xct:UITests
   cp -a "$STORE" "$B"/record
   ```

   **The kit**, built twice from scratch and compared, then its installer:

   ```sh
   python3 canon/stack/kit/kit_inputs.py write "$B"/inputs-release.json runtime="$RUNTIME" sdk="$SDK" xct=build derived="$B"/derived \
     core="$B"/core cache="$B"/cache work="$B"/work download="$B"/download record="$B"/record
   bash canon/stack/kit/build.sh --inputs "$B"/inputs-release.json --out "$B"/out-release --release "$X" --check-reproducible
   cp "$B"/out-release/frostline-kit-canon4.12.tar "$ASSETS"/frostline-kit-canon"$X".tar
   cp "$B"/out-release/install.sh "$ASSETS"/install-canon"$X".sh
   python3 canon/stack/kit/pin_kit.py "$ASSETS"/install-canon"$X".sh "$ASSETS"/frostline-kit-canon"$X".tar
   ```

   `build.sh --release` refuses unless the checkout is clean (nothing changed or untracked). It checks again after the seal
   and after the kit is built. `make_kit412.py` checks the tree itself before it writes the kit's build record
   (`stack/KIT-RELEASE.json`: `build_commit`, `build_tree_clean`), so the environment alone never makes a kit "clean". A
   release kit is an uncompressed `.tar`; do not pass `--zstd`.

   **The sample app, CanvasKit and the list.** The app comes from the last release ("The sample app" below), its three files
   from this commit:

   ```sh
   cp canon/ci/examples/sample/* "$B"/sample/frostline-sample-paritylab/
   tar -C "$B"/sample --sort=name --mtime=@0 --owner=0 --group=0 --numeric-owner --mode=u+rw,go-w,a+rX --format=gnu -cf - \
     frostline-sample-paritylab | gzip -9n > "$ASSETS"/frostline-sample-paritylab-canon"$X".tar.gz
   cp "$B"/cache/canvaskit/canvaskit.js "$B"/cache/canvaskit/canvaskit.wasm "$ASSETS"/
   (cd "$ASSETS" && sha256sum canvaskit.js canvaskit.wasm frostline-* install-* > SHA256SUMS && ls)
   ```

   `ASSETS` now holds seven files: the kit, the installer, the sample, the source archive, `canvaskit.js`, `canvaskit.wasm`
   and `SHA256SUMS`. The tools refuse any other file, because the signature would cover something that nobody checked.
3. **Prove it.** Run the table ("What a release has to pass") on these files, and write one object for each row into
   `ROWS.json`, as `release_proof.py --help` describes it. Then:

   ```sh
   python3 canon/ci/release_proof.py --commit "$(git rev-parse HEAD)" --assets "$ASSETS" --rows ROWS.json
   ```

   It writes `PROOF-RECEIPT.json` into `ASSETS`, or says which row does not hold.
4. **Dry run, then upload the draft**, as the release user, from the clean clone:

   ```sh
   python3 canon/ci/release_cut.py --repo <owner>/<repo> --tag vX.Y.Z --commit SHA --assets "$ASSETS" --notes NOTES.md --words WORDS.json
   python3 canon/ci/release_cut.py --repo <owner>/<repo> --tag vX.Y.Z --commit SHA --assets "$ASSETS" --notes NOTES.md --words WORDS.json \
       --expect-sums DIGEST --go
   ```

   `WORDS.json` is the private scrub word list. It is kept on the box and never committed. The dry run prints the sha256 of
   `SHA256SUMS`; retype it as `DIGEST`. The tool copies `ASSETS` once into a fresh 0700 folder, and every check and the
   upload read that copy. Its checks:

   - the interpreter, the user, the environment and the tools, as described under "Who runs what";
   - `<owner>/<repo>` is the repository whose numeric id the tool pins, not a fork, and public;
   - the checkout's own git config sets no `core.fsmonitor`, `core.hooksPath`, `http.*`, `include.*`, `includeIf.*`,
     `alias.*` or `url.*`. This is read before git fetches anything;
   - the commit is on `main` in a fresh fetch, `main` has the same files under `.github/workflows`, and the checkout's
     `release-key.pub` is the one `main` has;
   - the checkout is that commit, with nothing changed, untracked or ignored (`git status --porcelain
     --untracked-files=all --ignored`), and no file is marked skip-worktree or assume-unchanged (`git ls-files -v`);
   - the tag is `vX.Y.Z`, and neither the tag nor a release of it exists. Only gh's exact `gh: Not Found (HTTP 404)` counts
     as free;
   - `SHA256SUMS` lists exactly the folder's files (all but itself and the receipt), with their digests, and its own
     sha256 is `--expect-sums`. A `SHA256SUMS.sig` in the folder is refused, and so is anything that is not a regular file;
   - the kit's number, which `series-at.json` at the commit claims, is the next one after the newest published ("Two numbers");
   - the folder holds the seven files of step 2 and no other, the kit, the installer and the sample with that number;
   - the installer is the commit's `install.sh` with the kit's name and sha256 filled in, byte for byte. CanvasKit is the build
     the commit pins (`fetch_canvaskit.py`). The sample holds the commit's three files and the app the commit pins
     (`canon/ci/examples/sample-app.sha256`), and nothing else;
   - every file in the kit comes from the commit, or is one of the kinds named in "What is trusted, and what is shown"
     (`release_kit_files.py`; `build.sh --release` asks the same as soon as the kit is built);
   - the kit holds only regular files, directories and hard links to a file listed before them, none setuid or writable for
     others. Every member is under `./`, with one member per path, also after normalising. The kit is unpacked once, and its
     content digest is recomputed from those files and must equal `KIT-FILES.json`'s list and digest, `core.json`'s and
     `KIT-VERSION.json`'s.
     Its claim and build record are read from the unpacked tree, and must match `series-at.json` at the commit, name the
     commit, and record a clean tree. All four identity files claim the same number, and none is marked as no release;
   - the kit's core was built from the commit's own patches, in their order, and from its pinned inputs. Both are read from
     the commit with git and compared with what the kit records;
   - the core check passed for this number, on the very binaries the kit holds, and against the newest published kit (its
     number, and the sha256 GitHub has of it);
   - the kit can download the iOS runtime by itself (it is no import-only kit);
   - the release ships exactly the source archive the kit names, with its sha256 and size. The archive names the core's own
     commit and patch order, holds each patch byte for byte and the source beside them, and holds no hash of an Apple file
     that the core's binaries do not hold;
   - with `--go`, the proof receipt names this commit and this `SHA256SUMS`, and says of every row of the table that it passed;
   - the scrub gate finds no word in any file, the receipt, the notes or the title.

   With `--go`, it checks the tag again, makes a draft targeting the commit with every file and the receipt, and no
   signature, and reads the draft back. It prints the digest to give the workflow.
5. **Sign and publish.** This is the step that others see. **No agent approves this run, and none starts it without the word
   of the person who owns the release.** Start the workflow from `main`, in the browser or with this command. Then the
   reviewer approves it, in the browser, in the `release` environment:

   ```sh
   gh workflow run release-sign.yml -R <owner>/<repo> --ref main -f tag=vX.Y.Z -f sums_sha256=DIGEST
   ```

   The run's name shows the tag and the digest. The reviewer approves only when both are the ones of step 4. The run then has
   three parts of its own (`release_publish.py`):

   **`check`** checks the draft again from scratch, with no login to Azure:

   - the repository is the pinned one, the tag does not exist, and the release is a draft that is not marked as a
     pre-release (GitHub would never show one of those as the latest);
   - the draft targets a full commit on `main`, and has the release's title and no signature;
   - it downloads every file of the draft into a fresh 0700 folder, and GitHub's digest of each must be the bytes;
   - every check of step 4 on the files runs again on them, the kit's number and the receipt included;
   - the scrub runs with the word list from the environment's secret.

   **`publish`** comes after the login. It takes what `check` wrote down (compared by its sha256), and signs last:

   1. the draft must still have exactly the checked files, title and notes, and the tag must still be free;
   2. the vault signs exactly the checked `SHA256SUMS` bytes;
   3. openssl checks the signature against `main`'s `release-key.pub`. A signature that does not verify is a signing
      failure, and it is never uploaded;
   4. it uploads `SHA256SUMS.sig`, reads the draft back, publishes it as the latest release (which makes the tag at the
      commit), and reads the release back. Following an annotated tag, it reaches the commit. Both times the title and the
      notes must still be the ones it checked. GitHub can be some seconds late: while something is only missing, the tool
      asks again for up to a minute. An answer that is wrong (another digest, commit, title or text) fails at once.

   Whatever goes wrong from the upload on, the release is moved back to draft and the signature deleted: a refusal, a tool that
   hangs or dies, a run that somebody cancels. It is tried again for up to a minute. If it still fails, the last line says so,
   and someone must take the release down by hand. A run that stops before the upload leaves no signature anywhere: the
   signature exists only in the run's temporary folder.

   **`state`** runs last, whatever happened before, and says in one line what GitHub has now: a draft, or public, signed or not,
   whether it is the latest release, and where the tag is. Read that line first when a run is red.

   The latest release is the one that the repository's page shows. GitHub never takes a draft for it: until the run publishes
   it, and again once it is taken back, the page shows the release before. When a public, signed release is not the latest,
   nothing is withdrawn, and the line names the command that sets the mark.

### After a failed publication

When the run fails after it published, the release is a draft again, but **the tag stays on GitHub**. The last line says
so. (When it says that the tag cannot be read, look at the repository's page of tags: it may have come since.) The next
run is refused, because the tag exists. No tool deletes a public tag: for a moment the release was public, and somebody may
have fetched it. The person who owns the release decides:

- **The files are right** (GitHub was late, or the notes were changed): put the notes right, delete the tag in the browser
  (the repository's page of tags), and start the workflow again with the same draft and the same `DIGEST`. Whoever fetched
  the release has the same bytes.
- **The files are wrong**, or you are not sure: leave the tag and delete the draft. Both numbers are used up, so that no
  number ever means two different files. Start again at step 1 with the next version for the tag. The kit's number goes up in
  its second part: a 4.38.49 that was public for a moment is followed by 4.39.0, because the tools take 4.38.50 only after a
  published 4.38.49.

## The sample app

`frostline-sample-paritylab-canonX.Y.Z.tar.gz` holds our fixture app ParityLab and three files of the commit
([`canon/ci/examples/sample/`](examples/sample/)). The app is ours, and nothing in it is Apple's. Its source is
[`canon/valtools/paritylab/app/`](../valtools/paritylab/app/), but it is built on a Mac, so no build of this repository on
Linux makes it. What ties it to a commit are the sha256 values of its four files in `canon/ci/examples/sample-app.sha256`: the
tools refuse a sample with any other byte. They do not show that the app came from the source. To make it again, on a Mac
with Xcode 26.6 (17F113):

```sh
xcodebuild -project canon/valtools/paritylab/app/ParityLab.xcodeproj -scheme ParityLab -configuration Release \
  -sdk iphonesimulator -derivedDataPath build ARCHS=arm64 ONLY_ACTIVE_ARCH=NO CODE_SIGNING_ALLOWED=NO build
```

The app is then `build/Build/Products/Release-iphonesimulator/ParityLab.app`. Whether two such builds are the same bytes has not
been tried. A new app needs new values in `sample-app.sha256`, in a reviewed change, before the commit that is released.

## What changed from the private release path

Until 12-21 a release went through three steps:

1. A lab canary built and proved a commit of the private repository.
2. `release.py promote` signed it and published it there.
3. `release_public.sh` copied the signed release to this repository, tagged on an export of that commit.

Now there is one repository, one build on the box, and one signing run in GitHub Actions. The export and the copy step are
gone, and so is signing on a VM. The lab canary is gone too: the table in "What a release has to pass" is where a release
is proven.
