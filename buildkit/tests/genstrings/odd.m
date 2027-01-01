// don't stop
NSLocalizedString(@"after apostrophe", @"");
// say "x
NSLocalizedString(@"after quote", @"");
// close "
NSLocalizedString(@"after close", @"");
char c = '"'; NSLocalizedString(@"after char", @"");
char d = '\''; NSLocalizedString(@"after char 2", @"");
/* a " b */ NSLocalizedString(@"after block quote", @"");
/* " */
NSString *s = @"x \" NSLocalizedString(@\"no\", @\"\")"; NSLocalizedString(@"after string", @"");
NSLocalizedString(@"nested", NSLocalizedString(@"inner", @""));
NSLocalizedString(@"three", @"a", @"b");
NSLocalizedString(@"one");
NSLocalizedString();
NSLocalizedString(nil, @"x");
NSLocalizedString(@"cond" ? @"a" : @"b", @"x");
NSLocalizedString((@"paren"), @"x");
NSLocalizedString("c string", "x");
NSLocalizedString(@"plusobjc" + @"b", @"x");
NSLocalizedString(@"nullcomment", NULL);
NSLocalizedString(@"varcomment", foo);
NSLocalizedString(@"callcomment", [self foo:@"x"]);
NSLocalizedStringFromTable(@"nil table", nil, @"x");
NSLocalizedStringFromTable(@"var table", kTable, @"x");
NSLocalizedStringFromTable(@"empty table", @"", @"x");
NSLocalizedStringFromTableInBundle(@"bundle call", nil, [NSBundle bundleWithPath:@"a,b)"], @"x");
NSLocalizedStringFromTableInBundle(@"bundle call2", @"Second", [NSBundle bundleForClass:[self class]], @"x");
NSLocalizedStringWithDefaultValue(@"var default", nil, nil, foo, @"x");
NSLocalizedStringWithDefaultValue(@"dv", nil, [a b], @"one %d %@", @"x");
CFCopyLocalizedStringFromTable(CFSTR("cft"), "Tab", "x");
CFCopyLocalizedStringFromTable(CFSTR("cft2"), CFSTR("Tab"), "x");
CFCopyLocalizedStringFromTableInBundle(CFSTR("cftb"), CFSTR("Tab"), b, "x");
CFCopyLocalizedStringWithDefaultValue(CFSTR("cfdv"), CFSTR("Tab"), b, CFSTR("v"), "x");
#define X NSLocalizedString(@"macro", @"x") \
  NSLocalizedString(@"macro2", @"x")
NSLocalizedString(@"multi"
   "line", @"x"
   @"y");
NSLocalizedString(@"\x41 \101 \U0001F600 \a \v \f \r \' \? \/ \%", @"esc");
NSLocalizedString(@"", @"empty");
NSLocalizedString(@"end /* in */ // string", @"c */ d");
NSLocalizedString(@"trailing space ", @" x ");
NSLocalizedString(@"new line comment", @"a\nb\tc");
NSLocalizedString(@"z then a", @"z"); NSLocalizedString(@"z then a", @"a");
NSLocalizedString(@"none then a", nil); NSLocalizedString(@"none then a", @"a"); NSLocalizedString(@"a then none", @"a"); NSLocalizedString(@"a then none", @"");
NSLocalizedStringWithDefaultValue(@"dv1", nil, nil, @"v", @""); NSLocalizedString(@"dv1", @"");
NSLocalizedString(@"dv2", @""); NSLocalizedStringWithDefaultValue(@"dv2", nil, nil, @"v", @"");
NSLocalizedString
(@"newline before", @"x");
#if 0
NSLocalizedString(@"if 0", @"x");
#endif
NSLocalizedString(@"last", @"x")
