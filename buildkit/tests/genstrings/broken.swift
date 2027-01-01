// Not Swift, but a call in a comment or in unfinished code can look like this.
NSLocalizedString(""" """, comment: "a space")
NSLocalizedString("""""", comment: "nothing")
NSLocalizedString("""one line""", comment: "text")
NSLocalizedString("value", value: """ """, comment: "a space")
NSLocalizedString("empty value", value: """""", comment: "nothing")
NSLocalizedString("empty comment", comment: """""")
NSLocalizedString("empty table", tableName: """""", comment: "nothing")
NSLocalizedString("after", comment: "still here")
