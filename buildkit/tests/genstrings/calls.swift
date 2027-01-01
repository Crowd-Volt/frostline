import Foundation
let a = NSLocalizedString("Swift key", comment: "swift comment")
let b = NSLocalizedString("Swift table", tableName: "Other", comment: "in table")
let c = NSLocalizedString("Swift value", tableName: nil, bundle: .main, value: "the value", comment: "v")
let c2 = NSLocalizedString("Swift value 2", value: "the value 2", comment: "v2")
let d = NSLocalizedString("Hello", comment: "swift greeting")
let e = NSLocalizedString("Interp \(a) x", comment: "i")
let g = NSLocalizedString("""
Multi
line
""", comment: "ml")
let h = String(localized: "Loc", comment: "loc")
let i = NSLocalizedString("emoji 😀 \u{e9}", comment: "")
let j = NSLocalizedString("no comment label", comment: "")
let k = NSLocalizedString(a, comment: "var")
let l = NSLocalizedString("fmt %@ and %@", comment: "f")
