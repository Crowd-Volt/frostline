NSLocalizedString(@"t", @"2");
NSLocalizedStringFromTable(@"t", @"A", @"b");
NSLocalizedStringFromTable(@"t", @"B", @"b");
NSLocalizedStringWithDefaultValue(@"t", @"B", x, @"1", @"c");
NSLocalizedStringWithDefaultValue(@"t", @"B", x, @"%d %d", @"c");
Text(@"mine", @"1");
TextFromTable(@"mine", @"A", @"%@ and %@");
TextWithDefaultValue(@"value", nil, nil, @"%@ and %@", @"1");
