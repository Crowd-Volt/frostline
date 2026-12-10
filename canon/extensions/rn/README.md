# React Native development on Frostline

`frostline rn` is part of the `frostline` front. For a box you reach over HTTPS, run it on the Mac or Linux machine that runs Metro, and run the install line your admin gave you there once (it installs `frostline` and logs in). On the box itself it runs where Metro runs. It needs no Python.

Use a simulator development build registered with `frostline app add`. Start Metro, and any backend the app talks to, the way you already do. Frostline never starts them.

```sh
npx expo start --dev-client --host localhost --port 8081
```

Then run one command from the project. It forwards Metro and each backend port to the device, launches the registered build and returns your shell once the app is ready. Select a device you own and a label from your app's first screen.

```sh
frostline --device my-device rn up MyApp --forward 3000 --forward 4000 --wait-for "Home"
```

`--forward 3000,4000` is the same as repeating the option. `--port` is the Metro port (default 8081). A box allows each member eight forwards at once, so you can add up to seven backend ports.

Before it touches the device, `rn up` checks that Metro and every forward port answer on `127.0.0.1` of the machine it runs on. If one does not, the command fails at once and names the port, with `"error": "preflight"`. Metro's own `--host localhost` can bind only `[::1]` (IPv6): `rn up` says so when it finds that, and the fix is `--host 127.0.0.1` or `NODE_OPTIONS=--dns-result-order=ipv4first`. A backend is judged by the rule of `net forward`: the listener must be your Unix account's, or a port Docker publishes on that address (the root `docker-proxy` holds published container ports). Other accounts' listeners and system services such as sshd are refused. On a shared machine a published port includes a container another account published through that daemon, which takes root-equivalent access there.

The command prints one JSON line on stdout with the `session` ID, and a short summary on stderr unless you pass `--json`. Each entry in `forwards` gives the address the device uses:

```json
{"role": "backend", "port": 3000, "local": "127.0.0.1:3000", "device": "127.150.2.3:3000"}
```

The device's own `localhost` does not reach your machine, so point the app's backend URL at the `device` address. A device keeps the same address across sessions. `frostline --device my-device net status` prints it, so you can set the URL before you start Metro.

### A dev client against a local backend, in one command

An Expo or React Native development client needs three things from your machine: Metro, the backend, and the address the app uses for each. `rn up` carries Metro and every `--forward` port, and starts the app with Metro's address in its launch arguments, so the dev client opens its bundle with no deep link and no launcher screen.

```sh
# 1. the device's address is fixed for the device name: put it in the app's backend URL before Metro starts
ADDR=$(frostline --device my-device net status --json | sed -n 's/.*"address": *"\([^"]*\)".*/\1/p')
EXPO_PUBLIC_BASE_URL=http://$ADDR:3000 npx expo start --dev-client --host 127.0.0.1 --port 8081 &
npm run backend &            # listens on 127.0.0.1:3000

# 2. carry Metro and the backend to the device, launch the app on Metro, and wait for the first screen
frostline --device my-device rn up MyApp --port 8081 --forward 3000 --wait-for "Home"
```

A backend that is already on the tailnet or the internet needs no `--forward`: the device reaches those hosts itself. After you edit the app, `frostline rn reload --expect Home` reloads it and proves the new bundle loaded.

If your client insists on its launcher's deep link, the answer carries `metro_url` (Metro as the device reaches it, for example `http://127.150.2.3:8081`). Build the link from it and open it with Code Mode, `d.device.openUrl({url})`, after `rn up` returns. A device name you have not used before works: `rn up` creates it.

A background process holds the forwards until the device goes down. Use the same shell to inspect the front, reload the app, or end the session. `rn down` shuts the device down and waits for the forwards to close.

```sh
frostline --device my-device rn status
frostline --device my-device rn reload
frostline --device my-device rn devmenu
frostline --device my-device rn down
```

Pass `--attach` to stay in the foreground until the device goes down; Ctrl-C then closes the forwards. Use it when your script supervises the process, or when your runner kills background processes after each command. If the launch fails, no forward stays open. The answer says whether the device was started (`"device_started"`); if it was, run `frostline down` before you retry.

### When a launch fails

