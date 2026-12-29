# Metal, Core ML, SceneKit and intents

`buildkit/examples/tiles` is an app with every kind of file on this page; `python3 make-files.py` in its folder writes its models and pictures first.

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

## Core ML and SceneKit

`.mlmodel` and `.mlpackage` get their classes, and `.scnassets`, `.scn` and `.dae` become what SceneKit reads. Such files can only be converted by iOS
itself. The build starts a phone of its own for that, without a window, which ends ten minutes after its last work. So **Frostline has to be installed
on the machine that builds**. What was converted is kept: a build in which no such file changed starts no phone.

SceneKit's shader caches (`.scncache`) stop the build.

## App Intents and intent definitions

The build writes what Siri and Shortcuts read about the app's actions, entities, queries and phrases. What is written in a form that these tools do
not know yet is left out, and the build ends with its name.

The classes of an `.intentdefinition` work inside the app. Whether Siri offers such an intent is not known, because only Xcode can write the number
that Siri looks for.
