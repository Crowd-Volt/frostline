// expect: pass
import SwiftUI
struct V_Previews: PreviewProvider {
    @State static var height: CGFloat = .zero
    static var previews: some View { Text("\(height)") }
}
