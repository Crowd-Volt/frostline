#!/usr/bin/env bash
# smoke.sh FL-IBTOOL: storyboards, xibs and Core Data models of ours compile, and say what Xcode's ibtool says of them.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd); bin=$(realpath "${1:?usage: smoke.sh FL-IBTOOL}"); files=$here/fixtures
out=$(mktemp -d); trap 'rm -rf "$out"' EXIT
fail() { echo "fl-ibtool: $*" >&2; exit 1; }
ib=("$bin" ibtool --errors --output-format human-readable-text --module Smoke --minimum-deployment-target 15.0)
"${ib[@]}" --compilation-directory "$out" "$files/Smoke.storyboard" >/dev/null
"${ib[@]}" --compile "$out/Smoke.nib" "$files/Smoke.xib" >/dev/null
"$bin" momc --iphonesimulator-deployment-target 15.0 --module Smoke "$files/Smoke.xcdatamodeld" "$out/" 2>/dev/null
for nib in "$out/Smoke.nib" "$out"/Smoke.storyboardc/*.nib; do [ "$(head -c 10 "$nib")" = NIBArchive ] || fail "$nib is not a nib archive"; done
for key in UISegmentedControlSelectedSegmentTintColor UIClearButtonMode UIMinimumTintColor UIMaximumTintColor; do
  grep -aq "$key" "$out/Smoke.nib" || fail "Smoke.nib has no $key (patches 0004 and 0005)"
done
# A green that sRGB cannot hold, as ibtool of Xcode 27.3 writes it; a system colour's light value beside its name; the traits as a number, 0.
for text in '-0.512 1.02 -0.311' secondarySystemBackgroundColor '0.949 0.949 0.969' UIAccessibilityTraits; do
  grep -aq -- "$text" "$out/Smoke.nib" || fail "Smoke.nib has no $text (patch 0007)"
done
for key in NSFirstLineHeadIndent NSLineSpacing; do grep -aq "$key" "$out/Smoke.nib" || fail "Smoke.nib has no $key (patch 0008)"; done
grep -aq UITableHeaderView "$out/Smoke.nib" || fail "Smoke.nib has a table without its search bar (patch 0010)"
# The bar is as wide as its table, 393, so its centre is (196.5, 22), two doubles. A value is the number of its key with the high bit set, a 0 for "one byte", and the byte: 2 is "not translucent".
LC_ALL=C grep -aqP '\x07\x00{5}\x90h@\x00{6}6@' "$out/Smoke.nib" || fail "the search bar is not at its own place (patch 0010)"
python3 -I - "$out/Smoke.nib" <<'END' || fail "the search bar is translucent (patch 0010)"
import struct, sys
data, keys = open(sys.argv[1], 'rb').read(), []
number, at = struct.unpack_from('<2I', data, 26)
for _ in range(number):
    keys.append(data[at + 1:at + (data[at] & 127) + 1])
    at += len(keys[-1]) + 1
key = keys.index(b'UISearchBarTranslucence')
sys.exit((bytes([key | 128]) if key < 128 else bytes([key & 127, key >> 7 | 128])) + b'\0\2' not in data[at:])
END
! grep -aq NSHeadIndent "$out/Smoke.nib" || fail "Smoke.nib has an indent that nobody asked for"
for file in Smoke.storyboardc/Info.plist Smoke.momd/Smoke.mom Smoke.momd/VersionInfo.plist; do [ -f "$out/$file" ] || fail "$file was not written"; done
# A nib and a class are named after what the document says. What is no file name is refused, and what an earlier build made stays (patch 0006).
no_file_name() { ! said=$("$@" 2>&1) && [[ $said == *'invalid output file name'* ]] || fail "a name that is none was taken: $said"; }
page=$(<"$files/Smoke.storyboard") model=$(<"$files/Smoke.xcdatamodeld/Smoke.xcdatamodel/contents"); mkdir "$out/Names.xcdatamodel"
for name in 'a/b' 'a\b'; do
  printf '%s\n' "${page//vw1-aa-001/"$name"}" > "$out/Names.storyboard"
  no_file_name "${ib[@]}" --compile "$out/Smoke.storyboardc" "$out/Names.storyboard"
  [ -f "$out/Smoke.storyboardc/Info.plist" ] || fail "a storyboard that was refused took the one before it away"
  printf '%s\n' "${model//'representedClassName="Track"'/"representedClassName=\"$name\""}" > "$out/Names.xcdatamodel/contents"
  no_file_name "$bin" momc --action generate --module Smoke "$out/Names.xcdatamodel" "$out/classes"
done
# Models with rare words, and the hashes by which Core Data finds the model that a store was written with, beside what Xcode wrote (patch 0041).
python3 -I "$here/models.py" "$bin" >&2 || fail "a model or a mapping model is another one than Xcode's (patches 0041 and 0042)"
# A mapping model that is broken, or that leads nowhere, is refused with words, and what is not known is told (patch 0042).
for change in 's/>CustomerToAddress</>Nowhere</ there.is.no.mapping.with.the.name.Nowhere' 's/"binary">YnBs/"binary">YnBz/ it.is.no.binary.property.list' 's/>fullName</>nothing</ the.new.entity.has.no.such.property'; do
  rm -rf "$out/Bad.xcmappingmodel"; mkdir "$out/Bad.xcmappingmodel"; sed "${change% *}" "$here/models/Shop.xcmappingmodel/xcmapping.xml" > "$out/Bad.xcmappingmodel/xcmapping.xml"
  ! said=$("$bin" mapc "$out/Bad.xcmappingmodel" "$out/Bad.cdm" 2>&1) && grep -q "${change##* }" <<< "$said" || fail "a mapping model that says nothing is taken, or refused without a reason: $said (patch 0042)"
done
sed 's/"mappingtypename"/"newword"/' "$here/models/Shop.xcmappingmodel/xcmapping.xml" > "$out/Bad.xcmappingmodel/xcmapping.xml"
said=$("$bin" mapc "$out/Bad.xcmappingmodel" "$out/Bad.cdm" 2>&1) && [[ $said == *'warning: the setting newword of a XDDEVENTITYMAPPING is not known here'* ]] || fail "a setting of a mapping model is lost without a word: $said (patch 0042)"
# What a model says with predicates and expressions (patch 0011): each one read back out of the compiled file, beside what it has to be.
"$bin" momc --module Smoke "$files/Shelf.xcdatamodel" "$out/Shelf.mom" || fail "a model with fetch requests does not compile (patch 0011)"
python3 -I "$here/model.py" "$out/Shelf.mom" | diff "$files/Shelf.txt" - >&2 || fail "a model says something else than its source (patch 0011)"
# What Xcode refuses is refused here too, and the words say where.
refused() {   # WORDS SED-LINE: the model, changed, does not compile, and WORDS stand in the error
  rm -rf "$out/Bad.xcdatamodel"; mkdir "$out/Bad.xcdatamodel"; sed "$2" "$files/Shelf.xcdatamodel/contents" > "$out/Bad.xcdatamodel/contents"
  ! said=$("$bin" momc --module Smoke "$out/Bad.xcdatamodel" "$out/Bad.mom" 2>&1) || fail "a model compiles that Xcode refuses: $1 (patch 0011)"
  [[ $said == *"$1"* ]] || fail "\"$1\" is missing in: $said (patch 0011)"
}
refused "the fetch request template byTitle: the predicate" 's/pages BETWEEN/pages BETWEN/'
refused "The fetch request template full is for the entity Shed" 's/name="full" entity="Shelf"/name="full" entity="Shed"/'
refused "Shelf.count must have a derivation expression" 's/ derivationExpression="books.@count"//'
refused "The configuration Cloud holds the entity Shed" 's,^</model>,<configuration name="Cloud"><memberEntity name="Shed"/></configuration></model>,'
# Pages of older projects (patches 0012 to 0014) and a page of buttons, each value read back out of the archive. Older.txt and OlderWindow.txt hold what ibtool of Xcode 27.3
# writes for these files. In the two Oldest and in Inside (pages in pages) the sizes, the places and the colours are as it makes them in smaller files, in
# Buttons.txt what a button's configuration says is as UIKit of iOS 26.5 archives it and reads it; the rest of these is ours.
# metaFont, contentMode="TopLeft", userComments, a text in base64, the segue "push", an object beside the page; a main window with tabs in one xib.
page() { python3 -I "$here/nib.py" "$2" | diff "$files/$1.txt" - >&2 || fail "$1 says something else than its list (patches 0012 to 0015)"; }
said=$("${ib[@]}" --warnings --compile "$out/Older.storyboardc" "$files/Older.storyboard" 2>&1) || fail "Older.storyboard does not compile: $said"
said+=$("${ib[@]}" --warnings --compile "$out/OlderWindow.nib" "$files/OlderWindow.xib" 2>&1) || fail "OlderWindow.xib does not compile: $said"
said+=$("${ib[@]}" --warnings --compile "$out/Oldest.storyboardc" "$files/Oldest.storyboard" 2>&1) || fail "Oldest.storyboard does not compile: $said"
said+=$("${ib[@]}" --warnings --compile "$out/OldestPage.nib" "$files/OldestPage.xib" 2>&1) || fail "OldestPage.xib does not compile: $said"
said+=$("${ib[@]}" --warnings --compile "$out/Inside.storyboardc" "$files/Inside.storyboard" 2>&1) || fail "Inside.storyboard does not compile: $said"
said+=$("${ib[@]}" --warnings --compile "$out/Buttons.storyboardc" "$files/Buttons.storyboard" 2>&1) || fail "Buttons.storyboard does not compile: $said"
[ -z "$said" ] || fail "a page of words that are all known brings a warning: $said"
page Older "$out/Older.storyboardc"; page OlderWindow "$out/OlderWindow.nib"; page Oldest "$out/Oldest.storyboardc"; page OldestPage "$out/OldestPage.nib"; page Inside "$out/Inside.storyboardc"; page Buttons "$out/Buttons.storyboardc"
# A word that nobody knows does not stop a build, and it is named; one that Xcode passes over too is not.
sed -e 's/<imageView [^>]*>/&<variation key="heightClass=compact" sparkle="1"\/><color key="tintColor" cocoaTouchSystemColor="sparklingColor"\/>/' -e 's/<imageView /<imageView glimmer="YES" animating="YES" /' -e 's/contentMode="TopLeft"/contentMode="sideways"/' -e 's/kind="push"/kind="hop"/' "$files/Older.storyboard" > "$out/Odd.storyboard"
said=$("${ib[@]}" --warnings --compile "$out/Odd.storyboardc" "$out/Odd.storyboard" 2>&1) || fail "a word that nobody knows stops the build: $said (patch 0012)"
for text in 'glimmer="YES" of <imageView> ima-ge-one is not known here and was left out' 'contentMode="sideways" of <imageView> ima-ge-one is no word known here, so the default counts' 'kind="hop" of <segue> seg-ue-001 is no word known here, so it is a push' 'sparkle="1" of <variation key="heightClass=compact"> in <imageView> ima-ge-one is not known here and was left out' \
  'cocoaTouchSystemColor="sparklingColor" of <color key="tintColor"> in <imageView> ima-ge-one is no color known here, so the default counts'; do
  [[ $said == *"warning: $text"* ]] || fail "\"$text\" is missing in: $said (patch 0012)"
done
[ "$(grep -c 'warning: ' <<< "$said")" = 5 ] || fail "not five warnings: $said (patches 0012 and 0014)"
# A warning says where the word stands: a thing without an id by what it is in, and the scene; in a cell too, which is compiled from a copy.
[ "$(grep -c 'warning: .*, in the scene ListController' <<< "$said")" = 5 ] || fail "a warning does not say its scene: $said (patch 0022)"
sed 's/<fontDescription key="fontDescription" /&glimmer="YES" /' "$files/Cells.storyboard" > "$out/OddCells.storyboard"
said=$("${ib[@]}" --warnings --compile "$out/OddCells.storyboardc" "$out/OddCells.storyboard" 2>&1) || fail "a word that nobody knows in a cell stops the build: $said"
[[ $said == *'warning: glimmer="YES" of <fontDescription key="fontDescription"> in <label> cel-lb-001 is not known here and was left out, in the scene '* ]] || fail "a word in a cell is not told with its place: $said (patch 0022)"
# What nearly every file of an older project holds brings no warning at all: segues, bars, cells, traits and notes in Common.storyboard, thirty kinds of view in
# CommonViews.xib, an old grid in Grid.storyboard. A page that nothing opens is one line, not one for each of its words.
for page in Common.storyboard CommonViews.xib Grid.storyboard; do
  said=$("${ib[@]}" --warnings --compile "$out/$page.out" "$files/$page" 2>&1) || fail "$page does not compile: $said (patches 0012 to 0017)"
  [ -z "$said" ] || fail "$page brings a warning: $said (patches 0012 to 0017)"
done
sed '/destination="ins-vc-001"/d' "$files/Inside.storyboard" > "$out/Alone.storyboard"
said=$("${ib[@]}" --warnings --compile "$out/Alone.storyboardc" "$out/Alone.storyboard" 2>&1) || fail "Alone.storyboard does not compile: $said"
[[ $(grep -c 'warning: ' <<< "$said") = 1 && $said == *"<viewController> ins-vc-001 is left out: no segue leads to it and it has no storyboard identifier"* ]] ||
  fail "a page that nothing opens is not told in one line: $said (patch 0013)"
# A document of Xcode 4 has the size of a phone of today for an app of iOS 17 too, and one that was drawn lying has a page that lies.
"${ib[@]}" --minimum-deployment-target 17.0 --compile "$out/Oldest17.storyboardc" "$files/Oldest.storyboard" >&2 || fail "Oldest.storyboard does not compile for iOS 17"
page Oldest "$out/Oldest17.storyboardc"
sed 's/orientation="portrait"/orientation="landscape"/' "$files/Inside.storyboard" > "$out/Lying.storyboard"
"${ib[@]}" --compile "$out/Lying.storyboardc" "$out/Lying.storyboard" >&2 || fail "a storyboard that was drawn lying does not compile (patch 0014)"
said=$(python3 -I "$here/nib.py" "$out/Lying.storyboardc"); [[ $said == *"UIBounds=(0 0 667 375)"* ]] || fail "a page that was drawn lying stands (patch 0014)"
# A segue that opens a popover, and a note for translators on something that is no view.
note='<attributedString key="userComments"><fragment content="no name"\/><\/attributedString>'
sed -e 's/kind="modal"/kind="popoverPresentation"/' -e "s/<navigationItem [^>]*>/&$note/" "$files/Common.storyboard" > "$out/Popover.storyboard"
said=$("${ib[@]}" --warnings --compile "$out/Popover.storyboardc" "$out/Popover.storyboard" 2>&1) || fail "a segue to a popover does not compile: $said (patch 0013)"
[ -z "$said" ] || fail "a segue to a popover or a note for translators brings a warning: $said (patches 0012 and 0013)"
grep -aqr UIStoryboardPopoverPresentationSegueTemplate "$out/Popover.storyboardc" || fail "a segue to a popover is another one (patch 0013)"
# An outlet to a constraint that is not in the app is no error and no news: one that is removed at build time, and any without Auto Layout. One to nothing is told.
wide() {   # SED-LINE: OldestPage.xib with an outlet to a constraint of its label, changed by the line; what is said about it
  sed -e 's/<outlet property="name"/<outlet property="breadth" destination="9" id="10"\/>&/' -e 's/id="5">/&<constraints><constraint firstAttribute="width" constant="280" id="9"\/><\/constraints>/' -e "$1" "$files/OldestPage.xib" > "$out/Wide.xib"
  "${ib[@]}" --warnings --compile "$out/Wide.nib" "$out/Wide.xib" 2>&1 || fail "a page with an outlet does not compile: $1 (patch 0016)"
}
wide 's/a/a/' | diff /dev/null - >&2 || fail "an outlet to a constraint is told (patch 0016)"
grep -aq NSLayoutConstraint "$out/Wide.nib" && grep -aq breadth "$out/Wide.nib" || fail "the outlet to a constraint is not in the page (patch 0016)"
for gone in 's/constant="280"/& placeholder="YES"/' 's/propertyAccessControl="none"/& useAutolayout="NO"/'; do
  wide "$gone" | diff /dev/null - >&2 || fail "an outlet to a constraint that is not in the app is told: $gone (patch 0016)"
  ! grep -aq breadth "$out/Wide.nib" || fail "an outlet leads to a constraint that is not in the app: $gone (patch 0016)"
done
[[ $(wide 's/destination="9"/destination="99"/') == *"warning: the outlet breadth leads to 99, which is not in the app, so it is nil when the app runs"* ]] || fail "an outlet to nothing is not told (patch 0016)"
# A byte order mark before the text.
{ printf '\357\273\277'; cat "$files/OldestPage.xib"; } > "$out/Marked.xib"
"${ib[@]}" --compile "$out/Marked.nib" "$out/Marked.xib" >&2 || fail "a file that begins with a byte order mark does not compile (patch 0017)"
cmp "$out/Marked.nib" "$out/OldestPage.nib" >&2 || fail "a byte order mark changes the page (patch 0017)"
# The accessibility settings of a cell and of what is in it stand in the page of the cell: a UI test finds a row by them.
said=$("${ib[@]}" --warnings --compile "$out/Cells.storyboardc" "$files/Cells.storyboard" 2>&1) || fail "Cells.storyboard does not compile: $said"
[ -z "$said" ] || fail "Cells.storyboard brings a warning: $said"
said=$(python3 -I "$here/nib.py" "$out/Cells.storyboardc")
for text in "UIAccessibileObject=UILabel, UIAccessibilityIdentifier='row-title', UIAccessibilityLabel='The title of the row'" \
  "UIAccessibileObject=UICollectionViewCell, UIAccessibilityHint='Opens the tile', UIAccessibilityIdentifier='tile', UIAccessibilityLabel='A tile', UIAccessibilityTraits=NSNumber(NS.intval=1), UIAccessibilityValue='closed', UIIsAccessibilityElement=NSNumber(NS.intval=1)"; do
  [[ $said == *"$text"* ]] || fail "a cell of a storyboard has lost what a test finds it by: $text (patch 0018)"
done
# A view that is left out for some screens takes the constraints that lead to it along, and brings them back: UIKit stops an app whose page has a constraint to a view
# that is not there. LeftOut.storyboard has one for wide screens, with four constraints beside it and one of its own, and one in a stack, which arranges what is there.
said=$("${ib[@]}" --warnings --compile "$out/LeftOut.storyboardc" "$files/LeftOut.storyboard" 2>&1) || fail "LeftOut.storyboard does not compile: $said"
[ -z "$said" ] || fail "LeftOut.storyboard brings a warning: $said"
python3 -I "$here/left_out.py" "$out/LeftOut.storyboardc" | diff "$files/LeftOut.txt" - >&2 || fail "a view that is left out has left something behind (patch 0019)"
# Three words that were taken for nothing: the system's distance in a stack view, the smallest number there is; an estimated size of a grid's own; the style of a
# vibrancy, which stands beside the blur's.
said=$("${ib[@]}" --warnings --compile "$out/Spacing.nib" "$files/Spacing.xib" 2>&1) || fail "Spacing.xib does not compile: $said"
[ -z "$said" ] || fail "Spacing.xib brings a warning: $said"
LC_ALL=C grep -aqP '\x07\x00{6}\x10\x38' "$out/Spacing.nib" || fail "a stack view has lost its standard spacing (patch 0020)"
said=$(python3 -I "$here/nib.py" "$out/Spacing.nib")
for text in "NS.sizeval='{120.5, 80}'" "UIKeyPath='estimatedItemSize'" \
  "UIVibrancyEffect: UIVibrancyEffectBlurAutomaticStyle=4, UIVibrancyEffectBlurMaterialStyle=8, UIVibrancyEffectBlurStyle=1, UIVibrancyEffectVibrancyStyle=2"; do
  [[ $said == *"$text"* ]] || fail "a word that was taken for nothing is not in the page: $text (patch 0020)"
done
# What changes in a cell with the size class stands in the page of the cell: a font and a constant of a row, and in a grid cell of the older form, where the document has
# the constraints on the cell, a view and its constraint that come on a wide screen and a constraint that goes on a low one.
said=$("${ib[@]}" --warnings --compile "$out/CellSizes.storyboardc" "$files/CellSizes.storyboard" 2>&1) || fail "CellSizes.storyboard does not compile: $said"
[ -z "$said" ] || fail "CellSizes.storyboard brings a warning: $said"
python3 -I "$here/sizes.py" "$out/CellSizes.storyboardc" | diff "$files/CellSizes.txt" - >&2 || fail "a cell has lost what changes in it with the size class (patch 0021)"
# App Intents: the description of the intents of examples/tiles and some more, what is left out of it and what is refused.
python3 -I "$here/intents.py" "$bin" >&2 || fail "App Intents are described in another way than by Xcode"
# A page that is translated: a button has a name for the title of each state, which Xcode's list of the page's texts has too, and a short text of a text view is one
# object with its rich copy. A colour well's title is not translated.
mkdir -p "$out/Base.lproj"; cp "$files/Words.storyboard" "$out/Base.lproj/"
said=$("${ib[@]}" --warnings --compile "$out/Base.lproj/Words.storyboardc" "$out/Base.lproj/Words.storyboard" 2>&1) || fail "Words.storyboard does not compile: $said"
[ -z "$said" ] || fail "Words.storyboard brings a warning: $said"
said=$(python3 -I "$here/nib.py" "$out/Base.lproj/Words.storyboardc")
for text in "'Send' 'wor-bt-001.normalTitle'" "'Let go' 'wor-bt-001.highlightedTitle'" "'Sending' 'wor-bt-001.disabledTitle'" "'Sent' 'wor-bt-001.selectedTitle'" "'Press' 'wor-bt-001.focusedTitle'" \
  "NSAttributedString: .*NSString='Hello' 'Hello' 'wor-tx-001.text'" "NSAttributedString: .*NSString='A letter with more words'$"; do
  grep -q "$text" <<< "$said" || fail "a text of a translated page is not found by its translation: $text (patch 0027)"
done
! grep -q "wor-cw-001.title" <<< "$said" || fail "the title of a colour well is translated (patch 0027)"
# What stands beside a page: a tap opens the next page and has a button as its delegate; a button asks the First Responder, one an object of the app, one the
# controller. Beside.txt has what leads to what. The outlet to a view of the other scene is the one thing that cannot be.
said=$("${ib[@]}" --warnings --compile "$out/Beside.storyboardc" "$files/Beside.storyboard" 2>&1) || fail "Beside.storyboard does not compile: $said"
[[ $(grep -c 'warning: ' <<< "$said") = 1 && $said == *'warning: the outlet other leads to nxt-vw-001, which is in another scene, so it is nil when the app runs, in the scene bes-vc-001'* ]] ||
  fail "an outlet to another scene is not told as that: $said (patch 0023)"
python3 -I "$here/leads.py" "$out/Beside.storyboardc" | diff "$files/Beside.txt" - >&2 || fail "something beside a page leads to another thing than the document says (patch 0023)"
# A cell that no code can ask for is left out and told. A header that is a cell counts as one of the table's cells, but beside others it is the header.
sed 's/ reuseIdentifier="Row"//' "$files/Cells.storyboard" > "$out/Nameless.storyboard"
said=$("${ib[@]}" --warnings --compile "$out/Nameless.storyboardc" "$out/Nameless.storyboard" 2>&1) || fail "a cell without a reuse identifier stops the build: $said (patch 0024)"
[[ $(grep -c 'warning: ' <<< "$said") = 1 && $said == *'warning: <tableViewCell> cel-ce-001 has no reuse identifier, so no code can ask for it and it is left out, in the scene '* ]] ||
  fail "a cell that is left out is not told: $said (patch 0024)"
! grep -aqr row-title "$out/Nameless.storyboardc" || fail "a cell that no code can ask for is in the app (patch 0024)"
box='<rect key="frame" x="0.0" y="0.0" width="393" height="44"\/><autoresizingMask key="autoresizingMask"\/>'
head="<tableViewCell key=\"tableHeaderView\" contentMode=\"scaleToFill\" id=\"cel-hd-001\">$box<tableViewCellContentView key=\"contentView\" contentMode=\"center\" id=\"cel-hc-001\">$box<\/tableViewCellContentView><\/tableViewCell>"
sed "0,/<prototypes>/s//$head&/" "$files/Cells.storyboard" > "$out/Headed.storyboard"
said=$("${ib[@]}" --warnings --compile "$out/Headed.storyboardc" "$out/Headed.storyboard" 2>&1) || fail "a cell as the header of a table stops the build: $said (patch 0024)"
[ -z "$said" ] && grep -aqr UITableHeaderView "$out/Headed.storyboardc" || fail "a table with cells has lost its header: $said (patch 0024)"
# Colours that the document only names: the tint of a filled button, the text of a Mac, two of older documents. The button is as red as the system's red.
said=$("${ib[@]}" --warnings --compile "$out/Named.storyboardc" "$files/Named.storyboard" 2>&1) || fail "a colour of the system stops the build: $said (patch 0025)"
[ -z "$said" ] || fail "a colour of the system brings a warning: $said (patch 0025)"
said=$(python3 -I "$here/nib.py" "$out/Named.storyboardc")
for text in 'UIBackgroundConfiguration: .*backgroundColor=UIColor([^)]*UIBlue=0.235, .*UIGreen=0.220, .*UIRed=1.000)' "UILabel: .*UITextColor=UIColor([^)]*UISystemColorName='darkTextColor'" \
  "UIView: .*UIBackgroundColor=UIColor([^)]*UIBlue=0.741, .*UISystemColorName='underPageBackgroundColor')"; do
  grep -q "$text" <<< "$said" || fail "a colour that the document only names looks different: $text (patch 0025)"
done
sed 's/systemColor="underPageBackgroundColor"/name="Sea"/' "$files/Named.storyboard" > "$out/Sea.storyboard"
said=$("${ib[@]}" --warnings --compile "$out/Sea.storyboardc" "$out/Sea.storyboard" 2>&1) || fail "a background that only the asset catalog has stops the build: $said (patch 0025)"
[[ $said == *'warning: the document does not say how the color Sea of <color key="backgroundColor"> in <view key="view"> nam-vw-001 looks, so the app needs it in its asset catalog'* ]] ||
  fail "a colour that the document does not describe is not told: $said (patch 0025)"
# Rare parts: a plain control that opens a page, a gesture of the app's own and one at the edge of the screen, a blur with nothing in it, a bar's item beside the page,
# a page for looking around, and a page that a method of the app makes.
said=$("${ib[@]}" --warnings --compile "$out/Rare.storyboardc" "$files/Rare.storyboard" 2>&1) || fail "a rare part of a page stops the build: $said (patch 0026)"
[ -z "$said" ] || fail "Rare.storyboard brings a warning: $said (patch 0026)"
{ python3 -I "$here/leads.py" "$out/Rare.storyboardc"; python3 -I "$here/nib.py" "$out/Rare.storyboardc" | grep -E '^(MKLook|UINavigationItem|UIScreenEdge|UIVisualEffect|UIClassSwapper: (UIChild|.*Scribble))'; } |
  diff "$files/Rare.txt" - >&2 || fail "a rare part of a page is another one (patch 0026)"
# What makes a class of the app: the build names the module; when it does not, the document does.
"$bin" ibtool --errors --minimum-deployment-target 15.0 --compile "$out/Module.storyboardc" "$files/Beside.storyboard" >/dev/null || fail "Beside.storyboard does not compile without a module"
grep -aqr _TtC5Smoke6Helper "$out/Module.storyboardc" || fail "a class of the app has lost its module (patch 0026)"
# Words of controls that were taken as they stand, or for another default than Xcode's: Controls.storyboard has a password that is corrected, a spinner without a style and
# one that is hidden, more progress than all and less than nothing, a page and a segment that are not there, wheels that are too low, and a table as the page of a
# controller with layout guides. By hand: a document that names no plug-in has buttons of 17 points.
said=$("${ib[@]}" --warnings --compile "$out/Controls.storyboardc" "$files/Controls.storyboard" 2>&1) || fail "Controls.storyboard does not compile: $said"
[ -z "$said" ] || fail "Controls.storyboard brings a warning: $said"
said=$(python3 -I "$here/nib.py" "$out/Controls.storyboardc")
for text in 'UITextField: .*UIAutocorrectionType=1, .*UISecureTextEntry=True' "UIActivityIndicatorView: UIActivityIndicatorViewStyle=0, UIActivityIndicatorViewStyle-Modern=0, .*UIViewContentHuggingPriority='{250, 250}'" \
  'UIProgressView: .*UIBounds=(0 0 200 4), UICenter=(120 222), .*UIProgress=1.000' 'UIPageControl: .*UICurrentPage=2,' 'UISegmentedControl: .*UISelectedSegmentIndex=-1,' \
  'UIDatePicker: .*UIBounds=(0 0 320 216), UICenter=(180 448), UICountDownDuration=300.000,' "UISwitch: .*UIViewContentHuggingPriority='{250, 250}'" 'UITableView: .*UIEstimatedRowHeight=2.000' 'UIButton: .*UIFontPointSize=15.000'; do
  grep -q "$text" <<< "$said" || fail "a control has another value than Xcode gives it: $text (patch 0028)"
done
for text in 'UIActivityIndicatorView: .*UIHidden' 'UIProgressView: .*UIProgress=-' 'UISlider: .*UIValue'; do
  ! grep -q "$text" <<< "$said" || fail "a control has a value that Xcode leaves out: $text (patch 0028)"
done
[ "$(awk '/^== / { page = $2 } /^_UILayoutGuide:/ { print page }' <<< "$said" | sort | uniq -c | tr -s ' ')" = " 2 con-vc-001-view-con-vw-001.nib" ] ||
  fail "a page without a safe area has no old layout guides, or a table as the page of a controller has some (patches 0028 and 0036)"
sed '/<dependencies>/,/<\/dependencies>/d' "$files/Controls.storyboard" > "$out/ByHand.storyboard"
"${ib[@]}" --compile "$out/ByHand.storyboardc" "$out/ByHand.storyboard" >/dev/null || fail "a storyboard without dependencies does not compile"
grep -q 'UIButton: .*UIFontPointSize=17.000' <<< "$(python3 -I "$here/nib.py" "$out/ByHand.storyboardc")" || fail "a button of a document that names no plug-in has another font than Xcode gives it (patch 0028)"
# How letters look: the colour of a text view stands in the rich copy of its text too, the weights of the system's font in rich text are the document's, and a button with
# a configuration comes back to a font of 16 points when a size class has given it another one.
said=$("${ib[@]}" --warnings --compile "$out/Letters.storyboardc" "$files/Letters.storyboard" 2>&1) || fail "Letters.storyboard does not compile: $said"
[ -z "$said" ] || fail "Letters.storyboard brings a warning: $said"
said=$(python3 -I "$here/nib.py" "$out/Letters.storyboardc")
for text in "NSAttributedString: NSAttributes=NSDictionary{'NSColor': UIColor([^{]*UISystemColorName='labelColor'.*'Dear reader'" "NSMutableAttributedString: .*UIFontName='.SFUI-Light'" \
  "NSMutableAttributedString: .*UIFontName='.SFUI-Bold'" "NSMutableAttributedString: .*UIFontName='.AppleSystemUIFontMonospaced-Regular'" "NSMutableAttributedString: .*UIFontName='.SFUI-Regular'" \
  '_UIAttributeTraitStorageRecord: .*UIFontPointSize=16.000'; do
  grep -q "$text" <<< "$said" || fail "a text looks different from Xcode's: $text (patch 0029)"
done
# Classes of the app's own for a bar button, a tab item, a navigation item and a constraint: UIKit makes the named class, with the runtime attributes of the document.
said=$("${ib[@]}" --warnings --compile "$out/Own.storyboardc" "$files/Own.storyboard" 2>&1) || fail "Own.storyboard does not compile: $said"
[ -z "$said" ] || fail "Own.storyboard brings a warning: $said"
said=$(python3 -I "$here/nib.py" "$out/Own.storyboardc")
for text in "UIClassName='_TtC5Smoke6Button'.*UIOriginalClassName='UIBarButtonItem'" "UIClassName='Tab'.*UIOriginalClassName='UITabBarItem'" \
  "UIClassName='_TtC5Smoke4Item'.*UIOriginalClassName='UINavigationItem'" "NSConstant=70.*UIClassName='_TtC5Smoke5Ruler'.*UIOriginalClassName='NSLayoutConstraint'" \
  "UINibKeyValuePair: .*UIValue='calm'" "UINibKeyValuePair: .*UIValue='tall'"; do
  grep -q "$text" <<< "$said" || fail "a class of the app's own is missing: $text (patch 0030)"
done
# A cell with a content configuration shows its texts in a list content view: margins, second font, colours and the line under the cell follow the style.
said=$("${ib[@]}" --warnings --compile "$out/RowTexts.storyboardc" "$files/RowTexts.storyboard" 2>&1) || fail "RowTexts.storyboard does not compile: $said"
[ -z "$said" ] || fail "RowTexts.storyboard brings a warning: $said"
said=$(python3 -I "$here/nib.py" "$out/RowTexts.storyboardc")
for text in "UIListContentTextProperties: .*text='Bread'" "UIListContentTextProperties: .*text='Warm'" "UIListContentConfiguration: .*defaultStyle=2,.*prefersSideBySideTextAndSecondaryText=True, .*textToSecondaryTextHorizontalPadding=9.500" \
  "UIListContentConfiguration: .*defaultStyle=5,.*directionalLayoutMargins='{17, 8, 6, 8}'" "UIListContentTextProperties: .*text='Shelf', .*transform=1" "UIListContentTextProperties: .*minimumScaleFactor=0.900, .*text='Door'" \
  "UITableViewCell: .*UIContentConfigurationIdentifier='UIListContentConfiguration'" '_UITableViewCellSeparatorView: .*UIBounds=(0 0 377 1)' '_UITableViewCellSeparatorView: .*UIBounds=(0 0 371 1)' \
  'UITableView: .*UICellLayoutMarginsFollowReadableWidth=True.*UIUsingCustomLayoutMargins=True'; do
  grep -q "$text" <<< "$said" || fail "a cell with a configuration has no $text (patch 0031)"
done
# The menu of a button and of a bar button, with its commands. In a storyboard a command names its action, in a xib a connection does.
for one in "Choices.storyboard --compile $out/Choices.storyboardc" "Choices.xib --compile $out/Choices.nib"; do
  read -r page how where <<< "$one"
  said=$("${ib[@]}" --warnings "$how" "$where" "$files/$page" 2>&1) || fail "$page does not compile: $said"
  [ -z "$said" ] || fail "$page brings a warning: $said"
  said=$(python3 -I "$here/nib.py" "$where")
  texts=("UIButton: .*UIButtonMenu=UIMenu" "UIMenu: .*children=NSMutableArray(UICommand, UICommand, UIMenu), .*identifier='page', options=0, .*title='Page'" "UIMenu: .*identifier='com.apple.ib.menu.dynamic.cho-m2-001', options=33, " \
    "UICommand: .*action='.unimplementedUICommandAction-cho-c2-001', .*title='Plain'" "UICommand: .*action='', .*propertyList='large', states=1, title='Large'" "UICommand: .*attributes=NSNumber(NS.intval=6), .*title='Gone'")
  if [ "$page" = Choices.xib ]; then texts+=("UICommand: .*action='', .*propertyList='copy', title='Copy'" "UIRuntimeEventConnection: UIDestination=UIProxyObject, UILabel='copyAll:', UISource=UICommand")
  else texts+=("UICommand: .*action='copyAll:', .*propertyList='copy', title='Copy'" "UIBarButtonItem: UIBarButtonMenu=UIMenu"); fi
  for text in "${texts[@]}"; do grep -q "$text" <<< "$said" || fail "a menu of $page has no $text (patch 0032)"; done
done
# What belongs to bars: groups of buttons in the middle, the look of a toolbar, the tab that is open at first, and pictures of an item that say themselves where they are from.
said=$("${ib[@]}" --warnings --compile "$out/Toolbars.storyboardc" "$files/Toolbars.storyboard" 2>&1) || fail "Toolbars.storyboard does not compile: $said"
[ -z "$said" ] || fail "Toolbars.storyboard brings a warning: $said"
said=$(python3 -I "$here/nib.py" "$out/Toolbars.storyboardc")
for text in "UIBarButtonItemGroup: UIBarButtonItems=NSArray(UIBarButtonItem, UIBarButtonItem), UICustomizationDisposition=3, UICustomizationIdentifier='group', UIRepresentativeItem=UIBarButtonItem" \
  'UIToolbar: .*UIToolbarScrollEdgeAppearance=UIToolbarAppearance, UIToolbarStandardAppearance=UIToolbarAppearance' 'UITabBar: .*UISelectedItem=UITabBarItem' '_UIBarItemLargeContentSizeImageInsetsCodingKey=(9 10 11 12)' \
  "UIImageNibPlaceholder: .*UIResourceName='star', .*UISystemSymbolResourceName='star'"; do
  grep -q "$text" <<< "$said" || fail "a bar has no $text (patch 0033)"
done
# A document that does not say colorMatched has its colours in the numbers of the old Generic RGB: others are brought there, a named one twice. No number of a colour is outside 0 to 1,
# and Adobe RGB is cut to what Display P3 holds.
for one in "OldHues 0.604 0.0902 0.235|0.527 0.0163 0.18|0.425 0.425 0.425|0.35 0.35 0.35" "WideHues 1 0 0.5|-0.501 0.997 -0.237"; do
  said=$("${ib[@]}" --warnings --compile "$out/${one%% *}.nib" "$files/${one%% *}.xib" 2>&1) || fail "${one%% *}.xib does not compile: $said"
  [ -z "$said" ] || fail "${one%% *}.xib brings a warning: $said"
  IFS='|' read -ra texts <<< "${one#* }"
  for text in "${texts[@]}"; do LC_ALL=C grep -aqF -- "$text" "$out/${one%% *}.nib" || fail "${one%% *}.xib has no color $text (patch 0034)"; done
  ! grep -aq UIDynamicCatalogName "$out/${one%% *}.nib" || fail "${one%% *}.xib looks for a color by its name (patch 0034)"
done
# Words that stand in few documents: a button's own background, controls that are not enabled, a tool tip, a text that may shrink, and a cell that does not say how it looks when it is chosen.
said=$("${ib[@]}" --warnings --compile "$out/OddWords.storyboardc" "$files/OddWords.storyboard" 2>&1) || fail "OddWords.storyboard does not compile: $said"
[ -z "$said" ] || fail "OddWords.storyboard brings a warning: $said"
said=$(python3 -I "$here/nib.py" "$out/OddWords.storyboardc")
for text in 'UIBackgroundConfiguration: .*cornerRadius=3.000, .*hasCustomized-cornerRadius=True, .*strokeOutset=1.500, .*strokeWidth=2.000' 'UIBackgroundConfiguration: .*cornerRadius=25.000, ' 'UIButtonConfiguration: .*UIButtonConfigurationShowsActivityIndicator=True' \
  'UIColorWell: .*UIDisabled=True' 'UISearchBar: .*UISearchBarDisabled=True' 'UIPasteControlConfigurationCornerStyle=4, .*UIPasteControlConfigurationDisplayMode=2' "UISegmentedControl: .*UIToolTip='Pick'" 'UILabel: .*UILineBreakStrategy=2, .*UIMinimumScaleFactor=0.500'; do
  grep -q "$text" <<< "$said" || fail "a word of OddWords.storyboard is not in the app: $text (patch 0035)"
done
"${ib[@]}" --compile "$out/PlainCell.nib" "$files/PlainCell.xib" >&2 || fail "PlainCell.xib does not compile (patch 0035)"
said=$(python3 -I "$here/nib.py" "$out/PlainCell.nib"); grep -q 'UITableViewCell: .*UISelectionStyle=1' <<< "$said" || fail "a cell that names no selection style is not blue when it is chosen, as it is in Xcode's page (patch 0035)"
# Many rare settings at once: every value beside the one that Xcode wrote, and what still differs is counted in pages/gaps.tsv.
python3 "$here/pages.py" "$bin" >&2 || fail "the pages in tests/pages do not come out as pages/gaps.tsv says"
