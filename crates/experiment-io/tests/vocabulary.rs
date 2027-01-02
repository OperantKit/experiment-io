//! This crate names what an apparatus has and does. What an output stands for
//! in an experiment belongs to the code that uses it, so the words for that do
//! not occur here.

use std::fs;
use std::path::Path;

fn sources(directory: &Path, found: &mut Vec<(String, String)>) {
    for entry in fs::read_dir(directory).unwrap() {
        let path = entry.unwrap().path();
        if path.is_dir() {
            sources(&path, found);
        } else if path.extension().is_some_and(|e| e == "rs" || e == "toml") {
            let text = fs::read_to_string(&path).unwrap().to_lowercase();
            found.push((path.display().to_string(), text));
        }
    }
}

#[test]
fn no_word_for_the_role_of_an_output() {
    let mut found = Vec::new();
    sources(Path::new(env!("CARGO_MANIFEST_DIR")), &mut found);
    assert!(
        found.len() > 5,
        "only {} files were read from the crate",
        found.len()
    );
    // In two parts, so that this file passes too.
    for word in [concat!("reinf", "orc"), concat!("sched", "ule")] {
        for (path, text) in &found {
            assert!(!text.contains(word), "{path} has the word {word:?}");
        }
    }
}
