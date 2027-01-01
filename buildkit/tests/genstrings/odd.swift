// don't stop
NSLocalizedString("after apostrophe", comment: "")
// say "x
NSLocalizedString("after quote", comment: "")
// close "
NSLocalizedString("after close", comment: "")
let s = "a \(NSLocalizedString("inside", comment: "i")) b"
let m = """
 a " b NSLocalizedString("in multi", comment: "")
 """
NSLocalizedString("after multi", comment: "")
NSLocalizedString("indented", comment: """
    a
      b
    """)
NSLocalizedString(
    """
    key1
      key2 \
    key3
    """, comment: "x")
NSLocalizedString("no label", "x")
NSLocalizedString("no comment")
NSLocalizedString("vt", tableName: table, comment: "x")
NSLocalizedString("vv", value: value, comment: "x")
NSLocalizedString("vc", comment: comment)
NSLocalizedString("nn", tableName: nil, bundle: Bundle.module, value: "", comment: "x")
NSLocalizedString("v2", tableName: "Tab", bundle: Bundle.module, value: "a %@ b %@", comment: "x")
NSLocalizedString("q\"q", comment: "it's \"x\"")
NSLocalizedString("esc \n \t \r \0 \' \\", comment: "")
NSLocalizedString("tern" , comment: a ? "b" : "c")
NSLocalizedString (  "space" , comment : "x" )
String(format: NSLocalizedString("%d x", comment: ""), 1)
NSLocalizedString("\(x) %@ %@", comment: "")
#"NSLocalizedString("in raw", comment: "")"#
NSLocalizedString("after raw", comment: "")
CFCopyLocalizedString("cf" as CFString, "x")
NSLocalizedString("last", comment: "x")
