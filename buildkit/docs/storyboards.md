# Storyboards and xibs: what comes out as on a Mac

<!-- Written by fl-ibtool/tests/coverage.py. Do not edit it: a test fails when it is not what the program writes. -->

`fl-ibtool` compiles storyboards and xibs on Linux. This page counts how near it comes to `ibtool` of Xcode 27.2.

**How it is counted.** We keep 71 storyboards and xibs that hold many rare settings, and the values that `ibtool` wrote for them. Each setting in them is taken out, or given another value, and the page is compiled again. The result shows what the setting does in our file, and whether Xcode has the same there.

|                        | settings | as Xcode | another value | left out, told | no effect, not told |
|------------------------|---------:|---------:|--------------:|---------------:|--------------------:|
| Size classes           |       36 |       12 |             0 |             24 |                   0 |
| Gestures               |       29 |       19 |             3 |              2 |                   5 |
| Bars and their buttons |      148 |      141 |             0 |              0 |                   7 |
| Tables and collections |      138 |      129 |             2 |              1 |                   6 |
| Screens and segues     |       73 |       62 |             3 |              7 |                   1 |
| Menus                  |       15 |       15 |             0 |              0 |                   0 |
| Texts and fonts        |       60 |       44 |             5 |              7 |                   4 |
| Colours and pictures   |       50 |       38 |             7 |              4 |                   1 |
| Places and constraints |       45 |       32 |             5 |              1 |                   7 |
| Controls               |      348 |      300 |             9 |             25 |                  14 |
| Other views and things |      239 |      197 |             6 |             23 |                  13 |
| **All**                |     1181 |      989 |            40 |             94 |                  58 |

- **as Xcode**: the setting brings our file nearer to the one of Xcode.
- **another value**: it is written, with a value that Xcode does not have.
- **left out, told**: it is not written, and a warning names it.
- **no effect, not told**: nothing is written, and no warning says so. Some of these Xcode passes over too. The others are faults of ours.

Settings that are in none of these pages are not counted.

**Whole files.** The pages were compiled 145 times, for iOS 17 and iOS 16.4. One wrong value is enough to leave the first group.

|                                                  | outputs |
|--------------------------------------------------|--------:|
| every value as in Xcode                          |      17 |
| everything there, a value or an order is another |      31 |
| something of Xcode is missing                    |      97 |
| refused                                          |       0 |

The pages are a hard test, not a picture of usual apps. Nothing here says how a page looks on a phone.

## Another value than Xcode

- `attributes`: `NSColor`
- `button`: `tintColor`
- `buttonConfiguration`: `preferredSymbolConfigurationForImage`, `style`
- `color`: `cocoaTouchSystemColor`, `colorSpace`, `xcode11CocoaTouchSystemColor`
- `constraint`: `multiplier`
- `directionalEdgeInsets`: `bottom`, `leading`, `top`, `trailing`
- `fontDescription`: `name`
- `imageView`: `autoresizingMask`, `preferredSymbolConfiguration`, `translatesAutoresizingMaskIntoConstraints`
- `integer`: `value`
- `label`: `attributedText`, `textColor`, `usesAttributedText`
- `mtkView`: `clearStencil`
- `mutableString`: `base64-UTF8`
- `outlet`: `property`
- `pongPressGestureRecognizer`: `minimumPressDuration`
- `preferredSymbolConfiguration`: `pointSize`
- `progressView`: `verticalHuggingPriority`
- `refreshControl`: `tintColor`
- `segue`: `popoverArrowDirection`, `animates`
- `splitViewController`: `preferredDisplayMode`
- `state`: `titleColor`
- `string`: `base64-UTF8`
- `swipeGestureRecognizer`: `direction`
- `tableView`: `backgroundColor`
- `tableViewController`: `clearsSelectionOnViewWillAppear`
- `tapGestureRecognizer`: `numberOfTapsRequired`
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
- `buttonConfiguration`: `attributedSubtitle`, `attributedTitle`
- `collectionReusableView`: `autoresizingMask`
- `collectionView`: `dataMode`, `translatesAutoresizingMaskIntoConstraints`
- `collectionViewCell`: `autoresizingMask`
- `control`: `toolTip`
- `datePicker`: `contentHorizontalAlignment`
- `eventButtonMask`: `primary`, `secondary`
- `fontDescription`: `family`
- `frame`: `height`, `maxX`, `maxY`, `minX`, `minY`, `width`
- `glkView`: `autoresizingMask`
- `mapView`: `autoresizingMask`
- `mtkView`: `autoresizingMask`
- `navigationBar`: `translatesAutoresizingMaskIntoConstraints`
- `navigationBarAppearance`: `buttonAppearance`
- `nil`: `name`
- `paragraphStyle`: `tighteningFactorForTruncation`
- `preferredSymbolConfiguration`: `configurationType`
- `pressTypeMask`: `playPause`, `select`, `upArrow`
- `refreshControl`: `contentHorizontalAlignment`, `contentVerticalAlignment`
- `sceneKitView`: `autoresizingMask`
- `searchBar`: `searchResultsButtonSelected`, `selectedScopeButtonIndex`
- `segmentedControl`: `alpha`, `segmentControlStyle`
- `segue`: `customModule`
- `skView`: `autoresizingMask`
- `slider`: `contentHorizontalAlignment`, `contentVerticalAlignment`
- `switch`: `toolTip`
- `tabBarAppearance`: `stackedLayoutAppearance`
- `tableView`: `dataMode`, `translatesAutoresizingMaskIntoConstraints`
- `textField`: `attributedText`
- `toolbarAppearance`: `buttonAppearance`
- `url`: `string`
- `view`: `simulatedStatusBarMetrics`
- `viewLayoutGuide`: `followsUndockedKeyboard`
- `webView`: `autoresizingMask`
- `wkWebView`: `autoresizingMask`
- `wkWebViewConfiguration`: `dataDetectorTypes`

