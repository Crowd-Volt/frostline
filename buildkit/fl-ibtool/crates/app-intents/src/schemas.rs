// Copyright (c) 2026 Matin Zadeh Dolatabad, MIT. The licence is in ../../../../NOTICE.
// From crates/paron/src/app_intents/schemas.rs of Paron,
// https://github.com/matinzd/paron, commit
// defc047c2bfca0e5990999f8f297b9ccb4e792e0. Changed: what the library gives is public.
//! Apple's schemas for what many apps do, such as `.photos.openAsset`. With one, Siri knows what an
//! intent, an entity or an enum of an app is.

use std::fmt::{self, Display, Formatter};

use serde_json::{Value, json};

use super::availability::is_at_least;
use super::constants::{Property, Type};
use super::{Problem, Target, unsupported};

/// All schemas.
const SCHEMAS: &str = include_str!("schemas.txt");

#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
pub(super) enum Kind {
    Intent,
    Entity,
    Enum,
}

impl Display for Kind {
    fn fmt(&self, f: &mut Formatter<'_>) -> fmt::Result {
        fmt::Debug::fmt(self, f)
    }
}

/// A line of the table.
#[derive(Debug, Clone, Copy)]
pub(super) struct Schema {
    /// Such as `photos.openAsset`.
    pub(super) name: &'static str,
    /// Such as `OpenPhotoAssetIntent`.
    pub(super) system_name: &'static str,
    /// The protocols that a type with it has, such as `OpenIntent`.
    protocols: &'static str,
    /// Its parameters, properties or cases, such as `images(image):[File]=default`. After `=` is what
    /// the description says.
    properties: &'static str,
    /// The type that an intent gives back, in the words of Apple's tool.
    pub(super) result: Option<&'static str>,
}

/// A parameter, a property or a case of a schema.
#[derive(Debug, Clone, Copy)]
pub(super) struct Part {
    pub(super) name: &'static str,
    /// The kinds of files that it takes, such as `image,audio`.
    pub(super) files: &'static str,
    /// Its type in the words of Apple's tool. A case has none.
    pub(super) of: Option<&'static str>,
    /// What the description says about it.
    about: &'static str,
}

impl Schema {
    pub(super) fn find(kind: Kind, name: &str) -> Option<Self> {
        let kind = kind.to_string().to_lowercase();
        SCHEMAS.lines().find_map(|line| {
            let line = line.strip_prefix(&kind)?.strip_prefix(' ')?;
            let (line, result) = match line.split_once(" -> ") {
                Some((line, result)) => (line, Some(result)),
                None => (line, None),
            };
            let (names, properties) = line.split_once(" : ").unwrap_or((line, ""));
            let (its_name, names) = names.split_once(' ')?;
            let (system_name, protocols) = names.split_once(' ').unwrap_or((names, ""));
            let one = Self {
                name: its_name,
                system_name,
                protocols,
                properties,
                result,
            };
            (its_name == name).then_some(one)
        })
    }

    /// The schema of a type, from the constant that a macro gives it.
    pub(super) fn of(it: Type<'_>, kind: Kind) -> Result<Option<Self>, Problem> {
        if !it.conforms_to(&format!("AssistantSchema{kind}")) {
            return Ok(None);
        }
        let mut names = ["app", "assistant"].into_iter();
        let constant = names.find_map(|start| it.property(&format!("__{start}Schema{kind}")));
        let schema = constant.and_then(|it| Self::find(kind, it.value().literal()?));
        schema.map_or_else(
            || unsupported("the schema of the type is not in the code as a name"),
            |it| Ok(Some(it)),
        )
    }

    /// The value of `assistantDefinedSchemas`.
    pub(super) fn describe(self) -> Value {
        json!([{
            "domain": self.name.split('.').next(),
            "name": self.system_name,
            "publicIdentifier": self.name,
            "version": "1.0.0",
        }])
    }

