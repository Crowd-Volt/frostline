# Translator reductions

MEASURED: these own source reductions are kept outside the strict positive-fixture glob in regression.py. They are not counted as successful translations. Their forwarding/value checks still run in test_integer_gather.py and test_texture_extensions.py.

MEASURED on the unchanged canon 4.34 checker: integer-gather.metal emits air.gather_texture_2d.v4i32, which it leaves out as an unsupported function call. depth-array-gather.metal and depth-cube-gather.metal emit the corresponding array/cube gather calls, also unhandled. depth-cube-read.metal exposes the decoder's unsupported cube-face fetch shape; its SPIR-V does not validate. These need runtime coverage, not a guessed comparison signature or a silent fallback to another texture dimension.

MEASURED: all cube/array sample_compare and gather_compare attempts are compiler refusals by name, tested separately. This folder does not make them available.
