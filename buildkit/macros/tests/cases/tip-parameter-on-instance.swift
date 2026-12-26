// expect: fail: @Parameter on an instance property is not implemented
import SwiftUI
import TipKit

struct AddTip: Tip {
    @Parameter var signedIn: Bool = false
    var title: Text { Text("Add one") }
}