    /// Each parameter, property or case that it needs.
    pub(super) fn parts(self) -> impl Iterator<Item = Part> {
        let all = self.properties.split_terminator(' ');
        all.map(|it| {
            let (it, about) = it.split_once('=').unwrap_or((it, ""));
            let (name, of) = match it.split_once(':') {
                Some((name, of)) => (name, Some(of)),
                None => (it, None),
            };
            let (name, files) = match name.split_once('(') {
                Some((name, files)) => (name, files.trim_end_matches(')')),
                None => (name, ""),
            };
            Part {
                name,
                files,
                of,
                about,
            }
        })
    }

    /// What the description says about a parameter or a property, which can be empty. `None` when it
    /// is not a part of the schema.
    fn property(self, name: &str) -> Option<&'static str> {
        let mut all = self.parts();
        all.find(|it| it.name == name).map(|it| it.about)
    }

    pub(super) fn has_property(self, name: &str) -> bool {
        self.property(name).is_some()
    }

    pub(super) fn protocols(self) -> impl Iterator<Item = &'static str> {
        self.protocols.split_terminator(' ')
    }

    /// The attribute with which Spotlight finds a property.
    pub(super) fn spotlight_key(self, name: &str) -> Option<&'static str> {
        self.property(name).filter(|it| !it.is_empty())
    }

    /// Whether the intent has a value for the parameter when nobody chooses one.
    pub(super) fn has_default(self, name: &str) -> bool {
        self.property(name) == Some("default")
    }

    /// The name of what an intent does with the entity in its `target`.
    pub(super) fn trait_of_target(self) -> Option<&'static str> {
        self.property("target").filter(|it| !it.is_empty())
    }
}

/// Whether only Siri can use the type. Without a schema, Siri does not know what the type is, and
/// Apple's tool does not read the property.
pub(super) fn is_assistant_only(it: Type<'_>, schema: Option<Schema>) -> Result<bool, Problem> {
    let property = schema.and_then(|_| it.property("isAssistantOnly"));
    property.map_or(Ok(false), Property::boolean)
}

/// Whether each iOS that the app runs on has names for the schemas.
pub(super) fn have_names(target: Target<'_>) -> bool {
    is_at_least(target.minimum_os, (18, 0))
}

/// Put the names of the schemas into the values of the compiler for the macros from before iOS 27,
/// such as `@AssistantIntent(schema: .photos.openAsset)`. The compiler does not know the value of
/// their constant, so the name is only in the code.
pub fn read_old_schemas(types: &mut Value, read: impl Fn(&str) -> Option<String>) {
    for it in types.as_array_mut().into_iter().flatten() {
        let code = |macro_name: &str| {
            let line = usize::try_from(it["line"].as_u64()?).ok()?;
            let name = it["typeName"].as_str()?.rsplit('.').next()?;
            schema_in_code(&read(it["file"].as_str()?)?, (line, name), macro_name)
        };
        let properties = it["properties"].as_array().into_iter().flatten();
        let found = properties.enumerate().find_map(|(index, property)| {
            let kind = property["label"]
                .as_str()?
                .strip_prefix("__assistantSchema")?;
            Some((index, code(&format!("@Assistant{kind}("))?))
        });
        if let Some((index, name)) = found {
            it["properties"][index]["valueKind"] = json!("RawLiteral");
            it["properties"][index]["value"] = json!(name);
        }
    }
}

/// The name of the schema in the attribute of a type, which has its name in this line.
fn schema_in_code(code: &str, (line, name): (usize, &str), macro_name: &str) -> Option<String> {
    let code = OnlyCode::of(code);
    let mut lines = code.split_inclusive('\n');
    let start: usize = lines
        .by_ref()
        .take(line.checked_sub(1)?)
        .map(str::len)
        .sum();
    let is_in_name = |it: char| it.is_alphanumeric() || it == '_';
    let mut names = lines.next()?.match_indices(name).filter_map(|(at, _)| {
        let (before, after) = code.split_at(start + at);
        if after[name.len()..].starts_with(is_in_name) {
            return None;
        }
        let mut keywords = ["struct", "enum", "class"].into_iter();
        let before = keywords.find_map(|it| before.trim_end().strip_suffix(it))?;
        (!before.ends_with(is_in_name)).then_some(before)
    });
    let before = names.next()?;
    // Before a brace is another type. Apple's tool takes the first attribute, also when it is in a
    // branch of `#if` that is not compiled.
    let own = before.rfind(['{', '}']).map_or(before, |at| &before[at..]);
    let (_, argument) = own.split_once(macro_name)?;
    let (argument, _) = argument.split_once(')')?;
    let mut names = argument.rsplit('.').map(str::trim);
    let (member, domain) = (names.next()?, names.next()?);
    Some(format!("{domain}.{member}"))
}

