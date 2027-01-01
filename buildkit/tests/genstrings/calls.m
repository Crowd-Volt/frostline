#import <Foundation/Foundation.h>
void f(void) {
  NSLocalizedString(@"Hello", @"A greeting");
  NSLocalizedString(@"Hello", @"Another comment");
  NSLocalizedString(@"Hello", @"A greeting");
  NSLocalizedString(@"No comment", nil);
  NSLocalizedString(@"Empty comment", @"");
  NSLocalizedString(@"%@ of %d", @"format");
  NSLocalizedString(@"%1$@ of %2$d", @"with places");
  NSLocalizedString(@"One %@", @"one only");
  NSLocalizedString(@"100%% of %@ and %@", @"percent");
  NSLocalizedString(@"Quote \"x\" \\ back", @"with \"quotes\"");
  NSLocalizedString(@"New\nline\ttab", @"escapes");
  NSLocalizedString(@"Joined " @"text", @"two " @"parts");
  NSLocalizedString(@"é ü 日本", @"not ascii");
  NSLocalizedString(@"\u00e9 u", @"escape u");
  // NSLocalizedString(@"In a comment", @"c");
  /* NSLocalizedString(@"In a block comment", @"c"); */
  NSString *s = @"NSLocalizedString(@\"In a string\", @\"c\")";
  NSLocalizedStringFromTable(@"T key", @"Other", @"table");
  NSLocalizedStringFromTableInBundle(@"B key", @"Other", nil, @"bundle");
  NSLocalizedStringWithDefaultValue(@"D key", nil, nil, @"Default value %@ %@", @"default");
  NSLocalizedStringWithDefaultValue(@"D2 key", @"Other", nil, @"Default", @"default 2");
  CFCopyLocalizedString(CFSTR("CF key"), "cf comment");
  NSLocalizedString(s, @"variable");
  NSLocalizedString(@"after variable", @"x");
  NSLocalizedString ( @"spaces" , @"y" );
  NSLocalizedString(
     @"lines",
     @"z");
  MyString(@"mine", @"m");
  NSLocalizedString(@"%lu files %ld %f %.2f %s", @"types");
  NSLocalizedString(@"%@", @"only");
  NSLocalizedString(@"abc %", @"lone");
  NSLocalizedString(@"b", @"order b"); NSLocalizedString(@"a", @"order a"); NSLocalizedString(@"_x", @"order _"); NSLocalizedString(@"10", @""); NSLocalizedString(@"9", @"");
}
