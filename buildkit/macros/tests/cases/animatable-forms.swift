// expect: pass
// flags: -package-name P
import SwiftUI
@Animatable struct Lazy {
    var a: Double
    lazy var later: Double = 1
}
@Animatable package struct Shared { package var a: Double }
