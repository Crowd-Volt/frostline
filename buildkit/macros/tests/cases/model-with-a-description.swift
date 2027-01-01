// expect: fail: A stored property cannot be named 'description'
import SwiftData
@Model final class Item { var description = ""; init() {} }
