# Storyboards and xibs: what comes out as on a Mac

<!-- Written by fl-ibtool/tests/coverage.py. Do not edit it: a test fails when it is not what the program writes. -->

`fl-ibtool` compiles storyboards and xibs on Linux. This page counts how near it comes to `ibtool` of Xcode 27.2.

**How it is counted.** We keep 71 storyboards and xibs that hold many rare settings, and the values that `ibtool` wrote for them. Each setting in them is taken out, or given another value, and the page is compiled again. The result shows what the setting does in our file, and whether Xcode has the same there.

|                        | settings | as Xcode | another value | left out, told | no effect, not told |
|------------------------|---------:|---------:|--------------:|---------------:|--------------------:|
| Size classes           |       36 |       36 |             0 |              0 |                   0 |
| Gestures               |       29 |       29 |             0 |              0 |                   0 |
| Bars and their buttons |      148 |      143 |             0 |              0 |                   5 |
| Tables and collections |      138 |      134 |             1 |              0 |                   3 |
| Screens and segues     |       73 |       71 |             0 |              2 |                   0 |
| Menus                  |       15 |       15 |             0 |              0 |                   0 |
| Texts and fonts        |       60 |       52 |             4 |              1 |                   3 |
| Colours and pictures   |       50 |       43 |             5 |              2 |                   0 |
| Places and constraints |       45 |       40 |             4 |              0 |                   1 |
| Controls               |      348 |      325 |             5 |              9 |                   9 |
| Other views and things |      239 |      222 |             4 |              3 |                  10 |
| **All**                |     1181 |     1110 |            23 |             17 |                  31 |

- **as Xcode**: the setting brings our file nearer to the one of Xcode.
- **another value**: it is written, with a value that Xcode does not have.
- **left out, told**: it is not written, and a warning names it.
- **no effect, not told**: nothing is written, and no warning says so. Some of these Xcode passes over too. The others are faults of ours.

Settings that are in none of these pages are not counted.

**Whole files.** The pages were compiled 145 times, for iOS 17 and iOS 16.4. One wrong value is enough to leave the first group.

|                                                  | outputs |
|--------------------------------------------------|--------:|
| every value as in Xcode                          |      31 |
| everything there, a value or an order is another |      49 |
| something of Xcode is missing                    |      65 |
| refused                                          |       0 |

The pages are a hard test, not a picture of usual apps. Nothing here says how a page looks on a phone.

## Another value than Xcode

- `attributes`: `NSColor`
- `color`: `cocoaTouchSystemColor`, `colorSpace`, `xcode11CocoaTouchSystemColor`
- `directionalEdgeInsets`: `bottom`, `leading`, `top`, `trailing`
- `imageView`: `autoresizingMask`, `translatesAutoresizingMaskIntoConstraints`
- `integer`: `value`
- `label`: `attributedText`, `textColor`, `usesAttributedText`
- `mtkView`: `clearColor`
- `mutableString`: `base64-UTF8`
- `outlet`: `property`
- `refreshControl`: `tintColor`
- `state`: `titleColor`
- `string`: `base64-UTF8`
- `tableView`: `backgroundColor`
- `userDefinedRuntimeAttribute`: `value`
- `view`: `contentStretch`

## No effect, and not told

- `activityIndicatorView`: `hidden`
- `arscnView`: `autoresizingMask`
- `arskView`: `autoresizingMask`
- `attributes`: `NSLink`
- `audiovisualMediaTypes`: `none`
- `barButtonItem`: `selected`
- `button`: `translatesAutoresizingMaskIntoConstraints`
- `collectionReusableView`: `autoresizingMask`
- `collectionView`: `translatesAutoresizingMaskIntoConstraints`
- `collectionViewCell`: `autoresizingMask`
- `control`: `toolTip`
- `datePicker`: `contentHorizontalAlignment`
- `glkView`: `autoresizingMask`
- `mapView`: `autoresizingMask`
- `mtkView`: `autoresizingMask`
- `navigationBar`: `translatesAutoresizingMaskIntoConstraints`
- `navigationBarAppearance`: `buttonAppearance`
- `paragraphStyle`: `tighteningFactorForTruncation`
- `refreshControl`: `contentHorizontalAlignment`, `contentVerticalAlignment`
- `sceneKitView`: `autoresizingMask`
- `segmentedControl`: `alpha`, `segmentControlStyle`
- `skView`: `autoresizingMask`
- `switch`: `toolTip`
- `tabBarAppearance`: `stackedLayoutAppearance`
- `toolbarAppearance`: `buttonAppearance`
- `url`: `string`
- `viewLayoutGuide`: `followsUndockedKeyboard`
- `webView`: `autoresizingMask`
- `wkWebView`: `autoresizingMask`

## Left out, with a warning

- `backgroundConfiguration`: `imageContentMode`
- `blurEffect`: `style`
- `control`: `enabled`, `selected`
- `fontDescription`: `name`
- `imageView`: `preferredSymbolConfiguration`
- `label`: `backgroundColor`
- `preferredSymbolConfiguration`: `pointSize`
- `refreshControl`: `attributedTitle`
- `segue`: `inheritsFrom`
- `switch`: `on`, `showsMenuAsPrimaryAction`
- `textView`: `textColor`, `layoutManager`, `text`
- `view`: `contentMode`
- `viewController`: `interactionActivityTrackingBaseName`

## For contributors

After a change of the compiler: `python3 fl-ibtool/tests/pages.py FL-IBTOOL --write`, then `python3 fl-ibtool/tests/coverage.py FL-IBTOOL`. Look at what changes in `fl-ibtool/tests/pages/gaps.tsv`: a new line there is a step back.
