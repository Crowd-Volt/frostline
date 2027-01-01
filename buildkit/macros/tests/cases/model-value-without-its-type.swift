// expect: fail: A default value requires a fully qualified domain named value
import Foundation
import SwiftData
@Model final class Item { var made: Date = .now; init() {} }
