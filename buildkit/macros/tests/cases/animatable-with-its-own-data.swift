// expect: pass
import SwiftUI
@Animatable struct Ring: Shape {
    var a: Double
    var animatableData: Double { get { a } set { a = newValue } }
    func path(in rect: CGRect) -> Path { Path(rect) }
}
