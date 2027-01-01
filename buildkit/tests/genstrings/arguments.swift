NSLocalizedString("s1" ? "a" : "b", comment: "x")
NSLocalizedString(foo, comment: "x")
NSLocalizedString("s3", comment: foo("a"))
NSLocalizedString("s4", comment: foo("a", "b"))
NSLocalizedString("s5", comment: a ? "b" : "c")
NSLocalizedString("s6", bundle: a ? b : c, comment: "x")
NSLocalizedString("s7", bundle: f("a"), comment: "x")
NSLocalizedString("s8", bundle: f(x: "a", y: "b"), comment: "x")
NSLocalizedString("s9", bundle: .module, comment: "x")
NSLocalizedString("s10", value: "a" + "b", comment: "x")
NSLocalizedString("s11", value: foo("a"), comment: "x")
NSLocalizedString("s12", tableName: "T" + "U", comment: "x")
NSLocalizedString("s13", tableName: foo("T"), comment: "x")
NSLocalizedString("s14", comment: "x", foo: "y")
NSLocalizedString("s15", comment: "x \(foo("y")) z")
NSLocalizedString("s17", comment: """
  a "quoted" b
  c\
  d

  e
  """)
NSLocalizedString("s18", comment: "x"
)
NSLocalizedString(key: "s19", comment: "x")
NSLocalizedString("s20", comment: #"a "b" c"#)
NSLocalizedString(#"s21 "b" \n \#n c"#, comment: "x")
NSLocalizedString("s22", tableName: nil, value: "v")
NSLocalizedString("s23", bundle: Bundle(for: type(of: self)), comment: "x")
NSLocalizedString("s24", comment: "a", comment: "b")
func NSLocalizedString(_ key: String, comment: String) -> String { NSLocalizedString("s25", comment: "x") }
NSLocalizedString("s26", bundle: [a, b], comment: "x")
NSLocalizedString("s27", bundle: { a, b }, comment: "x")
NSLocalizedString("s28",
   // the "comment"
   comment: "x")
NSLocalizedString("s29", tableName: table, bundle: b, comment: "x")
NSLocalizedString("s30\u{1F600}\u00e9", comment: "x")