/// Swift code with spaces in the place of the comments, the texts and the marks around a name such
/// as `` `default` ``. The lines are the same ones.
struct OnlyCode<'a> {
    rest: &'a str,
    out: String,
}

impl OnlyCode<'_> {
    fn of(code: &str) -> String {
        let mut it = OnlyCode {
            rest: code,
            out: String::with_capacity(code.len()),
        };
        while !it.rest.is_empty() {
            it.code();
        }
        it.out
    }

    /// Read up to the bracket that closes a value in a text, or up to the end.
    fn code(&mut self) {
        let mut open = 0_usize;
        while let Some(next) = self.rest.chars().next() {
            let hashes = self.rest.len() - self.rest.trim_start_matches('#').len();
            if self.rest.starts_with("//") {
                self.blank(self.rest.find('\n').unwrap_or(self.rest.len()));
            } else if self.rest.starts_with("/*") {
                self.comment();
            } else if self.rest[hashes..].starts_with('"') {
                self.text(hashes);
            } else if hashes > 0 && self.rest[hashes..].starts_with('/') {
                self.regex(hashes);
            } else if next == '`' {
                self.blank(1);
            } else {
                self.out.push(next);
                self.rest = &self.rest[next.len_utf8()..];
                match next {
                    '(' => open += 1,
                    ')' if open == 0 => return,
                    ')' => open -= 1,
                    _ => {}
                }
            }
        }
    }

    /// A comment can have others in it.
    fn comment(&mut self) {
        self.blank(2);
        while !self.rest.is_empty() && !self.rest.starts_with("*/") {
            if self.rest.starts_with("/*") {
                self.comment();
            } else {
                self.blank_one();
            }
        }
        self.blank(2);
    }

    /// `"a"`, `#"a"#` or a text of several lines, with values such as `\(name)` in it.
    fn text(&mut self, hashes: usize) {
        let hash = "#".repeat(hashes);
        let has_lines = self.rest[hashes..].starts_with("\"\"\"");
        let quote = if has_lines { "\"\"\"" } else { "\"" };
        let (end, escape) = (format!("{quote}{hash}"), format!("\\{hash}"));
        self.blank(end.len());
        while !self.rest.is_empty() && !self.rest.starts_with(&end) {
            if !has_lines && self.rest.starts_with('\n') {
                return;
            }
            if self.rest.starts_with(&escape) {
                self.blank(escape.len());
                if self.rest.starts_with('(') {
                    self.blank(1);
                    self.code();
                    continue;
                }
            }
            self.blank_one();
        }
        self.blank(end.len());
    }

    /// `#/a"b/#`
    fn regex(&mut self, hashes: usize) {
        let end = format!("/{}", "#".repeat(hashes));
        self.blank(end.len());
        self.blank(self.rest.find(&end).unwrap_or(self.rest.len()));
        self.blank(end.len());
    }

    fn blank_one(&mut self) {
        self.blank(self.rest.chars().next().map_or(0, char::len_utf8));
    }

    /// Write spaces for this number of bytes.
    fn blank(&mut self, length: usize) {
        let (blank, rest) = self.rest.split_at(length.min(self.rest.len()));
        let blank = blank.chars().map(|it| if it == '\n' { it } else { ' ' });
        self.out.extend(blank);
        self.rest = rest;
    }
}