## Left out, with a warning

- `activityIndicatorView`: `heightClass=compact`
- `attributes`: `NSStrokeColor`
- `backgroundConfiguration`: `imageContentMode`
- `blurEffect`: `style`
- `colorWell`: `widthClass=regular`
- `constraint`: `userInterfaceIdiom=mac`
- `control`: `enabled`, `selected`
- `dataDetectorTypes`: `address`, `flightNumber`, `phoneNumber`
- `font`: `metaFont`
- `fontDescription`: `weight`
- `hybridMapConfiguration`: `showsTraffic`
- `imagePickerController`: `allowsImageEditing`
- `imageReference`: `variableValue`
- `imageView`: `heightClass=compact`, `image`
- `label`: `backgroundColor`, `displayGamut=P3-userInterfaceIdiom=mac`, `displayGamut=P3`, `displayGamut=sRGB`, `heightClass=compact-userInterfaceStyle=dark`, `heightClass=regular-widthClass=regular-userInterfaceIdiom=mac`, `heightClass=regular-widthClass=regular`, `userInterfaceIdiom=mac`, `userInterfaceStyle=dark`, `userInterfaceStyle=light`, `widthClass=regular-userInterfaceIdiom=mac`
- `mapView`: `preferredConfiguration`
- `mtkView`: `clearColor`
- `pageControl`: `heightClass=compact`
- `paragraphStyle`: `alignment`
- `progressView`: `heightClass=compact`
- `real`: `value`
- `refreshControl`: `attributedTitle`
- `sceneKitView`: `wantsMultisampling`
- `segmentedControl`: `heightClass=compact`
- `segue`: `inheritsFrom`
- `skView`: `allowsTransparency`, `asynchronous`, `ignoresSiblingOrder`, `paused`, `preferredFramesPerSecond`, `sceneName`, `shouldCullNonVisibleNodes`
- `slider`: `heightClass=compact`
- `splitViewController`: `maximumSupplementaryColumnWidth`, `minimumSupplementaryColumnWidth`, `preferredSupplementaryColumnWidthFraction`, `primaryEdge`
- `stackView`: `widthClass=regular-heightClass=regular`
- `standardMapConfiguration`: `emphasisStyle`, `showsTraffic`
- `switch`: `heightClass=compact`, `on`, `showsMenuAsPrimaryAction`
- `tableView`: `heightClass=compact`
- `tapGestureRecognizer`: `allowedPressTypes`, `buttonMaskRequired`
- `textView`: `textColor`, `layoutManager`, `text`
- `variation`: `color`, `currentPageIndicatorTintColor`, `directionalLayoutMargins`, `layoutMargins`, `maximumTrackTintColor`, `minimumTrackTintColor`, `onTintColor`, `pageIndicatorTintColor`, `progressTintColor`, `sectionIndexColor`, `selectedColor`, `selectedSegmentTintColor`, `separatorColor`, `shadowColor`, `thumbTintColor`, `trackTintColor`, `baselineRelativeArrangement`, `catalog`, `highlightedImage`, `insetsLayoutMarginsFromSafeArea`, `layoutMarginsFollowReadableWidth`, `preservesSuperviewLayoutMargins`, `spacing`, `spacingType`
- `view`: `frameInset`, `heightClass=compact`, `userInterfaceIdiom=mac`, `userInterfaceStyle=dark`, `widthClass=compact`, `contentMode`
- `viewController`: `interactionActivityTrackingBaseName`

## For contributors

After a change of the compiler: `python3 fl-ibtool/tests/pages.py FL-IBTOOL --write`, then `python3 fl-ibtool/tests/coverage.py FL-IBTOOL`. Look at what changes in `fl-ibtool/tests/pages/gaps.tsv`: a new line there is a step back.
