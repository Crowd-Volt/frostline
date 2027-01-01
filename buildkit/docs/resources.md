# Storyboards, Core Data, Metal, Core ML, SceneKit and intents

`buildkit/examples/pages` is an app with storyboards and a Core Data model. `buildkit/examples/tiles` has every other kind of file on this page;
`python3 make-files.py` in its folder writes its models and pictures first.

## Storyboards, xibs and Core Data

They are compiled on this machine and need no phone, also those that an older Xcode saved. Only an xib in the format of Xcode 4 has to be opened once in
a newer Xcode first; the build says so.

A word in a storyboard or xib that these tools do not know does not stop the build. The build names it, the view it stands on and the scene, and the view gets the
default there. So the app starts, and that one view can look different from Xcode's. These are left out in this way today:

- the menu of a button or of a bar button item
- the content configuration of a list cell
- some words for the look of a navigation bar or tab bar (`navigationBarAppearance`, `tabBarAppearance`); the fonts and colours of its title are read
- exact colours for print: such a colour comes out close to Xcode's

An outlet that leads to nothing in the file does not stop the build either. The build names it, and it is nil when the app runs.

A view or controller of a kind that is not known stops the build, because its page could not open.

In a Core Data model, a predicate with `FETCH()` or with a `CAST` of a text to a number stops the build.

## Metal

`.metal` files of an app, a framework or a package are compiled by the compiler that a phone here uses when an app brings its shaders as text: vertex,
fragment and kernel functions, structures, templates and names of their own.

A function that it cannot make is left out of the library, and every build ends with its name and the reason. An app that has such a function builds
and starts, and does not find it when it asks for it. These are left out today:

- effects for SwiftUI (`[[stitchable]]`) and kernels for Core Image
- `bfloat`, ray tracing, mesh shaders
- functions that use a rarer part of the language: atomic numbers in threadgroup memory, quad groups, textures in an argument buffer
- functions that keep 16-bit numbers in memory in a form that is not read yet; of a template only the instances over such a type

`half` is computed with 32 bits and not rounded to 16, so the last digits of such numbers can differ from an iPhone's.

## PDFs and SVGs in an asset catalog

The build makes a picture of each at every scale, as Xcode does, with the same size. What can look different:

- Text in an SVG is drawn in a font of this machine. The build names such a file; text that was turned into outlines looks as in Xcode.
- Colours for print (CMYK) in a PDF are a little different from those of Xcode.
- An SVG that cannot be read has no picture in the app. The build names it, with the reason.

## Texture atlases of SpriteKit

A folder `Coins.atlas` with `.png` and `.jpg` pictures becomes `Coins.atlasc` in the app, as in Xcode: a few large pictures for each scale and device, and a
list with the place of each small one. `SKTextureAtlas(named: "Coins")` finds them by their names.

- The pictures lie at other places in the large ones than from Xcode. An app does not see this, because it reads the places from the list.
- The large pictures are always PNG files. With another `TEXTURE_ATLAS_FORMAT` the build says so and goes on.
- A picture that changed is in the next build, also when the same file was written again. Xcode does not notice that.
- A picture that is larger than `TEXTURE_ATLAS_MAXIMUM_SIZE` without its empty edges stops the build, with its name.

## Core ML and SceneKit

`.mlmodel` and `.mlpackage` get their classes, and `.scnassets`, `.scn` and `.dae` become what SceneKit reads. Such files can only be converted by iOS
itself. The build starts a phone of its own for that, without a window, which ends ten minutes after its last work. So **Frostline has to be installed
on the machine that builds**. What was converted is kept: a build in which no such file changed starts no phone.

SceneKit's shader caches (`.scncache`) stop the build.

## App Intents and intent definitions

The build writes what Siri and Shortcuts read about the app's actions, entities, queries and phrases, and those of its static libraries. What is
written in a form that these tools do not know yet is left out, and the build ends with its name. A mistake that stops Xcode, such as two actions with
one name, stops the build here too, with the place in the code.

The classes of an `.intentdefinition` work inside the app. Whether Siri offers such an intent is not known, because only Xcode can write the number
that Siri looks for.
