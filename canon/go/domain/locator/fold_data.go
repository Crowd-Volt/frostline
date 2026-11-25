// Code generated from Unicode 15.0.0 normalization data. DO NOT EDIT.

package locator

// compatibilityFold applies NFKD, removes nonzero combining classes, lowercases
// and replaces non-ASCII-alphanumeric runs with a separator.
func compatibilityFold(r rune) string {
	switch r {
	case '\u0300', '\u0301', '\u0302', '\u0303', '\u0304', '\u0305', '\u0306', '\u0307', '\u0308', '\u0309',
		'\u030a', '\u030b', '\u030c', '\u030d', '\u030e', '\u030f', '\u0310', '\u0311', '\u0312', '\u0313',
		'\u0314', '\u0315', '\u0316', '\u0317', '\u0318', '\u0319', '\u031a', '\u031b', '\u031c', '\u031d',
		'\u031e', '\u031f', '\u0320', '\u0321', '\u0322', '\u0323', '\u0324', '\u0325', '\u0326', '\u0327',
		'\u0328', '\u0329', '\u032a', '\u032b', '\u032c', '\u032d', '\u032e', '\u032f', '\u0330', '\u0331',
		'\u0332', '\u0333', '\u0334', '\u0335', '\u0336', '\u0337', '\u0338', '\u0339', '\u033a', '\u033b',
		'\u033c', '\u033d', '\u033e', '\u033f', '\u0340', '\u0341', '\u0342', '\u0343', '\u0344', '\u0345',
		'\u0346', '\u0347', '\u0348', '\u0349', '\u034a', '\u034b', '\u034c', '\u034d', '\u034e', '\u0350',
		'\u0351', '\u0352', '\u0353', '\u0354', '\u0355', '\u0356', '\u0357', '\u0358', '\u0359', '\u035a',
		'\u035b', '\u035c', '\u035d', '\u035e', '\u035f', '\u0360', '\u0361', '\u0362', '\u0363', '\u0364',
		'\u0365', '\u0366', '\u0367', '\u0368', '\u0369', '\u036a', '\u036b', '\u036c', '\u036d', '\u036e',
		'\u036f', '\u0483', '\u0484', '\u0485', '\u0486', '\u0487', '\u0591', '\u0592', '\u0593', '\u0594',
		'\u0595', '\u0596', '\u0597', '\u0598', '\u0599', '\u059a', '\u059b', '\u059c', '\u059d', '\u059e',
		'\u059f', '\u05a0', '\u05a1', '\u05a2', '\u05a3', '\u05a4', '\u05a5', '\u05a6', '\u05a7', '\u05a8',
		'\u05a9', '\u05aa', '\u05ab', '\u05ac', '\u05ad', '\u05ae', '\u05af', '\u05b0', '\u05b1', '\u05b2',
		'\u05b3', '\u05b4', '\u05b5', '\u05b6', '\u05b7', '\u05b8', '\u05b9', '\u05ba', '\u05bb', '\u05bc',
		'\u05bd', '\u05bf', '\u05c1', '\u05c2', '\u05c4', '\u05c5', '\u05c7', '\u0610', '\u0611', '\u0612',
		'\u0613', '\u0614', '\u0615', '\u0616', '\u0617', '\u0618', '\u0619', '\u061a', '\u064b', '\u064c',
		'\u064d', '\u064e', '\u064f', '\u0650', '\u0651', '\u0652', '\u0653', '\u0654', '\u0655', '\u0656',
		'\u0657', '\u0658', '\u0659', '\u065a', '\u065b', '\u065c', '\u065d', '\u065e', '\u065f', '\u0670',
		'\u06d6', '\u06d7', '\u06d8', '\u06d9', '\u06da', '\u06db', '\u06dc', '\u06df', '\u06e0', '\u06e1',
		'\u06e2', '\u06e3', '\u06e4', '\u06e7', '\u06e8', '\u06ea', '\u06eb', '\u06ec', '\u06ed', '\u0711',
		'\u0730', '\u0731', '\u0732', '\u0733', '\u0734', '\u0735', '\u0736', '\u0737', '\u0738', '\u0739',
		'\u073a', '\u073b', '\u073c', '\u073d', '\u073e', '\u073f', '\u0740', '\u0741', '\u0742', '\u0743',
		'\u0744', '\u0745', '\u0746', '\u0747', '\u0748', '\u0749', '\u074a', '\u07eb', '\u07ec', '\u07ed',
		'\u07ee', '\u07ef', '\u07f0', '\u07f1', '\u07f2', '\u07f3', '\u07fd', '\u0816', '\u0817', '\u0818',
		'\u0819', '\u081b', '\u081c', '\u081d', '\u081e', '\u081f', '\u0820', '\u0821', '\u0822', '\u0823',
		'\u0825', '\u0826', '\u0827', '\u0829', '\u082a', '\u082b', '\u082c', '\u082d', '\u0859', '\u085a',
		'\u085b', '\u0898', '\u0899', '\u089a', '\u089b', '\u089c', '\u089d', '\u089e', '\u089f', '\u08ca',
		'\u08cb', '\u08cc', '\u08cd', '\u08ce', '\u08cf', '\u08d0', '\u08d1', '\u08d2', '\u08d3', '\u08d4',
		'\u08d5', '\u08d6', '\u08d7', '\u08d8', '\u08d9', '\u08da', '\u08db', '\u08dc', '\u08dd', '\u08de',
		'\u08df', '\u08e0', '\u08e1', '\u08e3', '\u08e4', '\u08e5', '\u08e6', '\u08e7', '\u08e8', '\u08e9',
		'\u08ea', '\u08eb', '\u08ec', '\u08ed', '\u08ee', '\u08ef', '\u08f0', '\u08f1', '\u08f2', '\u08f3',
		'\u08f4', '\u08f5', '\u08f6', '\u08f7', '\u08f8', '\u08f9', '\u08fa', '\u08fb', '\u08fc', '\u08fd',
		'\u08fe', '\u08ff', '\u093c', '\u094d', '\u0951', '\u0952', '\u0953', '\u0954', '\u09bc', '\u09cd',
		'\u09fe', '\u0a3c', '\u0a4d', '\u0abc', '\u0acd', '\u0b3c', '\u0b4d', '\u0bcd', '\u0c3c', '\u0c4d',
		'\u0c55', '\u0c56', '\u0cbc', '\u0ccd', '\u0d3b', '\u0d3c', '\u0d4d', '\u0dca', '\u0e38', '\u0e39',
		'\u0e3a', '\u0e48', '\u0e49', '\u0e4a', '\u0e4b', '\u0eb8', '\u0eb9', '\u0eba', '\u0ec8', '\u0ec9',
		'\u0eca', '\u0ecb', '\u0f18', '\u0f19', '\u0f35', '\u0f37', '\u0f39', '\u0f71', '\u0f72', '\u0f73',
		'\u0f74', '\u0f75', '\u0f7a', '\u0f7b', '\u0f7c', '\u0f7d', '\u0f80', '\u0f81', '\u0f82', '\u0f83',
		'\u0f84', '\u0f86', '\u0f87', '\u0fc6', '\u1037', '\u1039', '\u103a', '\u108d', '\u135d', '\u135e',
		'\u135f', '\u1714', '\u1715', '\u1734', '\u17d2', '\u17dd', '\u18a9', '\u1939', '\u193a', '\u193b',
		'\u1a17', '\u1a18', '\u1a60', '\u1a75', '\u1a76', '\u1a77', '\u1a78', '\u1a79', '\u1a7a', '\u1a7b',
		'\u1a7c', '\u1a7f', '\u1ab0', '\u1ab1', '\u1ab2', '\u1ab3', '\u1ab4', '\u1ab5', '\u1ab6', '\u1ab7',
		'\u1ab8', '\u1ab9', '\u1aba', '\u1abb', '\u1abc', '\u1abd', '\u1abf', '\u1ac0', '\u1ac1', '\u1ac2',
		'\u1ac3', '\u1ac4', '\u1ac5', '\u1ac6', '\u1ac7', '\u1ac8', '\u1ac9', '\u1aca', '\u1acb', '\u1acc',
		'\u1acd', '\u1ace', '\u1b34', '\u1b44', '\u1b6b', '\u1b6c', '\u1b6d', '\u1b6e', '\u1b6f', '\u1b70',
		'\u1b71', '\u1b72', '\u1b73', '\u1baa', '\u1bab', '\u1be6', '\u1bf2', '\u1bf3', '\u1c37', '\u1cd0',
		'\u1cd1', '\u1cd2', '\u1cd4', '\u1cd5', '\u1cd6', '\u1cd7', '\u1cd8', '\u1cd9', '\u1cda', '\u1cdb',
		'\u1cdc', '\u1cdd', '\u1cde', '\u1cdf', '\u1ce0', '\u1ce2', '\u1ce3', '\u1ce4', '\u1ce5', '\u1ce6',
		'\u1ce7', '\u1ce8', '\u1ced', '\u1cf4', '\u1cf8', '\u1cf9', '\u1dc0', '\u1dc1', '\u1dc2', '\u1dc3',
		'\u1dc4', '\u1dc5', '\u1dc6', '\u1dc7', '\u1dc8', '\u1dc9', '\u1dca', '\u1dcb', '\u1dcc', '\u1dcd',
		'\u1dce', '\u1dcf', '\u1dd0', '\u1dd1', '\u1dd2', '\u1dd3', '\u1dd4', '\u1dd5', '\u1dd6', '\u1dd7',
		'\u1dd8', '\u1dd9', '\u1dda', '\u1ddb', '\u1ddc', '\u1ddd', '\u1dde', '\u1ddf', '\u1de0', '\u1de1',
		'\u1de2', '\u1de3', '\u1de4', '\u1de5', '\u1de6', '\u1de7', '\u1de8', '\u1de9', '\u1dea', '\u1deb',
		'\u1dec', '\u1ded', '\u1dee', '\u1def', '\u1df0', '\u1df1', '\u1df2', '\u1df3', '\u1df4', '\u1df5',
		'\u1df6', '\u1df7', '\u1df8', '\u1df9', '\u1dfa', '\u1dfb', '\u1dfc', '\u1dfd', '\u1dfe', '\u1dff',
		'\u20d0', '\u20d1', '\u20d2', '\u20d3', '\u20d4', '\u20d5', '\u20d6', '\u20d7', '\u20d8', '\u20d9',
		'\u20da', '\u20db', '\u20dc', '\u20e1', '\u20e5', '\u20e6', '\u20e7', '\u20e8', '\u20e9', '\u20ea',
		'\u20eb', '\u20ec', '\u20ed', '\u20ee', '\u20ef', '\u20f0', '\u2cef', '\u2cf0', '\u2cf1', '\u2d7f',
		'\u2de0', '\u2de1', '\u2de2', '\u2de3', '\u2de4', '\u2de5', '\u2de6', '\u2de7', '\u2de8', '\u2de9',
		'\u2dea', '\u2deb', '\u2dec', '\u2ded', '\u2dee', '\u2def', '\u2df0', '\u2df1', '\u2df2', '\u2df3',
		'\u2df4', '\u2df5', '\u2df6', '\u2df7', '\u2df8', '\u2df9', '\u2dfa', '\u2dfb', '\u2dfc', '\u2dfd',
		'\u2dfe', '\u2dff', '\u302a', '\u302b', '\u302c', '\u302d', '\u302e', '\u302f', '\u3099', '\u309a',
		'\ua66f', '\ua674', '\ua675', '\ua676', '\ua677', '\ua678', '\ua679', '\ua67a', '\ua67b', '\ua67c',
		'\ua67d', '\ua69e', '\ua69f', '\ua6f0', '\ua6f1', '\ua806', '\ua82c', '\ua8c4', '\ua8e0', '\ua8e1',
		'\ua8e2', '\ua8e3', '\ua8e4', '\ua8e5', '\ua8e6', '\ua8e7', '\ua8e8', '\ua8e9', '\ua8ea', '\ua8eb',
		'\ua8ec', '\ua8ed', '\ua8ee', '\ua8ef', '\ua8f0', '\ua8f1', '\ua92b', '\ua92c', '\ua92d', '\ua953',
		'\ua9b3', '\ua9c0', '\uaab0', '\uaab2', '\uaab3', '\uaab4', '\uaab7', '\uaab8', '\uaabe', '\uaabf',
		'\uaac1', '\uaaf6', '\uabed', '\ufb1e', '\ufe20', '\ufe21', '\ufe22', '\ufe23', '\ufe24', '\ufe25',
		'\ufe26', '\ufe27', '\ufe28', '\ufe29', '\ufe2a', '\ufe2b', '\ufe2c', '\ufe2d', '\ufe2e', '\ufe2f',
		'\uff9e', '\uff9f', '\U000101fd', '\U000102e0', '\U00010376', '\U00010377', '\U00010378', '\U00010379', '\U0001037a', '\U00010a0d',
		'\U00010a0f', '\U00010a38', '\U00010a39', '\U00010a3a', '\U00010a3f', '\U00010ae5', '\U00010ae6', '\U00010d24', '\U00010d25', '\U00010d26',
		'\U00010d27', '\U00010eab', '\U00010eac', '\U00010efd', '\U00010efe', '\U00010eff', '\U00010f46', '\U00010f47', '\U00010f48', '\U00010f49',
		'\U00010f4a', '\U00010f4b', '\U00010f4c', '\U00010f4d', '\U00010f4e', '\U00010f4f', '\U00010f50', '\U00010f82', '\U00010f83', '\U00010f84',
		'\U00010f85', '\U00011046', '\U00011070', '\U0001107f', '\U000110b9', '\U000110ba', '\U00011100', '\U00011101', '\U00011102', '\U00011133',
		'\U00011134', '\U00011173', '\U000111c0', '\U000111ca', '\U00011235', '\U00011236', '\U000112e9', '\U000112ea', '\U0001133b', '\U0001133c',
		'\U0001134d', '\U00011366', '\U00011367', '\U00011368', '\U00011369', '\U0001136a', '\U0001136b', '\U0001136c', '\U00011370', '\U00011371',
		'\U00011372', '\U00011373', '\U00011374', '\U00011442', '\U00011446', '\U0001145e', '\U000114c2', '\U000114c3', '\U000115bf', '\U000115c0',
		'\U0001163f', '\U000116b6', '\U000116b7', '\U0001172b', '\U00011839', '\U0001183a', '\U0001193d', '\U0001193e', '\U00011943', '\U000119e0',
		'\U00011a34', '\U00011a47', '\U00011a99', '\U00011c3f', '\U00011d42', '\U00011d44', '\U00011d45', '\U00011d97', '\U00011f41', '\U00011f42',
		'\U00016af0', '\U00016af1', '\U00016af2', '\U00016af3', '\U00016af4', '\U00016b30', '\U00016b31', '\U00016b32', '\U00016b33', '\U00016b34',
		'\U00016b35', '\U00016b36', '\U00016ff0', '\U00016ff1', '\U0001bc9e', '\U0001d165', '\U0001d166', '\U0001d167', '\U0001d168', '\U0001d169',
		'\U0001d16d', '\U0001d16e', '\U0001d16f', '\U0001d170', '\U0001d171', '\U0001d172', '\U0001d17b', '\U0001d17c', '\U0001d17d', '\U0001d17e',
		'\U0001d17f', '\U0001d180', '\U0001d181', '\U0001d182', '\U0001d185', '\U0001d186', '\U0001d187', '\U0001d188', '\U0001d189', '\U0001d18a',
		'\U0001d18b', '\U0001d1aa', '\U0001d1ab', '\U0001d1ac', '\U0001d1ad', '\U0001d242', '\U0001d243', '\U0001d244', '\U0001e000', '\U0001e001',
		'\U0001e002', '\U0001e003', '\U0001e004', '\U0001e005', '\U0001e006', '\U0001e008', '\U0001e009', '\U0001e00a', '\U0001e00b', '\U0001e00c',
		'\U0001e00d', '\U0001e00e', '\U0001e00f', '\U0001e010', '\U0001e011', '\U0001e012', '\U0001e013', '\U0001e014', '\U0001e015', '\U0001e016',
		'\U0001e017', '\U0001e018', '\U0001e01b', '\U0001e01c', '\U0001e01d', '\U0001e01e', '\U0001e01f', '\U0001e020', '\U0001e021', '\U0001e023',
		'\U0001e024', '\U0001e026', '\U0001e027', '\U0001e028', '\U0001e029', '\U0001e02a', '\U0001e08f', '\U0001e130', '\U0001e131', '\U0001e132',
		'\U0001e133', '\U0001e134', '\U0001e135', '\U0001e136', '\U0001e2ae', '\U0001e2ec', '\U0001e2ed', '\U0001e2ee', '\U0001e2ef', '\U0001e4ec',
		'\U0001e4ed', '\U0001e4ee', '\U0001e4ef', '\U0001e8d0', '\U0001e8d1', '\U0001e8d2', '\U0001e8d3', '\U0001e8d4', '\U0001e8d5', '\U0001e8d6',
		'\U0001e944', '\U0001e945', '\U0001e946', '\U0001e947', '\U0001e948', '\U0001e949', '\U0001e94a':
		return ""
	case '\u2474':
		return " 1 "
	case '\u247d':
		return " 10 "
	case '\u247e':
		return " 11 "
	case '\u247f':
		return " 12 "
	case '\u2480':
		return " 13 "
	case '\u2481':
		return " 14 "
	case '\u2482':
		return " 15 "
	case '\u2483':
		return " 16 "
	case '\u2484':
		return " 17 "
	case '\u2485':
		return " 18 "
	case '\u2486':
		return " 19 "
	case '\u2475':
		return " 2 "
	case '\u2487':
		return " 20 "
	case '\u2476':
		return " 3 "
	case '\u2477':
		return " 4 "
	case '\u2478':
		return " 5 "
	case '\u2479':
		return " 6 "
	case '\u247a':
		return " 7 "
	case '\u247b':
		return " 8 "
	case '\u247c':
		return " 9 "
	case '\u3382':
		return " a"
	case '\u249c', '\U0001f110':
		return " a "
	case '\u249d', '\U0001f111':
		return " b "
	case '\u2103':
		return " c"
	case '\u249e', '\U0001f112':
		return " c "
	case '\u249f', '\U0001f113':
		return " d "
	case '\u24a0', '\U0001f114':
		return " e "
	case '\u2109', '\u338c':
		return " f"
	case '\u24a1', '\U0001f115':
		return " f "
	case '\u338d':
		return " g"
	case '\u24a2', '\U0001f116':
		return " g "
	case '\u24a3', '\U0001f117':
		return " h "
	case '\u24a4', '\U0001f118':
		return " i "
	case '\u24a5', '\U0001f119':
		return " j "
	case '\u24a6', '\U0001f11a':
		return " k "
	case '\u3395':
		return " l"
	case '\u24a7', '\U0001f11b':
		return " l "
	case '\u339b':
		return " m"
	case '\u24a8', '\U0001f11c':
		return " m "
	case '\u0149':
		return " n"
	case '\u24a9', '\U0001f11d':
		return " n "
	case '\u24aa', '\U0001f11e':
		return " o "
	case '\u24ab', '\U0001f11f':
		return " p "
	case '\u24ac', '\U0001f120':
		return " q "
	case '\u24ad', '\U0001f121':
		return " r "
	case '\u33b2':
		return " s"
	case '\u24ae', '\U0001f122', '\U0001f12a':
		return " s "
	case '\u24af', '\U0001f123':
		return " t "
	case '\u24b0', '\U0001f124':
		return " u "
	case '\u33b6':
		return " v"
	case '\u24b1', '\U0001f125':
		return " v "
	case '\u33bc':
		return " w"
	case '\u24b2', '\U0001f126':
		return " w "
	case '\u24b3', '\U0001f127':
		return " x "
	case '\u24b4', '\U0001f128':
		return " y "
	case '\u24b5', '\U0001f129':
		return " z "
	case '\u2070', '\u2080', '\u24ea', '\uff10', '\U0001d7ce', '\U0001d7d8', '\U0001d7e2', '\U0001d7ec', '\U0001d7f6', '\U0001fbf0':
		return "0"
	case '\u3358', '\U0001f100', '\U0001f101':
		return "0 "
	case '\u2189':
		return "0 3"
	case '\u00b9', '\u2081', '\u2460', '\uff11', '\U0001d7cf', '\U0001d7d9', '\U0001d7e3', '\U0001d7ed', '\U0001d7f7', '\U0001fbf1':
		return "1"
	case '\u215f', '\u2488', '\u32c0', '\u3359', '\u33e0', '\U0001f102':
		return "1 "
	case '\u2152':
		return "1 10"
	case '\u00bd':
		return "1 2"
	case '\u2153':
		return "1 3"
	case '\u00bc':
		return "1 4"
	case '\u2155':
		return "1 5"
	case '\u2159':
		return "1 6"
	case '\u2150':
		return "1 7"
	case '\u215b':
		return "1 8"
	case '\u2151':
		return "1 9"
	case '\u2469':
		return "10"
	case '\u2491', '\u32c9', '\u3362', '\u33e9':
		return "10 "
	case '\u246a':
		return "11"
	case '\u2492', '\u32ca', '\u3363', '\u33ea':
		return "11 "
	case '\u246b':
		return "12"
	case '\u2493', '\u32cb', '\u3364', '\u33eb':
		return "12 "
	case '\u246c':
		return "13"
	case '\u2494', '\u3365', '\u33ec':
		return "13 "
	case '\u246d':
		return "14"
	case '\u2495', '\u3366', '\u33ed':
		return "14 "
	case '\u246e':
		return "15"
	case '\u2496', '\u3367', '\u33ee':
		return "15 "
	case '\u246f':
		return "16"
	case '\u2497', '\u3368', '\u33ef':
		return "16 "
	case '\u2470':
		return "17"
	case '\u2498', '\u3369', '\u33f0':
		return "17 "
	case '\u2471':
		return "18"
	case '\u2499', '\u336a', '\u33f1':
		return "18 "
	case '\u2472':
		return "19"
	case '\u249a', '\u336b', '\u33f2':
		return "19 "
	case '\u00b2', '\u2082', '\u2461', '\uff12', '\U0001d7d0', '\U0001d7da', '\U0001d7e4', '\U0001d7ee', '\U0001d7f8', '\U0001fbf2':
		return "2"
	case '\u2489', '\u32c1', '\u335a', '\u33e1', '\U0001f103':
		return "2 "
	case '\u2154':
		return "2 3"
	case '\u2156':
		return "2 5"
	case '\u2473':
		return "20"
	case '\u249b', '\u336c', '\u33f3':
		return "20 "
	case '\u3251':
		return "21"
	case '\u336d', '\u33f4':
		return "21 "
	case '\u3252':
		return "22"
	case '\u336e', '\u33f5':
		return "22 "
	case '\u3253':
		return "23"
	case '\u336f', '\u33f6':
		return "23 "
	case '\u3254':
		return "24"
	case '\u3370', '\u33f7':
		return "24 "
	case '\u3255':
		return "25"
	case '\u33f8':
		return "25 "
	case '\u3256':
		return "26"
	case '\u33f9':
		return "26 "
	case '\u3257':
		return "27"
	case '\u33fa':
		return "27 "
	case '\u3258':
		return "28"
	case '\u33fb':
		return "28 "
	case '\u3259':
		return "29"
	case '\u33fc':
		return "29 "
	case '\u00b3', '\u2083', '\u2462', '\uff13', '\U0001d7d1', '\U0001d7db', '\U0001d7e5', '\U0001d7ef', '\U0001d7f9', '\U0001fbf3':
		return "3"
	case '\u248a', '\u32c2', '\u335b', '\u33e2', '\U0001f104':
		return "3 "
	case '\u00be':
		return "3 4"
	case '\u2157':
		return "3 5"
	case '\u215c':
		return "3 8"
	case '\u325a':
		return "30"
	case '\u33fd':
		return "30 "
	case '\u325b':
		return "31"
	case '\u33fe':
		return "31 "
	case '\u325c':
		return "32"
	case '\u325d':
		return "33"
	case '\u325e':
		return "34"
	case '\u325f':
		return "35"
	case '\u32b1':
		return "36"
	case '\u32b2':
		return "37"
	case '\u32b3':
		return "38"
	case '\u32b4':
		return "39"
	case '\u2074', '\u2084', '\u2463', '\uff14', '\U0001d7d2', '\U0001d7dc', '\U0001d7e6', '\U0001d7f0', '\U0001d7fa', '\U0001fbf4':
		return "4"
	case '\u248b', '\u32c3', '\u335c', '\u33e3', '\U0001f105':
		return "4 "
	case '\u2158':
		return "4 5"
	case '\u32b5':
		return "40"
	case '\u32b6':
		return "41"
	case '\u32b7':
		return "42"
	case '\u32b8':
		return "43"
	case '\u32b9':
		return "44"
	case '\u32ba':
		return "45"
	case '\u32bb':
		return "46"
	case '\u32bc':
		return "47"
	case '\u32bd':
		return "48"
	case '\u32be':
		return "49"
	case '\u2075', '\u2085', '\u2464', '\uff15', '\U0001d7d3', '\U0001d7dd', '\U0001d7e7', '\U0001d7f1', '\U0001d7fb', '\U0001fbf5':
		return "5"
	case '\u248c', '\u32c4', '\u335d', '\u33e4', '\U0001f106':
		return "5 "
	case '\u215a':
		return "5 6"
	case '\u215d':
		return "5 8"
	case '\u32bf':
		return "50"
	case '\u2076', '\u2086', '\u2465', '\uff16', '\U0001d7d4', '\U0001d7de', '\U0001d7e8', '\U0001d7f2', '\U0001d7fc', '\U0001fbf6':
		return "6"
	case '\u248d', '\u32c5', '\u335e', '\u33e5', '\U0001f107':
		return "6 "
	case '\u2077', '\u2087', '\u2466', '\uff17', '\U0001d7d5', '\U0001d7df', '\U0001d7e9', '\U0001d7f3', '\U0001d7fd', '\U0001fbf7':
		return "7"
	case '\u248e', '\u32c6', '\u335f', '\u33e6', '\U0001f108':
		return "7 "
	case '\u215e':
		return "7 8"
	case '\u2078', '\u2088', '\u2467', '\uff18', '\U0001d7d6', '\U0001d7e0', '\U0001d7ea', '\U0001d7f4', '\U0001d7fe', '\U0001fbf8':
		return "8"
	case '\u248f', '\u32c7', '\u3360', '\u33e7', '\U0001f109':
		return "8 "
	case '\u2079', '\u2089', '\u2468', '\uff19', '\U0001d7d7', '\U0001d7e1', '\U0001d7eb', '\U0001d7f5', '\U0001d7ff', '\U0001fbf9':
		return "9"
	case '\u2490', '\u32c8', '\u3361', '\u33e8', '\U0001f10a':
		return "9 "
	case '\u00aa', '\u00c0', '\u00c1', '\u00c2', '\u00c3', '\u00c4', '\u00c5', '\u00e0', '\u00e1', '\u00e2',
		'\u00e3', '\u00e4', '\u00e5', '\u0100', '\u0101', '\u0102', '\u0103', '\u0104', '\u0105', '\u01cd',
		'\u01ce', '\u01de', '\u01df', '\u01e0', '\u01e1', '\u01fa', '\u01fb', '\u0200', '\u0201', '\u0202',
		'\u0203', '\u0226', '\u0227', '\u1d2c', '\u1d43', '\u1e00', '\u1e01', '\u1ea0', '\u1ea1', '\u1ea2',
		'\u1ea3', '\u1ea4', '\u1ea5', '\u1ea6', '\u1ea7', '\u1ea8', '\u1ea9', '\u1eaa', '\u1eab', '\u1eac',
		'\u1ead', '\u1eae', '\u1eaf', '\u1eb0', '\u1eb1', '\u1eb2', '\u1eb3', '\u1eb4', '\u1eb5', '\u1eb6',
		'\u1eb7', '\u2090', '\u212b', '\u24b6', '\u24d0', '\uff21', '\uff41', '\U0001d400', '\U0001d41a', '\U0001d434',
		'\U0001d44e', '\U0001d468', '\U0001d482', '\U0001d49c', '\U0001d4b6', '\U0001d4d0', '\U0001d4ea', '\U0001d504', '\U0001d51e', '\U0001d538',
		'\U0001d552', '\U0001d56c', '\U0001d586', '\U0001d5a0', '\U0001d5ba', '\U0001d5d4', '\U0001d5ee', '\U0001d608', '\U0001d622', '\U0001d63c',
		'\U0001d656', '\U0001d670', '\U0001d68a', '\U0001f130':
		return "a"
	case '\u1e9a':
		return "a "
	case '\u2100':
		return "a c"
	case '\u33df':
		return "a m"
	case '\u33c2':
		return "a m "
	case '\u2101':
		return "a s"
	case '\u3373':
		return "au"
	case '\u1d2e', '\u1d47', '\u1e02', '\u1e03', '\u1e04', '\u1e05', '\u1e06', '\u1e07', '\u212c', '\u24b7',
		'\u24d1', '\uff22', '\uff42', '\U0001d401', '\U0001d41b', '\U0001d435', '\U0001d44f', '\U0001d469', '\U0001d483', '\U0001d4b7',
		'\U0001d4d1', '\U0001d4eb', '\U0001d505', '\U0001d51f', '\U0001d539', '\U0001d553', '\U0001d56d', '\U0001d587', '\U0001d5a1', '\U0001d5bb',
		'\U0001d5d5', '\U0001d5ef', '\U0001d609', '\U0001d623', '\U0001d63d', '\U0001d657', '\U0001d671', '\U0001d68b', '\U0001f131':
		return "b"
	case '\u3374':
		return "bar"
	case '\u33c3':
		return "bq"
	case '\u00c7', '\u00e7', '\u0106', '\u0107', '\u0108', '\u0109', '\u010a', '\u010b', '\u010c', '\u010d',
		'\u1d9c', '\u1e08', '\u1e09', '\u2102', '\u212d', '\u216d', '\u217d', '\u24b8', '\u24d2', '\ua7f2',
		'\uff23', '\uff43', '\U0001d402', '\U0001d41c', '\U0001d436', '\U0001d450', '\U0001d46a', '\U0001d484', '\U0001d49e', '\U0001d4b8',
		'\U0001d4d2', '\U0001d4ec', '\U0001d520', '\U0001d554', '\U0001d56e', '\U0001d588', '\U0001d5a2', '\U0001d5bc', '\U0001d5d6', '\U0001d5f0',
		'\U0001d60a', '\U0001d624', '\U0001d63e', '\U0001d658', '\U0001d672', '\U0001d68c', '\U0001f12b', '\U0001f132':
		return "c"
	case '\u33c6':
		return "c kg"
	case '\u2105':
		return "c o"
	case '\u2106':
		return "c u"
	case '\u3388':
		return "cal"
	case '\u33c4':
		return "cc"
	case '\u33c5', '\U0001f12d':
		return "cd"
	case '\u339d':
		return "cm"
	case '\u33a0':
		return "cm2"
	case '\u33a4':
		return "cm3"
	case '\u33c7':
		return "co "
	case '\u010e', '\u010f', '\u1d30', '\u1d48', '\u1e0a', '\u1e0b', '\u1e0c', '\u1e0d', '\u1e0e', '\u1e0f',
		'\u1e10', '\u1e11', '\u1e12', '\u1e13', '\u2145', '\u2146', '\u216e', '\u217e', '\u24b9', '\u24d3',
		'\uff24', '\uff44', '\U0001d403', '\U0001d41d', '\U0001d437', '\U0001d451', '\U0001d46b', '\U0001d485', '\U0001d49f', '\U0001d4b9',
		'\U0001d4d3', '\U0001d4ed', '\U0001d507', '\U0001d521', '\U0001d53b', '\U0001d555', '\U0001d56f', '\U0001d589', '\U0001d5a3', '\U0001d5bd',
		'\U0001d5d7', '\U0001d5f1', '\U0001d60b', '\U0001d625', '\U0001d63f', '\U0001d659', '\U0001d673', '\U0001d68d', '\U0001f133':
		return "d"
	case '\u3372':
		return "da"
	case '\u33c8':
		return "db"
	case '\U0001f190':
		return "dj"
	case '\u3397':
		return "dl"
	case '\u3377':
		return "dm"
	case '\u3378':
		return "dm2"
	case '\u3379':
		return "dm3"
	case '\u01c4', '\u01c5', '\u01c6', '\u01f1', '\u01f2', '\u01f3':
		return "dz"
	case '\u00c8', '\u00c9', '\u00ca', '\u00cb', '\u00e8', '\u00e9', '\u00ea', '\u00eb', '\u0112', '\u0113',
		'\u0114', '\u0115', '\u0116', '\u0117', '\u0118', '\u0119', '\u011a', '\u011b', '\u0204', '\u0205',
		'\u0206', '\u0207', '\u0228', '\u0229', '\u1d31', '\u1d49', '\u1e14', '\u1e15', '\u1e16', '\u1e17',
		'\u1e18', '\u1e19', '\u1e1a', '\u1e1b', '\u1e1c', '\u1e1d', '\u1eb8', '\u1eb9', '\u1eba', '\u1ebb',
		'\u1ebc', '\u1ebd', '\u1ebe', '\u1ebf', '\u1ec0', '\u1ec1', '\u1ec2', '\u1ec3', '\u1ec4', '\u1ec5',
		'\u1ec6', '\u1ec7', '\u2091', '\u212f', '\u2130', '\u2147', '\u24ba', '\u24d4', '\uff25', '\uff45',
		'\U0001d404', '\U0001d41e', '\U0001d438', '\U0001d452', '\U0001d46c', '\U0001d486', '\U0001d4d4', '\U0001d4ee', '\U0001d508', '\U0001d522',
		'\U0001d53c', '\U0001d556', '\U0001d570', '\U0001d58a', '\U0001d5a4', '\U0001d5be', '\U0001d5d8', '\U0001d5f2', '\U0001d60c', '\U0001d626',
		'\U0001d640', '\U0001d65a', '\U0001d674', '\U0001d68e', '\U0001f134':
		return "e"
	case '\u32cd':
		return "erg"
	case '\u32ce':
		return "ev"
	case '\u1da0', '\u1e1e', '\u1e1f', '\u2131', '\u24bb', '\u24d5', '\ua7f3', '\uff26', '\uff46', '\U0001d405',
		'\U0001d41f', '\U0001d439', '\U0001d453', '\U0001d46d', '\U0001d487', '\U0001d4bb', '\U0001d4d5', '\U0001d4ef', '\U0001d509', '\U0001d523',
		'\U0001d53d', '\U0001d557', '\U0001d571', '\U0001d58b', '\U0001d5a5', '\U0001d5bf', '\U0001d5d9', '\U0001d5f3', '\U0001d60d', '\U0001d627',
		'\U0001d641', '\U0001d65b', '\U0001d675', '\U0001d68f', '\U0001f135':
		return "f"
	case '\u213b':
		return "fax"
	case '\ufb00':
		return "ff"
	case '\ufb03':
		return "ffi"
	case '\ufb04':
		return "ffl"
	case '\ufb01':
		return "fi"
	case '\ufb02':
		return "fl"
	case '\u3399':
		return "fm"
	case '\u011c', '\u011d', '\u011e', '\u011f', '\u0120', '\u0121', '\u0122', '\u0123', '\u01e6', '\u01e7',
		'\u01f4', '\u01f5', '\u1d33', '\u1d4d', '\u1e20', '\u1e21', '\u210a', '\u24bc', '\u24d6', '\uff27',
		'\uff47', '\U0001d406', '\U0001d420', '\U0001d43a', '\U0001d454', '\U0001d46e', '\U0001d488', '\U0001d4a2', '\U0001d4d6', '\U0001d4f0',
		'\U0001d50a', '\U0001d524', '\U0001d53e', '\U0001d558', '\U0001d572', '\U0001d58c', '\U0001d5a6', '\U0001d5c0', '\U0001d5da', '\U0001d5f4',
		'\U0001d60e', '\U0001d628', '\U0001d642', '\U0001d65c', '\U0001d676', '\U0001d690', '\U0001f136':
		return "g"
	case '\u33ff':
		return "gal"
	case '\u3387':
		return "gb"
	case '\u3393':
		return "ghz"
	case '\u33ac':
		return "gpa"
	case '\u33c9':
		return "gy"
	case '\u0124', '\u0125', '\u021e', '\u021f', '\u02b0', '\u1d34', '\u1e22', '\u1e23', '\u1e24', '\u1e25',
		'\u1e26', '\u1e27', '\u1e28', '\u1e29', '\u1e2a', '\u1e2b', '\u1e96', '\u2095', '\u210b', '\u210c',
		'\u210d', '\u210e', '\u24bd', '\u24d7', '\uff28', '\uff48', '\U0001d407', '\U0001d421', '\U0001d43b', '\U0001d46f',
		'\U0001d489', '\U0001d4bd', '\U0001d4d7', '\U0001d4f1', '\U0001d525', '\U0001d559', '\U0001d573', '\U0001d58d', '\U0001d5a7', '\U0001d5c1',
		'\U0001d5db', '\U0001d5f5', '\U0001d60f', '\U0001d629', '\U0001d643', '\U0001d65d', '\U0001d677', '\U0001d691', '\U0001f137':
		return "h"
	case '\u33ca':
		return "ha"
	case '\u32cc':
		return "hg"
	case '\u33cb':
		return "hp"
	case '\u3371':
		return "hpa"
	case '\U0001f14a':
		return "hv"
	case '\u3390':
		return "hz"
	case '\u00cc', '\u00cd', '\u00ce', '\u00cf', '\u00ec', '\u00ed', '\u00ee', '\u00ef', '\u0128', '\u0129',
		'\u012a', '\u012b', '\u012c', '\u012d', '\u012e', '\u012f', '\u0130', '\u01cf', '\u01d0', '\u0208',
		'\u0209', '\u020a', '\u020b', '\u1d35', '\u1d62', '\u1e2c', '\u1e2d', '\u1e2e', '\u1e2f', '\u1ec8',
		'\u1ec9', '\u1eca', '\u1ecb', '\u2071', '\u2110', '\u2111', '\u2139', '\u2148', '\u2160', '\u2170',
		'\u24be', '\u24d8', '\uff29', '\uff49', '\U0001d408', '\U0001d422', '\U0001d43c', '\U0001d456', '\U0001d470', '\U0001d48a',
		'\U0001d4be', '\U0001d4d8', '\U0001d4f2', '\U0001d526', '\U0001d540', '\U0001d55a', '\U0001d574', '\U0001d58e', '\U0001d5a8', '\U0001d5c2',
		'\U0001d5dc', '\U0001d5f6', '\U0001d610', '\U0001d62a', '\U0001d644', '\U0001d65e', '\U0001d678', '\U0001d692', '\U0001f138':
		return "i"
	case '\u2161', '\u2171':
		return "ii"
	case '\u2162', '\u2172':
		return "iii"
	case '\u0132', '\u0133':
		return "ij"
	case '\u33cc':
		return "in"
	case '\u337a':
		return "iu"
	case '\u2163', '\u2173':
		return "iv"
	case '\u2168', '\u2178':
		return "ix"
	case '\u0134', '\u0135', '\u01f0', '\u02b2', '\u1d36', '\u2149', '\u24bf', '\u24d9', '\u2c7c', '\uff2a',
		'\uff4a', '\U0001d409', '\U0001d423', '\U0001d43d', '\U0001d457', '\U0001d471', '\U0001d48b', '\U0001d4a5', '\U0001d4bf', '\U0001d4d9',
		'\U0001d4f3', '\U0001d50d', '\U0001d527', '\U0001d541', '\U0001d55b', '\U0001d575', '\U0001d58f', '\U0001d5a9', '\U0001d5c3', '\U0001d5dd',
		'\U0001d5f7', '\U0001d611', '\U0001d62b', '\U0001d645', '\U0001d65f', '\U0001d679', '\U0001d693', '\U0001f139':
		return "j"
	case '\u0136', '\u0137', '\u01e8', '\u01e9', '\u1d37', '\u1d4f', '\u1e30', '\u1e31', '\u1e32', '\u1e33',
		'\u1e34', '\u1e35', '\u2096', '\u212a', '\u24c0', '\u24da', '\uff2b', '\uff4b', '\U0001d40a', '\U0001d424',
		'\U0001d43e', '\U0001d458', '\U0001d472', '\U0001d48c', '\U0001d4a6', '\U0001d4c0', '\U0001d4da', '\U0001d4f4', '\U0001d50e', '\U0001d528',
		'\U0001d542', '\U0001d55c', '\U0001d576', '\U0001d590', '\U0001d5aa', '\U0001d5c4', '\U0001d5de', '\U0001d5f8', '\U0001d612', '\U0001d62c',
		'\U0001d646', '\U0001d660', '\U0001d67a', '\U0001d694', '\U0001f13a':
		return "k"
	case '\u33c0':
		return "k "
	case '\u3384':
		return "ka"
	case '\u3385':
		return "kb"
	case '\u3389':
		return "kcal"
	case '\u338f':
		return "kg"
	case '\u3391':
		return "khz"
	case '\u33cd':
		return "kk"
	case '\u3398':
		return "kl"
	case '\u339e', '\u33ce':
		return "km"
	case '\u33a2':
		return "km2"
	case '\u33a6':
		return "km3"
	case '\u33aa':
		return "kpa"
	case '\u33cf':
		return "kt"
	case '\u33b8':
		return "kv"
	case '\u33be':
		return "kw"
	case '\u0139', '\u013a', '\u013b', '\u013c', '\u013d', '\u013e', '\u02e1', '\u1d38', '\u1e36', '\u1e37',
		'\u1e38', '\u1e39', '\u1e3a', '\u1e3b', '\u1e3c', '\u1e3d', '\u2097', '\u2112', '\u2113', '\u216c',
		'\u217c', '\u24c1', '\u24db', '\uff2c', '\uff4c', '\U0001d40b', '\U0001d425', '\U0001d43f', '\U0001d459', '\U0001d473',
		'\U0001d48d', '\U0001d4c1', '\U0001d4db', '\U0001d4f5', '\U0001d50f', '\U0001d529', '\U0001d543', '\U0001d55d', '\U0001d577', '\U0001d591',
		'\U0001d5ab', '\U0001d5c5', '\U0001d5df', '\U0001d5f9', '\U0001d613', '\U0001d62d', '\U0001d647', '\U0001d661', '\U0001d67b', '\U0001d695',
		'\U0001f13b':
		return "l"
	case '\u013f', '\u0140':
		return "l "
	case '\u01c7', '\u01c8', '\u01c9':
		return "lj"
	case '\u33d0':
		return "lm"
	case '\u33d1':
		return "ln"
	case '\u33d2':
		return "log"
	case '\u32cf':
		return "ltd"
	case '\u33d3':
		return "lx"
	case '\u1d39', '\u1d50', '\u1e3e', '\u1e3f', '\u1e40', '\u1e41', '\u1e42', '\u1e43', '\u2098', '\u2133',
		'\u216f', '\u217f', '\u24c2', '\u24dc', '\uff2d', '\uff4d', '\U0001d40c', '\U0001d426', '\U0001d440', '\U0001d45a',
		'\U0001d474', '\U0001d48e', '\U0001d4c2', '\U0001d4dc', '\U0001d4f6', '\U0001d510', '\U0001d52a', '\U0001d544', '\U0001d55e', '\U0001d578',
		'\U0001d592', '\U0001d5ac', '\U0001d5c6', '\U0001d5e0', '\U0001d5fa', '\U0001d614', '\U0001d62e', '\U0001d648', '\U0001d662', '\U0001d67c',
		'\U0001d696', '\U0001f13c':
		return "m"
	case '\u33c1':
		return "m "
	case '\u33a7':
		return "m s"
	case '\u33a8':
		return "m s2"
	case '\u33a1':
		return "m2"
	case '\u33a5':
		return "m3"
	case '\u3383':
		return "ma"
	case '\u3386', '\u33d4':
		return "mb"
	case '\U0001f16a':
		return "mc"
	case '\U0001f16b':
		return "md"
	case '\u338e':
		return "mg"
	case '\u3392':
		return "mhz"
	case '\u33d5':
		return "mil"
	case '\u3396':
		return "ml"
	case '\u339c':
		return "mm"
	case '\u339f':
		return "mm2"
	case '\u33a3':
		return "mm3"
	case '\u33d6':
		return "mol"
	case '\u33ab':
		return "mpa"
	case '\U0001f16c':
		return "mr"
	case '\u33b3':
		return "ms"
	case '\u33b7', '\u33b9', '\U0001f14b':
		return "mv"
	case '\u33bd', '\u33bf':
		return "mw"
	case '\u00d1', '\u00f1', '\u0143', '\u0144', '\u0145', '\u0146', '\u0147', '\u0148', '\u01f8', '\u01f9',
		'\u1d3a', '\u1e44', '\u1e45', '\u1e46', '\u1e47', '\u1e48', '\u1e49', '\u1e4a', '\u1e4b', '\u207f',
		'\u2099', '\u2115', '\u24c3', '\u24dd', '\uff2e', '\uff4e', '\U0001d40d', '\U0001d427', '\U0001d441', '\U0001d45b',
		'\U0001d475', '\U0001d48f', '\U0001d4a9', '\U0001d4c3', '\U0001d4dd', '\U0001d4f7', '\U0001d511', '\U0001d52b', '\U0001d55f', '\U0001d579',
		'\U0001d593', '\U0001d5ad', '\U0001d5c7', '\U0001d5e1', '\U0001d5fb', '\U0001d615', '\U0001d62f', '\U0001d649', '\U0001d663', '\U0001d67d',
		'\U0001d697', '\U0001f13d':
		return "n"
	case '\u3381':
		return "na"
	case '\u338b':
		return "nf"
	case '\u01ca', '\u01cb', '\u01cc':
		return "nj"
	case '\u339a':
		return "nm"
	case '\u2116':
		return "no"
	case '\u33b1':
		return "ns"
	case '\u33b5':
		return "nv"
	case '\u33bb':
		return "nw"
	case '\u00ba', '\u00d2', '\u00d3', '\u00d4', '\u00d5', '\u00d6', '\u00f2', '\u00f3', '\u00f4', '\u00f5',
		'\u00f6', '\u014c', '\u014d', '\u014e', '\u014f', '\u0150', '\u0151', '\u01a0', '\u01a1', '\u01d1',
		'\u01d2', '\u01ea', '\u01eb', '\u01ec', '\u01ed', '\u020c', '\u020d', '\u020e', '\u020f', '\u022a',
		'\u022b', '\u022c', '\u022d', '\u022e', '\u022f', '\u0230', '\u0231', '\u1d3c', '\u1d52', '\u1e4c',
		'\u1e4d', '\u1e4e', '\u1e4f', '\u1e50', '\u1e51', '\u1e52', '\u1e53', '\u1ecc', '\u1ecd', '\u1ece',
		'\u1ecf', '\u1ed0', '\u1ed1', '\u1ed2', '\u1ed3', '\u1ed4', '\u1ed5', '\u1ed6', '\u1ed7', '\u1ed8',
		'\u1ed9', '\u1eda', '\u1edb', '\u1edc', '\u1edd', '\u1ede', '\u1edf', '\u1ee0', '\u1ee1', '\u1ee2',
		'\u1ee3', '\u2092', '\u2134', '\u24c4', '\u24de', '\uff2f', '\uff4f', '\U0001d40e', '\U0001d428', '\U0001d442',
		'\U0001d45c', '\U0001d476', '\U0001d490', '\U0001d4aa', '\U0001d4de', '\U0001d4f8', '\U0001d512', '\U0001d52c', '\U0001d546', '\U0001d560',
		'\U0001d57a', '\U0001d594', '\U0001d5ae', '\U0001d5c8', '\U0001d5e2', '\U0001d5fc', '\U0001d616', '\U0001d630', '\U0001d64a', '\U0001d664',
		'\U0001d67e', '\U0001d698', '\U0001f13e':
		return "o"
	case '\u3375':
		return "ov"
	case '\u1d3e', '\u1d56', '\u1e54', '\u1e55', '\u1e56', '\u1e57', '\u209a', '\u2119', '\u24c5', '\u24df',
		'\uff30', '\uff50', '\U0001d40f', '\U0001d429', '\U0001d443', '\U0001d45d', '\U0001d477', '\U0001d491', '\U0001d4ab', '\U0001d4c5',
		'\U0001d4df', '\U0001d4f9', '\U0001d513', '\U0001d52d', '\U0001d561', '\U0001d57b', '\U0001d595', '\U0001d5af', '\U0001d5c9', '\U0001d5e3',
		'\U0001d5fd', '\U0001d617', '\U0001d631', '\U0001d64b', '\U0001d665', '\U0001d67f', '\U0001d699', '\U0001f13f':
		return "p"
	case '\u33d8':
		return "p m "
	case '\u3380', '\u33a9':
		return "pa"
	case '\u3376':
		return "pc"
	case '\u338a':
		return "pf"
	case '\u33d7':
		return "ph"
	case '\u33d9':
		return "ppm"
	case '\U0001f14e':
		return "ppv"
	case '\u33da':
		return "pr"
	case '\u33b0':
		return "ps"
	case '\u3250':
		return "pte"
	case '\u33b4':
		return "pv"
	case '\u33ba':
		return "pw"
	case '\u211a', '\u24c6', '\u24e0', '\ua7f4', '\uff31', '\uff51', '\U000107a5', '\U0001d410', '\U0001d42a', '\U0001d444',
		'\U0001d45e', '\U0001d478', '\U0001d492', '\U0001d4ac', '\U0001d4c6', '\U0001d4e0', '\U0001d4fa', '\U0001d514', '\U0001d52e', '\U0001d562',
		'\U0001d57c', '\U0001d596', '\U0001d5b0', '\U0001d5ca', '\U0001d5e4', '\U0001d5fe', '\U0001d618', '\U0001d632', '\U0001d64c', '\U0001d666',
		'\U0001d680', '\U0001d69a', '\U0001f140':
		return "q"
	case '\u0154', '\u0155', '\u0156', '\u0157', '\u0158', '\u0159', '\u0210', '\u0211', '\u0212', '\u0213',
		'\u02b3', '\u1d3f', '\u1d63', '\u1e58', '\u1e59', '\u1e5a', '\u1e5b', '\u1e5c', '\u1e5d', '\u1e5e',
		'\u1e5f', '\u211b', '\u211c', '\u211d', '\u24c7', '\u24e1', '\uff32', '\uff52', '\U0001d411', '\U0001d42b',
		'\U0001d445', '\U0001d45f', '\U0001d479', '\U0001d493', '\U0001d4c7', '\U0001d4e1', '\U0001d4fb', '\U0001d52f', '\U0001d563', '\U0001d57d',
		'\U0001d597', '\U0001d5b1', '\U0001d5cb', '\U0001d5e5', '\U0001d5ff', '\U0001d619', '\U0001d633', '\U0001d64d', '\U0001d667', '\U0001d681',
		'\U0001d69b', '\U0001f12c', '\U0001f141':
		return "r"
	case '\u33ad':
		return "rad"
	case '\u33ae':
		return "rad s"
	case '\u33af':
		return "rad s2"
	case '\u20a8':
		return "rs"
	case '\u015a', '\u015b', '\u015c', '\u015d', '\u015e', '\u015f', '\u0160', '\u0161', '\u017f', '\u0218',
		'\u0219', '\u02e2', '\u1e60', '\u1e61', '\u1e62', '\u1e63', '\u1e64', '\u1e65', '\u1e66', '\u1e67',
		'\u1e68', '\u1e69', '\u1e9b', '\u209b', '\u24c8', '\u24e2', '\uff33', '\uff53', '\U0001d412', '\U0001d42c',
		'\U0001d446', '\U0001d460', '\U0001d47a', '\U0001d494', '\U0001d4ae', '\U0001d4c8', '\U0001d4e2', '\U0001d4fc', '\U0001d516', '\U0001d530',
		'\U0001d54a', '\U0001d564', '\U0001d57e', '\U0001d598', '\U0001d5b2', '\U0001d5cc', '\U0001d5e6', '\U0001d600', '\U0001d61a', '\U0001d634',
		'\U0001d64e', '\U0001d668', '\U0001d682', '\U0001d69c', '\U0001f142':
		return "s"
	case '\U0001f14c':
		return "sd"
	case '\u2120':
		return "sm"
	case '\u33db':
		return "sr"
	case '\U0001f14d':
		return "ss"
	case '\ufb05', '\ufb06':
		return "st"
	case '\u33dc':
		return "sv"
	case '\u0162', '\u0163', '\u0164', '\u0165', '\u021a', '\u021b', '\u1d40', '\u1d57', '\u1e6a', '\u1e6b',
		'\u1e6c', '\u1e6d', '\u1e6e', '\u1e6f', '\u1e70', '\u1e71', '\u1e97', '\u209c', '\u24c9', '\u24e3',
		'\uff34', '\uff54', '\U0001d413', '\U0001d42d', '\U0001d447', '\U0001d461', '\U0001d47b', '\U0001d495', '\U0001d4af', '\U0001d4c9',
		'\U0001d4e3', '\U0001d4fd', '\U0001d517', '\U0001d531', '\U0001d54b', '\U0001d565', '\U0001d57f', '\U0001d599', '\U0001d5b3', '\U0001d5cd',
		'\U0001d5e7', '\U0001d601', '\U0001d61b', '\U0001d635', '\U0001d64f', '\U0001d669', '\U0001d683', '\U0001d69d', '\U0001f143':
		return "t"
	case '\u2121':
		return "tel"
	case '\u3394':
		return "thz"
	case '\u2122':
		return "tm"
	case '\u00d9', '\u00da', '\u00db', '\u00dc', '\u00f9', '\u00fa', '\u00fb', '\u00fc', '\u0168', '\u0169',
		'\u016a', '\u016b', '\u016c', '\u016d', '\u016e', '\u016f', '\u0170', '\u0171', '\u0172', '\u0173',
		'\u01af', '\u01b0', '\u01d3', '\u01d4', '\u01d5', '\u01d6', '\u01d7', '\u01d8', '\u01d9', '\u01da',
		'\u01db', '\u01dc', '\u0214', '\u0215', '\u0216', '\u0217', '\u1d41', '\u1d58', '\u1d64', '\u1e72',
		'\u1e73', '\u1e74', '\u1e75', '\u1e76', '\u1e77', '\u1e78', '\u1e79', '\u1e7a', '\u1e7b', '\u1ee4',
		'\u1ee5', '\u1ee6', '\u1ee7', '\u1ee8', '\u1ee9', '\u1eea', '\u1eeb', '\u1eec', '\u1eed', '\u1eee',
		'\u1eef', '\u1ef0', '\u1ef1', '\u24ca', '\u24e4', '\uff35', '\uff55', '\U0001d414', '\U0001d42e', '\U0001d448',
		'\U0001d462', '\U0001d47c', '\U0001d496', '\U0001d4b0', '\U0001d4ca', '\U0001d4e4', '\U0001d4fe', '\U0001d518', '\U0001d532', '\U0001d54c',
		'\U0001d566', '\U0001d580', '\U0001d59a', '\U0001d5b4', '\U0001d5ce', '\U0001d5e8', '\U0001d602', '\U0001d61c', '\U0001d636', '\U0001d650',
		'\U0001d66a', '\U0001d684', '\U0001d69e', '\U0001f144':
		return "u"
	case '\u1d5b', '\u1d65', '\u1e7c', '\u1e7d', '\u1e7e', '\u1e7f', '\u2164', '\u2174', '\u24cb', '\u24e5',
		'\u2c7d', '\uff36', '\uff56', '\U0001d415', '\U0001d42f', '\U0001d449', '\U0001d463', '\U0001d47d', '\U0001d497', '\U0001d4b1',
		'\U0001d4cb', '\U0001d4e5', '\U0001d4ff', '\U0001d519', '\U0001d533', '\U0001d54d', '\U0001d567', '\U0001d581', '\U0001d59b', '\U0001d5b5',
		'\U0001d5cf', '\U0001d5e9', '\U0001d603', '\U0001d61d', '\U0001d637', '\U0001d651', '\U0001d66b', '\U0001d685', '\U0001d69f', '\U0001f145':
		return "v"
	case '\u33de':
		return "v m"
	case '\u2165', '\u2175':
		return "vi"
	case '\u2166', '\u2176':
		return "vii"
	case '\u2167', '\u2177':
		return "viii"
	case '\u0174', '\u0175', '\u02b7', '\u1d42', '\u1e80', '\u1e81', '\u1e82', '\u1e83', '\u1e84', '\u1e85',
		'\u1e86', '\u1e87', '\u1e88', '\u1e89', '\u1e98', '\u24cc', '\u24e6', '\uff37', '\uff57', '\U0001d416',
		'\U0001d430', '\U0001d44a', '\U0001d464', '\U0001d47e', '\U0001d498', '\U0001d4b2', '\U0001d4cc', '\U0001d4e6', '\U0001d500', '\U0001d51a',
		'\U0001d534', '\U0001d54e', '\U0001d568', '\U0001d582', '\U0001d59c', '\U0001d5b6', '\U0001d5d0', '\U0001d5ea', '\U0001d604', '\U0001d61e',
		'\U0001d638', '\U0001d652', '\U0001d66c', '\U0001d686', '\U0001d6a0', '\U0001f146':
		return "w"
	case '\u33dd':
		return "wb"
	case '\U0001f14f':
		return "wc"
	case '\U0001f12e':
		return "wz"
	case '\u02e3', '\u1e8a', '\u1e8b', '\u1e8c', '\u1e8d', '\u2093', '\u2169', '\u2179', '\u24cd', '\u24e7',
		'\uff38', '\uff58', '\U0001d417', '\U0001d431', '\U0001d44b', '\U0001d465', '\U0001d47f', '\U0001d499', '\U0001d4b3', '\U0001d4cd',
		'\U0001d4e7', '\U0001d501', '\U0001d51b', '\U0001d535', '\U0001d54f', '\U0001d569', '\U0001d583', '\U0001d59d', '\U0001d5b7', '\U0001d5d1',
		'\U0001d5eb', '\U0001d605', '\U0001d61f', '\U0001d639', '\U0001d653', '\U0001d66d', '\U0001d687', '\U0001d6a1', '\U0001f147':
		return "x"
	case '\u216a', '\u217a':
		return "xi"
	case '\u216b', '\u217b':
		return "xii"
	case '\u00dd', '\u00fd', '\u00ff', '\u0176', '\u0177', '\u0178', '\u0232', '\u0233', '\u02b8', '\u1e8e',
		'\u1e8f', '\u1e99', '\u1ef2', '\u1ef3', '\u1ef4', '\u1ef5', '\u1ef6', '\u1ef7', '\u1ef8', '\u1ef9',
		'\u24ce', '\u24e8', '\uff39', '\uff59', '\U0001d418', '\U0001d432', '\U0001d44c', '\U0001d466', '\U0001d480', '\U0001d49a',
		'\U0001d4b4', '\U0001d4ce', '\U0001d4e8', '\U0001d502', '\U0001d51c', '\U0001d536', '\U0001d550', '\U0001d56a', '\U0001d584', '\U0001d59e',
		'\U0001d5b8', '\U0001d5d2', '\U0001d5ec', '\U0001d606', '\U0001d620', '\U0001d63a', '\U0001d654', '\U0001d66e', '\U0001d688', '\U0001d6a2',
		'\U0001f148':
		return "y"
	case '\u0179', '\u017a', '\u017b', '\u017c', '\u017d', '\u017e', '\u1dbb', '\u1e90', '\u1e91', '\u1e92',
		'\u1e93', '\u1e94', '\u1e95', '\u2124', '\u2128', '\u24cf', '\u24e9', '\uff3a', '\uff5a', '\U0001d419',
		'\U0001d433', '\U0001d44d', '\U0001d467', '\U0001d481', '\U0001d49b', '\U0001d4b5', '\U0001d4cf', '\U0001d4e9', '\U0001d503', '\U0001d537',
		'\U0001d56b', '\U0001d585', '\U0001d59f', '\U0001d5b9', '\U0001d5d3', '\U0001d5ed', '\U0001d607', '\U0001d621', '\U0001d63b', '\U0001d655',
		'\U0001d66f', '\U0001d689', '\U0001d6a3', '\U0001f149':
		return "z"
	}
	return " "
}