Every launch keeps a run folder under `~/.local/state/frostline/rn/` (the ten newest stay). It holds `forward.log` (what the box's forward command printed), `front.log`, `prewarm.json` and `result.json`, the launch's last answer. A failed `rn up` names the folder in `"run"` and `"forward_log"`, and `frostline rn status` names the last one when no session is running (`"last_run"`). The background process writes its own errors to `keeper.log` next to them.

`the device forward closed before startup` is followed by the box's own words, for example `permission: start forwards on a device assigned to your member account`, and its hint for the next step in `"next"`.

`rn reload --expect LABEL` proves the reload: a fresh bundle request, its successful response, then the label on screen. `--settle S` sets the seconds kept after the previous reload (default 20).

`rn devmenu` opens the app's dev menu, as Metro's `d` key does (on the front's own message sockets, and through Metro's when the app's sockets reach it). `frostline device shake` opens it from the app's side.

### Optional project defaults

You do not need a config file. To save typing, you can add `.frostline.yaml` to the project root, which is the nearest folder with a `package.json` or `.git`, starting from where you run the command. With the file below, `frostline --device my-device rn up` is enough. Frostline reads this file and never creates or changes it.

```yaml
app: MyApp
metro: 8081
forward: [3000, 4000]
ready_label: Home
```

All four keys are optional, and command-line options override them. `--forward` replaces the file's whole list. The file takes only these keys, with plain or quoted values. `forward` can also be a block list with one `- PORT` per line. Ports in the file must be from 1024 to 65535. It cannot hold URLs or commands. An unknown key or invalid value stops the command with the line number. The file must be a plain file of yours that other accounts cannot write.

The front passes ordered launch arguments through `up --app-arg`. These launches bypass the warm standby. It sends dev-menu defaults without opening the registry's app directory. Supply additional `--app-arg=VALUE` flags after the defaults to override them. Keep URL userinfo, queries, and fragments out of launch arguments.

## From a laptop

With an HTTPS context the packager and your backends stay on the laptop, and the front reaches the box only with your token. `rn up` needs a token with the `forward` scope. Without it the front refuses before anything starts: no forward, lease or launch.

```sh
frostline --context my-box --device my-device rn up MyApp --port 8081 --wait-for "Home"
```

## Embedded JavaScript for release and CI

Run `_rn-push` from a build client with the project's dependencies installed. Use an HTTPS context with install
and drive scopes for a remote device. Register a simulator release shell with `frostline app add PATH --name NAME` before pushing to a device. Use a shell that already
contains the embedded bundle and its asset directories.

```sh
frostline --context ci app add /path/to/MyApp.app --name MyApp --no-warm
frostline --context ci --device ci-1 _rn-push MyApp --shell /path/to/MyApp.app --entry-file index.js
frostline --context ci --device ci-1 _rn-push MyApp --entry-file index.js
```

`_rn-push` prints the native fingerprint. If the fingerprint has no cached shell, build for the iOS
simulator, register it with `frostline app add`, and pass the resulting `.app` with `--shell`. Keep the shell cache between CI runs on the build
client. Pass `--exporter react-native` for the React Native CLI. For Expo, pass the same entry point as the
shell build. Pass project-relative files used by prebuild or config plugins with `--native-input FILE`.
If the shell uses a different embedded layout, supply its `--bundle-path` and `--assets-path`.
The export uses paths relative to the app root, and every exported asset directory must exist in the shell.

The second example uses the shell cache on macOS. On Linux, supply the prebuilt shell so the adapter can read its Xcode and SDK versions. If the shell embeds
Hermes bytecode, pass its matching host compiler with `--hermesc PATH`. The adapter checks the bytecode version
and refreshes Expo Constants when the shell includes its resource bundle. Frostline checks the existing native
Mach-O signatures during add. An HTTPS push tries binary patches against the previous successful build in the same shell cache entry. A CI suite that manages its own simulator launches can use
`_rn-push NAME --shell PATH --hermesc PATH --stage-only`, from the account whose suite uses the app (`--shared` is refused
on a team box).

Native dependency detection uses installed package versions. Pass an explicit `--native-input` for local code
or patches that change a native package without changing its package version.