#[test]
fn the_schema_of_an_old_macro_is_read_from_the_code() {
    let code = "\
@AssistantEnum(schema: .photos.filterType) enum First {}
// @AssistantIntent(schema: .photos.search)
@AssistantIntent(
    schema: .photos . `openAsset` // Not .photos.search
)
@available(iOS 18, *) // @AssistantIntent(schema: .photos.search)
struct Second: AppIntent { @AssistantIntent(schema: .mail.a) struct Third {} }
struct Fourth {}
@AssistantEnum(schema: .photos.albumType)
/* not @AssistantEnum(schema: .photos.filterType) /* or .photos */ any more */
enum Fifth { case a }
@AssistantEntity(schema: .photos.album)
@available(*, deprecated, message: \"see https://a.b) \\(\"{\") \\\" {\") struct Sixth {}
struct SeventhMore {}; @AssistantIntent(schema: .photos.search) struct Seventh {}
@AssistantIntent(schema: .mail.b) struct EighthMore {}; @AssistantIntent(schema: .mail.c) struct Eighth {}
@AssistantIntent(schema: .mail.d) struct\n`Ninth` {}
let text = #\"\"\"
    @AssistantIntent(schema: .mail.e) \"#\"
    \"\"\"#
let one = \"not closed
struct Tenth {}
struct Eleventh {}
#if !DEBUG
@AssistantIntent(schema: .mail.f)
#else
@AssistantIntent(schema: .mail.g)
#endif
struct Twelfth {}
let regex = #/a/*b\"{/#; @AssistantIntent(schema: AssistantSchemas.IntentSchema.mail.h) struct Last {}
";
    let read = |line, name, kind| schema_in_code(code, (line, name), &format!("@Assistant{kind}("));
    for (line, name, kind, schema) in [
        (1, "First", "Enum", Some("photos.filterType")),
        (1, "First", "Intent", None),
        (7, "Second", "Intent", Some("photos.openAsset")),
        (7, "Third", "Intent", Some("mail.a")),
        (8, "Fourth", "Intent", None),
        (11, "Fifth", "Enum", Some("photos.albumType")),
        (13, "Sixth", "Entity", Some("photos.album")),
        (14, "Seventh", "Intent", Some("photos.search")),
        (14, "SeventhMore", "Intent", None),
        (15, "Eighth", "Intent", Some("mail.c")),
        (15, "EighthMore", "Intent", Some("mail.b")),
        (17, "Ninth", "Intent", Some("mail.d")),
        (22, "Tenth", "Intent", None),
        (23, "Eleventh", "Intent", None),
        (29, "Twelfth", "Intent", Some("mail.f")),
        (30, "Last", "Intent", Some("mail.h")),
        (31, "Later", "Intent", None),
    ] {
        assert_eq!(read(line, name, kind).as_deref(), schema, "{name}");
    }
}

#[test]
fn a_schema_has_what_the_table_says() {
    let it = Schema::find(Kind::Intent, "photos.updateAlbum").unwrap();
    assert_eq!(it.system_name, "UpdateMediaAlbumIntent");
    assert_eq!(it.trait_of_target(), Some("entityUpdating"));
    assert_eq!(it.protocols().count(), 0);
    let it = Schema::find(Kind::Intent, "phone.startCall").unwrap();
    let protocols: Vec<_> = it.protocols().collect();
    assert_eq!(protocols, ["AudioPlaybackIntent", "AudioRecordingIntent"]);
    let it = Schema::find(Kind::Intent, "photos.updateAlbum").unwrap();
    assert!(it.has_property("name") && !it.has_property("nam"));
    assert!(!it.has_default("name") && !it.has_default("target"));
    // The table has the kinds of files of both parameters.
    let it = Schema::find(Kind::Intent, "reminders.createReminder").unwrap();
    assert!(it.has_default("images"));
    assert_eq!(
        it.parts().find(|it| it.name == "images").unwrap().files,
        "image"
    );
    let it = Schema::find(Kind::Intent, "notes.updateNote").unwrap();
    assert!(it.has_property("attachments") && !it.has_default("attachments"));
    let it = Schema::find(Kind::Entity, "audio.song").unwrap();
    assert_eq!(it.spotlight_key("albumTitle"), Some("album"));
    assert_eq!(it.spotlight_key("artists"), None);
    assert!(Schema::find(Kind::Enum, "audio.song").is_none());
}
