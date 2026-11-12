# Texture writes

MEASURED: The 2D prelude forwards unsigned integer texel coordinates, the four-component value and the unsigned mip level (default zero), without rescaling or swapping coordinates. MSL sections 2.9 and 6.13.3 define these operations. Writes require write/read_write access; reading a write-only texture fails compilation.

MEASURED: AIR call names are air.write_texture_2d.v4f32 for float/half computation and air.write_texture_2d.v4i32 for int/uint. Texture argument metadata carries air.write or air.read_write as declared.

MEASURED: Validation uses the unchanged irtime.cpp checker built with Indium patches 0001–0024 from runtime PR 232, commit bb897dee4c253c265585a5a196d7d889835e004d. The fragment and four compute fixtures (float, read_write, half, uint) translate 5/5 and pass spirv-val under Vulkan 1.3. There is no expectedFailure.

MEASURED: The sealed canon 4.28 runtime does not contain that translator change. Build-time validation against the newer checker does not establish that texture-writing apps run on 4.28. Iridium currently accepts mip level zero only.
