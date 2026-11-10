# indium-patches

`git am` onto `darlinghq/indium` `15e3a7b` in order; `../build.sh` builds the layer from that tree.

| patch | lab id | what |
|---|---|---|
| 0001 | L3-0240 | Iridium: load a library without its untranslatable functions |
| 0002 | L3-0241 | Iridium: half stage I/O widened to float |
| 0003 | L3-0242 | Iridium: buffer structs renamed with a numeric suffix |
| 0004 | L3-0243 | Iridium: inline calls to functions defined in the module |
| 0005 | L3-0244 | Iridium: Metal function constants |
| 0006 | L3-0245 | Indium: `Library::newFunction(name, constants)` |
| 0007 | L3-0250 | Indium: primitive restart for strip draws |
| 0008 | L3-0251 | Indium: `Texture::hostMapping` for linear shared textures (+ test `host-mapping`) |
| 0009 | L3-0254 | Indium: `pollEvents` waits on one semaphore, not wait-any (lavapipe's wait-any is a busy poll) |

The upstream-form copies (subjects in upstream's style, one directory per PR) are in `../upstream/`.
