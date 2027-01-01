// expect: fail: A transient property - note - cannot be used in an Unique Constraint
import SwiftData
@available(iOS 18, *) @Model final class Item {
    #Unique<Item>([\.note])
    var name = ""
    @Transient var note = ""
    init() {}
}
