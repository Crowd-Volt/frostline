// Copyright (c) 2026 Matin Zadeh Dolatabad, MIT. The licence is in ../../../../NOTICE.
// From crates/paron/src/app_intents/addresses.rs of Paron,
// https://github.com/matinzd/paron, commit
// defc047c2bfca0e5990999f8f297b9ccb4e792e0.
//! The address that `URL(string:)` of Foundation makes from a text.

use super::{Problem, unsupported};

/// Characters that are in an address as they are, next to letters and digits. They do not
/// separate its parts.
const PLAIN: &str = "!$&'()*+,-.;=_~";

/// The address with `%20` for a space, and so on. There is none when the text is not an address.
pub(super) fn address(text: &str) -> Result<Option<String>, Problem> {
    if text.is_empty() {
        return Ok(None);
    }
    let (rest, fragment) = part(text, '#');
    let (rest, query) = part(rest, '?');
    let is_mark = |it: char| ":/[]@".contains(it);
    let (scheme, rest) = match rest.find(is_mark) {
        Some(at) if rest[at..].starts_with(':') => rest.split_at(at + 1),
        _ => ("", rest),
    };
    let name = scheme.trim_end_matches(':');
    let is_scheme = name.starts_with(|it: char| it.is_ascii_alphabetic())
        && name
            .chars()
            .all(|it| it.is_ascii_alphanumeric() || "+-.".contains(it));
    if !name.is_empty() && !is_scheme {
        return Ok(None);
    }
    let mut out = scheme.to_string();
    let mut path = rest;
    if let Some(rest) = rest.strip_prefix("//") {
        let (authority, after) = rest.split_at(rest.find('/').unwrap_or(rest.len()));
        path = after;
        let Some(authority) = authority_of(authority)? else {
            return Ok(None);
        };
        out += "//";
        out += &authority;
    }
    let has_port_mark = out.ends_with(':') && out.contains("//");
    let start = out.len();
    if is_plain(path, ":@/") {
        out += path;
    } else {
        // A `:` in the first part could be the end of a scheme.
        let (first, others) = path.split_at(path.find('/').unwrap_or(path.len()));
        out += &all_encoded(first, "@");
        out += &all_encoded(others, ":@/");
    }
    for (mark, part) in [("?", query), ("#", fragment)] {
        if let Some(part) = part {
            out += mark;
            out += &encoded(part, ":@/?");
        }
    }
    if has_port_mark && out != text {
        out.remove(start - 1);
    }
    Ok(Some(out))
}

/// The text before a mark, and the one after it.
fn part(text: &str, mark: char) -> (&str, Option<&str>) {
    text.split_once(mark)
        .map_or((text, None), |(before, after)| (before, Some(after)))
}

/// `user:password@example.com:80`
fn authority_of(text: &str) -> Result<Option<String>, Problem> {
    let (user, host) = match text.rsplit_once('@') {
        Some((user, host)) => (Some(user), host),
        None => (None, text),
    };
    let port = host.rfind(':').filter(|at| !host[*at..].contains(']'));
    let (name, port) = host.split_at(port.unwrap_or(host.len()));
    let unsupported = unsupported(format!(
        "a link to '{name}' as a default value is not supported"
    ));
    if !name.is_ascii() {
        return unsupported;
    }
    let number = name.strip_prefix('[').and_then(|it| it.strip_suffix(']'));
    let is_name = match number {
        Some(it) if is_plain(it, ":") => true,
        Some(_) => return unsupported,
        None => is_plain(name, ""),
    };
    if !is_name || !port.chars().skip(1).all(|it| it.is_ascii_digit()) {
        return Ok(None);
    }
    let user = user.map_or_else(String::new, |user| {
        let (name, password) = part(user, ':');
        let password = password.map(|it| format!(":{}", encoded(it, "")));
        encoded(name, "") + &password.unwrap_or_default() + "@"
    });
    Ok(Some(user + host))
}

/// Whether each character can be in an address, and each `%` has its two digits.
fn is_plain(text: &str, more: &str) -> bool {
    let mut parts = text.split('%');
    let first = parts.next().unwrap_or_default();
    let has_digits = |it: &str| {
        let digits = it.as_bytes().get(..2);
        digits.is_some_and(|it| it.iter().all(u8::is_ascii_hexdigit))
    };
    let is_plain = |it: &str| it.chars().all(|it| is_kept(it, more));
    is_plain(first) && parts.all(|it| has_digits(it) && is_plain(it))
}

fn is_kept(it: char, more: &str) -> bool {
    it.is_ascii_alphanumeric() || PLAIN.contains(it) || more.contains(it)
}

/// A part with one wrong character gets each `%` encoded too.
fn encoded(text: &str, more: &str) -> String {
    if is_plain(text, more) {
        text.to_string()
    } else {
        all_encoded(text, more)
    }
}

fn all_encoded(text: &str, more: &str) -> String {
    let mut out = String::new();
    for it in text.chars() {
        if is_kept(it, more) {
            out.push(it);
        } else {
            let mut bytes = [0; 4];
            let bytes = it.encode_utf8(&mut bytes).bytes();
            out.extend(bytes.map(|it| format!("%{it:02X}")));
        }
    }
    out
}

#[test]
fn a_name_that_is_not_ascii_is_refused() {
    assert_eq!(address("https://ex\u{e4}mple.com").ok(), None);
    let link = address("https://example.com/\u{e4}").ok().flatten();
    assert_eq!(link.as_deref(), Some("https://example.com/%C3%A4"));
}
