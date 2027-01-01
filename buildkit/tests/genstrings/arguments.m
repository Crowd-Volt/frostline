NSLocalizedString(@"k1" ? @"a" : @"b", @"x");
NSLocalizedString(@"k2" @"a" foo @"b", @"x");
NSLocalizedString(foo @"k3", @"x");
NSLocalizedString(@"k4" foo, @"x");
NSLocalizedString(@"k5" : @"b", @"x");
NSLocalizedString(@"k6" ? @"b", @"x");
NSLocalizedString(@"k7", a ? @"b" : @"c");
NSLocalizedString(@"k8", [a b]);
NSLocalizedString(@"k9", [a b:c]);
NSLocalizedString(@"k10", f(@"x"));
NSLocalizedString(@"k11", f(a, b));
NSLocalizedString(@"k12", [a b:@"x"]);
NSLocalizedString(@"k13", foo @"x");
NSLocalizedString(@"k14", 5);
NSLocalizedString(@"k15", a.b);
NSLocalizedString(@"k16", a + @"b" + c);
NSLocalizedString(@"k17", // hello
  @"x");
NSLocalizedString(@"k18",);
NSLocalizedString(@"k19" /* a, b */, @"x");
NSLocalizedString(@"k20" // c)
  , @"x");
NSLocalizedString(foo, @"x");
NSLocalizedString([a b:@"k21"], @"x");
NSLocalizedString(foo(@"k22"), @"x");
NSLocalizedString(@("k23"), @"x");
NSLocalizedString(@"k24", @"x") NSLocalizedString(@"k25", nil)
NSLocalizedString(@"k26", @"unterminated);
NSLocalizedString(@"k27", @"x");
NSLocalizedStringWithDefaultValue(@"k28", foo, nil, @"v", @"x");
NSLocalizedStringWithDefaultValue(@"k29", nil, nil, @"v" @"w", @"x" @"y");
NSLocalizedStringWithDefaultValue(@"k30", nil, nil, nil, @"x");
NSLocalizedStringWithDefaultValue(@"k31", nil, nil, @"", @"x");
NSLocalizedStringFromTable(@"k32", @"A" @"B", @"x");
NSLocalizedStringFromTable(@"k33", foo(@"A"), @"x");
NSLocalizedStringFromTable(@"k34", NULL, @"x");
NSLocalizedStringFromTable(@"k35", @"Localizable", @"x");
NSLocalizedStringFromTableInBundle(@"k36", nil, a[1, 2], @"x");
NSLocalizedStringFromTableInBundle(@"k37", nil, {1, 2}, @"x");
NSLocalizedStringFromTableInBundle(@"k38", nil, ^{ a; b(1,2); }(), @"x");
[self NSLocalizedString(@"k39", @"x")];
_NSLocalizedString(@"k40", @"x"); $NSLocalizedString(@"k41", @"x"); 1NSLocalizedString(@"k42", @"x"); éNSLocalizedString(@"k43", @"x"); @NSLocalizedString(@"k44", @"x"); \nNSLocalizedString(@"k45", @"x"); "NSLocalizedString(@"k46", @"x");
NSLocalizedString/*c*/(@"k47", @"x");
NSLocalizedString // c
 (@"k48", @"x");
NSLocalizedStringFoo(@"k49", @"x");
NSLocalizedString(@"k50", @"x" , );
