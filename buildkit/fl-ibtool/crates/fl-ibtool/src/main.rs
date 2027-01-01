//! fl-ibtool: SweetPad's iOS `ibtool`, Core Data `momc` and `mapc` (upstream/sweetpad-cli/src/cli, MIT, Copyright
//! (c) 2024 Yevenii Hyzyla) without the rest of the SweetPad command line.
//! Usage: `fl-ibtool ibtool|momc|mapc ARGS...`; each takes the arguments Xcode's tool of that name takes.
//! `fl-ibtool appintents ARGS...` describes App Intents (appintents.rs).
use std::process::ExitCode;

mod appintents;
mod cli;

fn main() -> ExitCode {
    let mut args: Vec<String> = std::env::args().skip(1).collect();
    if args.is_empty() {
        eprintln!("usage: fl-ibtool ibtool|momc|mapc|appintents ARGS...");
        return ExitCode::from(2);
    }
    let tool = args.remove(0);
    match tool.as_str() {
        "ibtool" => cli::ibtool::main(&args),
        "momc" => cli::momc::main(&args),
        "mapc" => cli::mapc::main(&args),
        "appintents" => appintents::main(&args),
        _ => {
            eprintln!("fl-ibtool: unknown tool {tool:?} (ibtool, momc, mapc or appintents)");
            ExitCode::from(2)
        }
    }
}
