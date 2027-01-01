# The line for xcodebuild that you have already

A script or a CI file that builds for the simulator can stay as it is, with `flb` before `xcodebuild`:

```bash
flb xcodebuild -workspace MyApp.xcworkspace -scheme MyApp -configuration Release \
  -destination 'generic/platform=iOS Simulator' -derivedDataPath build CODE_SIGNING_ALLOWED=NO clean build
```

The app is where Xcode puts it, here in `build/Build/Products/Release-iphonesimulator`. Projects, workspaces, schemes, targets, configurations,
`-xcconfig` and `NAME=VALUE` mean what they mean there, and so do `-list`, `-showBuildSettings`, `-resolvePackageDependencies`, `clean` and the exit
status. So do `test`, `build-for-testing` and `test-without-building`, for [tests](tests.md#build-once-test-many-times). Warnings and errors go to the
standard output in the compiler's own form, so that a formatter behind the line still reads them. `flb xcodebuild -help` has the whole list.

- **Nothing is passed over in silence.** A line that asks for something that is not done here ends with one sentence that says what to write or where
  to do it: an app for a Mac, tests on a real iPhone, `analyze`, `docbuild`. An option that `flb` does not know ends the line too. An option that has
  no effect here, like `-packageCachePath`, is named once.
- **For a real iPhone** write `-sdk iphoneos` or `-destination generic/platform=iOS`, when the tools have [that SDK](iphone.md). A `build` with
  neither `-sdk` nor `-destination` means a real iPhone for Xcode too, but most who write it here want the simulator, so it ends with a sentence that
  names both. Only `-showBuildSettings` answers without them, for the simulator, and says so.
- Which phone the tests run on is Frostline's choice. `name=`, `id=` and `OS=` in `-destination` have no effect, and a run says so.
- A build signs for nobody, so words about teams and profiles change nothing in it.

## Build for testing

```bash
flb xcodebuild build-for-testing -project MyApp.xcodeproj -scheme MyApp -destination 'generic/platform=iOS Simulator' -derivedDataPath build
flb xcodebuild test-without-building -xctestrun build/Build/Products/MyApp_iphonesimulator27.3-arm64.xctestrun
```

The first line builds what the scheme builds for testing and all its test targets, unit and UI. Everything lies in `build/Build/Products`, as Xcode lays
it: the bundles in `Debug-iphonesimulator`, and beside that folder one `.xctestrun` file, or one for each test plan (`MyApp_Smoke_iphonesimulator27.3-arm64.xctestrun`).
The folder can be moved and packed; no path in the file leads out of it. [Tests](tests.md#build-once-test-many-times) says how to run it elsewhere.

| Word | |
|---|---|
| `-enableCodeCoverage YES` | with `build-for-testing`: the products count which lines run, for `frostline test xctest --enable-code-coverage` |
| `-testPlan NAME` | this test plan alone; without it a file for each plan of the scheme, and `test-without-building` with a scheme takes the default one |
| `-only-testing:TARGET/SUITE/TEST`, `-skip-testing:...` | at the build they go into the file, at the run they choose from it |
| `-only-test-configuration NAME`, `-skip-test-configuration NAME` | which configuration of the test plan. The tests run once: of several the first one is taken, and that is said |
| `-retry-tests-on-failure`, `-test-iterations N` | where tests run: those that failed or crashed run again, in a fresh start of the app, until they pass or have had N runs in all (3, and 20 at most). One that passes then is called flaky, with what it said at first, and the line succeeds. It needs a Frostline whose `test xctest` has the same words |
| `-resultBundlePath FOLDER.xcresult` | where tests run: their results go there, for [tools that read them](#results-for-other-tools). Nothing is written over what is there |
| `test-without-building -scheme NAME` | runs what `build-for-testing` left for the same `-derivedDataPath`. It never builds: when nothing is there it says so and fails |

Not done, and refused by name: `-testProductsPath` and `-enumerate-tests`. `-run-tests-until-failure` and
`-test-iterations` without `-retry-tests-on-failure` have no effect, and that is said once. Nor has `-enableCodeCoverage YES` where tests run. A failed `build-for-testing` leaves no `.xctestrun` file, not even that of an earlier build.

In the folder of a Swift package the same lines work with `-scheme` and the package's name. Its libraries and resources lie in its test bundle.

## Results for other tools

Tools around `xcodebuild` read what came out of a run from a folder `NAME.xcresult`, by `xcrun xcresulttool`. A run of tests leaves such a folder at
`-resultBundlePath`, or without that word in `Logs/Test` of `-derivedDataPath`, and says where.

**It is not Apple's format.** The folder holds one file, `frostline-results.json`, in Frostline's own form. Xcode does not open it, and the
`xcresulttool` of Xcode does not read it. The one of these tools does, and it knows two calls:

```bash
xcrun xcresulttool version
xcrun xcresulttool get test-results tests --path results.xcresult     # JSON in the form of Apple's answer
```

It refuses every other call, and a result bundle that Xcode made. The answer has each test by bundle, suite and name, with its result, its time,
its failures with file and line, and each run of a test that ran again. A test without a result counts as failed there. Left out are the phone, the
configurations of a test plan, the arguments of a test's cases, attachments, coverage and logs. For all else there is JUnit: `flb test --junit FILE`.

## Tools that call `xcodebuild` by its name

The folder `swb/on-path` of the installed tools holds an `xcodebuild` and an `xcrun`. With it first on `PATH`, a tool that starts
them reaches `flb xcodebuild`, the SDK of these tools, and Frostline for `xcrun simctl`:

```bash
export PATH="$HOME/buildkit-tc/swb/on-path:$PATH"
```

fastlane's `scan` runs on Linux with that and one word more. It begins its line with `set -o pipefail`, which `/bin/sh` of Ubuntu and Debian does not know;
`bash.rb` in the same folder has Ruby give such a line to bash:

```bash
export RUBYOPT="-r$HOME/buildkit-tc/swb/on-path/bash.rb"
fastlane scan
```

In a `Scanfile`:

```ruby
project "MyApp.xcodeproj"
scheme "MyApp"
destination "platform=iOS Simulator,name=iPhone 17"   # named here, so that scan need not choose; Frostline takes the phone
output_types "junit"
xcodebuild_formatter ""      # then scan writes report.junit from the results; xcpretty would look for XCTest's own lines and leave it empty
```

`number_of_retries 2` runs the tests that failed again, and one that passes then does not fail the run.

## An archive, and an .ipa of it

```bash
flb xcodebuild archive -workspace MyApp.xcworkspace -scheme MyApp -destination generic/platform=iOS -archivePath build/MyApp.xcarchive
flb xcodebuild -exportArchive -archivePath build/MyApp.xcarchive -exportOptionsPlist ExportOptions.plist -exportPath build/out
```

`archive` builds what the scheme's page Archive says, in its configuration, for a real iPhone, and runs that page's scripts (`ARCHIVE_PATH` is set for
those after it). The archive is laid out as Xcode's: the app in `Products/Applications`, stripped as for an install, and in `dSYMs` the names that a
crash report needs, one `.dSYM` for each program and library. One that is missing is named. Without `-archivePath` it goes into the cache, and the
line says where. It replaces an archive that is there, and nothing else.

A configuration with `ENABLE_TESTABILITY = YES`, as Debug mostly has it, is not stripped, so archive with Release.

What CocoaPods builds keeps its debug entries, with paths of the machine that built it, because CocoaPods writes `STRIP_INSTALLED_PRODUCT = NO` into its
project. Here nothing is stripped against a setting. Lines in the Podfile change it, and the `.dSYM` stays complete:

```ruby
post_install do |installer|
  installer.pods_project.build_configurations.each { |one| one.build_settings['STRIP_INSTALLED_PRODUCT'] = 'YES' }
end
```

`-exportArchive` writes `MyApp.ipa` and the options that it went by. **Nothing is sent to Apple or asked there.** It reads the finished file and warns
about what an iPhone would refuse, and with the method `app-store-connect` about what Apple's upload is known to refuse
([how](iphone.md#read-a-finished-file-as-apple-would)). Of the options file:

| Key | |
|---|---|
| `method` | `app-store-connect`, `release-testing`, `debugging`, `enterprise`, or their older names `app-store`, `ad-hoc`, `development` |
| `destination: upload`, `signingStyle: automatic`, `method: validation` | refused, because they ask Apple |
| `thinning`, `manifest`, `generateAppStoreInformation`, `testFlightInternalTestingOnly`, `distributionBundleIdentifier` | refused when they ask for something |
| `uploadSymbols`, `manageAppVersionAndBuildNumber`, `stripSwiftSymbols`, and those about bitcode and asset packs | no effect, and that is said. Send the folder `dSYMs` to the service that reads your crash reports |
| a key that Xcode does not know | refused, since it is most often a mistake in writing |

When it refuses it has written nothing.

### Signed with your certificate

Without a certificate the `.ipa` is signed for nobody, and the line says which profiles are missing before an iPhone takes it. With yours it is
signed. These words are our own, Xcode has none like them, because it takes certificates from the Keychain of a Mac:

```bash
flb xcodebuild -exportArchive -archivePath build/MyApp.xcarchive -exportOptionsPlist ExportOptions.plist -exportPath build/out \
  -signingCertificate ~/secrets/distribution.p12 -signingPasswordFile ~/secrets/password -provisioningProfile ~/secrets/profiles
```

| Word | |
|---|---|
| `-signingCertificate FILE.p12` | your certificate with its key, as the Keychain exports it |
| `-signingPasswordVariable NAME`, `-signingPasswordFile FILE` | where its password is: the name of a variable, or a file. The password itself is never a word of a command |
| `-provisioningProfile PATH` | a profile, or a folder of them; more than once. The app and each extension need one. The one that fits best is taken, or the one that `provisioningProfiles` in the options file names, by its name or its UUID |

- **Everything is compared first**: each profile with the certificate, the method, the identifier and its end, and what each program claims with what
  its profile gives. All that does not fit is said at once, and then nothing is signed. `teamID` and `signingCertificate` of the options file have to
  be those of your certificate.
- **The key stays in memory.** `flb` writes it into no file on a disk. The two programs that see it get an empty environment and an empty folder, and
  no message repeats what they say. When the line ends, however it ends, nothing of the key is left.
- **Never during a build.** `archive` and every other build refuse these words, because the scripts of the project run then. In a CI set the variable
  for the step of the export alone, after the build.
- Afterwards every signature is read again. Whether Apple gave out the certificate and the profile only Apple can say, and an app for a watch or an
  app clip inside is not signed here.

## Schemes

A scheme builds all its targets, in its configuration, and runs its own scripts before and after the build with the settings of the target that it
names. `flb build`, `flb run` and `flb test` take one with `--scheme NAME`. Without that `flb build`, `flb run` and `flb dev` build the app alone, but
when a shared scheme of the app has such scripts they build by it and say so, because the scripts often write a file that the app needs. Of several
schemes they take one that starts the app in the configuration that is built, of those the one with the app's name, and name those with other scripts.
`--target NAME` builds without the scripts. `flb test` runs those of the scheme that says what is tested, or of the app's; `--no-scripts` leaves them
out. The scripts run in every build, also when nothing else has changed, as with Xcode.

A script that fails makes the build fail, as with Xcode 27.3, and when it is one before the build nothing is compiled. They run for
`flb xcodebuild ... clean` too, with `ACTION=clean`, and begin in a folder for temporary files, so they have to name the project's folder
(`$SRCROOT`). Scripts of a scheme that is not shared (`xcuserdata`) do not run. Of a scheme's page `Run`, `flb run` takes the configuration only, not
its arguments, variables or scripts.

## On a runner of GitHub Actions

The action in this folder sets the tools up on `ubuntu-24.04-arm` and builds the app of a pull request there, so no Mac is in the workflow. Its output
`app` goes into the [test action and the preview action](../../docs/ci.md), and with `build-for-testing` its output `xctest-products` into the test
action, [in the same job or in others](../../docs/ci.md#build-once-on-linux-test-on-several-runners). `OWNER` is the account that this repository is under, `REF` the commit of
the release you reviewed:

```yaml
jobs:
  ios:
    runs-on: ubuntu-24.04-arm
    timeout-minutes: 60       # the first run compiles the tools; later ones take them from the cache
    steps:
      - uses: actions/checkout@v5
      - uses: OWNER/frostline/buildkit@REF
        id: build
        with:
          sdk-url: ${{ secrets.IOS_SDK_URL }}       # your own copy of Apple's simulator SDK, in a private place of yours
          sdk-sha256: ${{ vars.IOS_SDK_SHA256 }}
          accept-sdk-notice: true                   # see below
          command: xcodebuild -workspace MyApp.xcworkspace -scheme MyApp -configuration Release -sdk iphonesimulator
      - uses: OWNER/frostline@REF
        with:
          app: ${{ steps.build.outputs.app }}
          flows: flows/
```

- **The SDK is yours to bring.** An app is compiled against Apple's iOS simulator SDK, a part of Xcode. Nothing here has it or downloads it from
  Apple. Pack the folder `iPhoneSimulator.sdk` of your own Xcode (`tar --zstd -cf sdk.tar.zst iPhoneSimulator.sdk`), put it into a private bucket, and
  give the action a signed address; or fetch it yourself in a step before and name the file with `sdk`. Apple's agreement for Xcode and its SDKs
  allows them on Apple computers only. Using your copy on this runner is your own decision, and `accept-sdk-notice: true` says that you made it.
- **It stays out of the cache.** The action keeps the tools and the packages in your repository's cache, by a list of names. The SDK and everything
  that is made from it are not on that list, so each run makes them anew.
- **`command`** is what you would write behind `flb`: `xcodebuild` with the line that your project has already, or `build MyExpoApp --config Release`.
  In a step before the action run `npm ci` or its like when the project needs it, and `sudo apt-get install -y qemu-user-static` when the app has its
  JavaScript inside.
- **Without `command`** the action only sets the tools up. The steps after it call `flb`, or `xcodebuild` itself: a program of that name is on the
  `PATH` then and gives its words to `flb xcodebuild`, so that a script of your project can stay as it is.
- **The build has no internet.** The packages and the pods come in a step of their own; after it the build reaches nothing but the runner itself. If a
  script of your project must fetch something in the middle, write `network: true`. By hand it is `flb fetch PATH` and then `flb build PATH`.
- **Core ML models and SceneKit's scenes** are converted on a phone, and the action installs none: a project with such files does not build on a
  runner yet.
- Errors of the compiler are shown at their lines in the pull request.

A build runs the project's own scripts with the rights of the job. For pull requests from forks GitHub gives the job no secrets, so there is no SDK
and no build.
