// Copyright (c) 2026 Matin Zadeh Dolatabad, MIT. The licence is in ../../../../NOTICE.
// From crates/paron/src/app_intents/names.rs of Paron,
// https://github.com/matinzd/paron, commit
// defc047c2bfca0e5990999f8f297b9ccb4e792e0.
//! The title that Apple's tool makes from the name of a property without one.

/// `noteText` is "Note Text". The rules for digits and for a row of capitals are the ones of Apple's
/// tool, also where the result looks odd.
pub(super) fn title(name: &str) -> String {
    if name.contains('_') {
        let words: Vec<_> = name.split('_').filter(|it| !it.is_empty()).collect();
        return match words[..] {
            [] => name.to_string(),
            [only] => only.to_string(),
            _ => join(words.into_iter().map(capitalized)),
        };
    }
    let letters: Vec<_> = name.chars().collect();
    let mut words = vec![String::new()];
    for (place, letter) in letters.iter().enumerate() {
        if starts_word(&letters, place) {
            words.push(String::new());
        }
        words.last_mut().expect("there is a word").push(*letter);
    }
    join(words.into_iter().map(|word| {
        if word.chars().all(char::is_uppercase) {
            word
        } else {
            capitalized(&word)
        }
    }))
}

fn starts_word(letters: &[char], place: usize) -> bool {
    let Some(before) = place.checked_sub(1).map(|it| letters[it]) else {
        return false;
    };
    let letter = letters[place];
    if letter.is_numeric() {
        before.is_lowercase()
    } else if letter.is_uppercase() && before.is_uppercase() {
        // The last capital of "HTTPServer". It needs two more characters after it.
        matches!(letters[place + 1..], [next, _, ..] if !next.is_uppercase())
    } else {
        letter.is_uppercase() || before.is_numeric()
    }
}

/// Each letter that does not follow a letter is a capital, and the others are not.
fn capitalized(word: &str) -> String {
    let mut out = String::new();
    let mut is_first = true;
    for letter in word.chars() {
        match letter {
            _ if !is_first => out.extend(letter.to_lowercase()),
            // A capital, or a letter such as `ǅ`.
            _ if !letter.to_lowercase().eq([letter]) => out.push(letter),
            'ǆ' => out.push('ǅ'),
            'ǉ' => out.push('ǈ'),
            'ǌ' => out.push('ǋ'),
            'ǳ' => out.push('ǲ'),
            'ŉ' => out.push_str("ʼN"),
            _ => {
                // The capital of `ß` is `Ss` here.
                let mut capital = letter.to_uppercase();
                out.extend(capital.next());
                out.extend(capital.flat_map(char::to_lowercase));
            }
        }
        is_first = !letter.is_alphabetic();
    }
    out
}

fn join(words: impl Iterator<Item = String>) -> String {
    words.collect::<Vec<_>>().join(" ")
}
