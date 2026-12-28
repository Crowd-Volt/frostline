//! The SweetPad library modules fl-ibtool needs, read from upstream/sweetpad-lib/src (MIT, Copyright (c) 2024
//! Yevenii Hyzyla). The rest of sweetpad-lib (project files, Xcode catalogs) is not part of this build.
#[path = "../../../upstream/sweetpad-lib/src/bplist.rs"]
pub mod bplist;
#[path = "../../../upstream/sweetpad-lib/src/file_cache.rs"]
mod file_cache;
#[path = "../../../upstream/sweetpad-lib/src/pbxproj.rs"]
pub mod pbxproj;
#[path = "../../../upstream/sweetpad-lib/src/xcode_hash.rs"]
pub mod xcode_hash;
#[path = "../../../upstream/sweetpad-lib/src/xcscheme.rs"]
pub mod xcscheme;
