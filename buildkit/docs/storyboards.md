# Storyboards and xibs: what comes out as on a Mac

<!-- Written by fl-ibtool/tests/coverage.py. Do not edit it: a test fails when it is not what the program writes. -->

`fl-ibtool` compiles storyboards and xibs on Linux. This page counts how near it comes to `ibtool` of Xcode 27.2.

**How it is counted.** We keep 71 storyboards and xibs that hold many rare settings, and the values that `ibtool` wrote for them. Each setting in them is taken out, or given another value, and the page is compiled again. The result shows what the setting does in our file, and whether Xcode has the same there.

|                        | settings | as Xcode | another value | left out, told | no effect, not told |
|------------------------|---------:|---------:|--------------:|---------------:|--------------------:|
| Size classes           |       36 |       12 |             0 |             24 |                   0 |
| Gestures               |       29 |       29 |             0 |              0 |                   0 |
| Bars and their buttons |      148 |      143 |             0 |              0 |                   5 |
| Tables and collections |      138 |      132 |             1 |              1 |                   4 |
| Screens and segues     |       73 |       71 |             0 |              2 |                   0 |
| Menus                  |       15 |       15 |             0 |              0 |                   0 |
| Texts and fonts        |       60 |       49 |             4 |              4 |                   3 |
| Colours and pictures   |       50 |       41 |             5 |              4 |                   0 |
| Places and constraints |       45 |       32 |             5 |              1 |                   7 |
| Controls               |      348 |      304 |             8 |             25 |                  11 |
| Other views and things |      239 |      199 |             6 |             22 |                  12 |
| **All**                |     1181 |     1027 |            29 |             83 |                  42 |

- **as Xcode**: the setting brings our file nearer to the one of Xcode.
- **another value**: it is written, with a value that Xcode does not have.
- **left out, told**: it is not written, and a warning names it.
- **no effect, not told**: nothing is written, and no warning says so. Some of these Xcode passes over too. The others are faults of ours.

Settings that are in none of these pages are not counted.

**Whole files.** The pages were compiled 145 times, for iOS 17 and iOS 16.4. One wrong value is enough to leave the first group.

|                                                  | outputs |
|--------------------------------------------------|--------:|
| every value as in Xcode                          |      25 |
| everything there, a value or an order is another |      40 |
| something of Xcode is missing                    |      80 |
| refused                                          |       0 |

The pages are a hard test, not a picture of usual apps. Nothing here says how a page looks on a phone.

## Another value than Xcode

- `attributes`: `NSColor`
- `button`: `tintColor`
- `buttonConfiguration`: `style`
- `color`: `cocoaTouchSystemColor`, `colorSpace`, `xcode11CocoaTouchSystemColor`
- `constraint`: `multiplier`
- `directionalEdgeInsets`: `bottom`, `leading`, `top`, `trailing`
- `imageView`: `autoresizingMask`, `translatesAutoresizingMaskIntoConstraints`
- `integer`: `value`
- `label`: `attributedText`, `textColor`, `usesAttributedText`
- `mtkView`: `clearStencil`
- `mutableString`: `base64-UTF8`
- `outlet`: `property`
- `progressView`: `verticalHuggingPriority`
- `refreshControl`: `tintColor`
- `state`: `titleColor`
- `string`: `base64-UTF8`
- `tableView`: `backgroundColor`
- `userDefinedRuntimeAttribute`: `value`
- `view`: `contentStretch`, `layoutMargins`
- `webView`: `dataDetectorTypes`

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
- `frame`: `height`, `maxX`, `maxY`, `minX`, `minY`, `width`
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
- `slider`: `contentHorizontalAlignment`, `contentVerticalAlignment`
- `switch`: `toolTip`
- `tabBarAppearance`: `stackedLayoutAppearance`
- `tableView`: `dataMode`
- `toolbarAppearance`: `buttonAppearance`
- `url`: `string`
- `view`: `simulatedStatusBarMetrics`
- `viewLayoutGuide`: `followsUndockedKeyboard`
- `webView`: `autoresizingMask`
- `wkWebView`: `autoresizingMask`
- `wkWebViewConfiguration`: `dataDetectorTypes`

## Left out, with a warning

- `activityIndicatorView`: `heightClass=compact`
- `backgroundConfiguration`: `imageContentMode`
- `blurEffect`: `style`
- `colorWell`: `widthClass=regular`
- `constraint`: `userInterfaceIdiom=mac`
- `control`: `enabled`, `selected`
- `dataDetectorTypes`: `address`, `flightNumber`, `phoneNumber`
- `fontDescription`: `name`
- `hybridMapConfiguration`: `showsTraffic`
- `imageView`: `heightClass=compact`, `preferredSymbolConfiguration`
- `label`: `backgroundColor`, `displayGamut=P3-userInterfaceIdiom=mac`, `displayGamut=P3`, `displayGamut=sRGB`, `heightClass=compact-userInterfaceStyle=dark`, `heightClass=regular-widthClass=regular-userInterfaceIdiom=mac`, `heightClass=regular-widthClass=regular`, `userInterfaceIdiom=mac`, `userInterfaceStyle=dark`, `userInterfaceStyle=light`, `widthClass=regular-userInterfaceIdiom=mac`
- `mapView`: `preferredConfiguration`
- `mtkView`: `clearColor`
- `pageControl`: `heightClass=compact`
- `preferredSymbolConfiguration`: `pointSize`
- `progressView`: `heightClass=compact`
- `refreshControl`: `attributedTitle`
- `sceneKitView`: `wantsMultisampling`
- `segmentedControl`: `heightClass=compact`
- `segue`: `inheritsFrom`
- `skView`: `allowsTransparency`, `asynchronous`, `ignoresSiblingOrder`, `paused`, `preferredFramesPerSecond`, `sceneName`, `shouldCullNonVisibleNodes`
- `slider`: `heightClass=compact`
- `stackView`: `widthClass=regular-heightClass=regular`
- `standardMapConfiguration`: `emphasisStyle`, `showsTraffic`
- `switch`: `heightClass=compact`, `on`, `showsMenuAsPrimaryAction`
- `tableView`: `heightClass=compact`
- `textView`: `textColor`, `layoutManager`, `text`
- `variation`: `color`, `currentPageIndicatorTintColor`, `directionalLayoutMargins`, `layoutMargins`, `maximumTrackTintColor`, `minimumTrackTintColor`, `onTintColor`, `pageIndicatorTintColor`, `progressTintColor`, `sectionIndexColor`, `selectedColor`, `selectedSegmentTintColor`, `separatorColor`, `shadowColor`, `thumbTintColor`, `trackTintColor`, `baselineRelativeArrangement`, `catalog`, `highlightedImage`, `insetsLayoutMarginsFromSafeArea`, `layoutMarginsFollowReadableWidth`, `preservesSuperviewLayoutMargins`, `spacing`, `spacingType`
- `view`: `frameInset`, `heightClass=compact`, `userInterfaceIdiom=mac`, `userInterfaceStyle=dark`, `widthClass=compact`, `contentMode`
- `viewController`: `interactionActivityTrackingBaseName`

## For contributors

After a change of the compiler: `python3 fl-ibtool/tests/pages.py FL-IBTOOL --write`, then `python3 fl-ibtool/tests/coverage.py FL-IBTOOL`. Look at what changes in `fl-ibtool/tests/pages/gaps.tsv`: a new line there is a step back.
