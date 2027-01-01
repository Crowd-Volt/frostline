// expect: fail: '@Animatable' macro has no effect; it can only attach to types with animatable properties.
import SwiftUI
@Animatable struct Empty { let a: Double }
