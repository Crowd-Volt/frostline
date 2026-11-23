# React Native development on Frostline

Use a simulator development build registered with `frostline add`. Start Metro on the machine running the extension.

```sh
npx expo start --dev-client --host localhost --port 8081
```

From a second shell, launch the registered build. Select a device you own and a label from your app's first screen.

```sh
frostline --device my-device rn up MyApp --port 8081 --wait-for "Home"
```

The command prints launch JSON and stays attached while the device session is live. While it runs, use another terminal to inspect the front, reload the app, or shut down the device.

```sh
frostline --device my-device rn status
frostline --device my-device rn reload
frostline --device my-device down
```

The extension passes ordered launch arguments through `up --app-arg`. These launches bypass the warm standby. The extension sends dev-menu defaults without opening the registry's app directory. Supply additional `--app-arg=VALUE` flags after the defaults to override them. Keep URL userinfo, queries, and fragments out of launch arguments.

For an SSH context, run the Frostline client on the Mac or Linux machine that runs Metro. Install it there with `ssh YOU@BOX frostline client --script | sh -s ssh://YOU@BOX`. Install the extension from the same release as the remote CLI. From a source checkout:

```sh
install -Dm 0755 canon/extensions/rn/frostline-rn "$HOME/.local/libexec/frostline/frostline-rn"
frostline --context my-box --device my-device rn up MyApp --wait-for "Home"
```

The packager stays on the client machine. The extension carries device traffic over the existing SSH forward stream and uses a private Unix socket for its status and reload commands.
