// expect: pass
import SwiftUI
import TipKit

struct AddTip: Tip {
    @Parameter static var signedIn: Bool = false
    static let opened = Event(id: "opened")
    var title: Text { Text("Add one") }
    var rules: [Rule] {
        #Rule(Self.$signedIn) { $0 == true }
        #Rule(Self.opened) { $0.donations.count >= 3 }
    }
}
