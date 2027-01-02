//! The settings and the intervals of sync pulses, compared with those of the
//! Python package in `tests/fixtures/sync_pulses.tsv` of this repository.

use experiment_io::{SyncPulseMode, SyncPulses};

const REFERENCE: &str = include_str!("../../../tests/fixtures/sync_pulses.tsv");

struct Case {
    settings: SyncPulses,
    sum: String,
    first: Vec<u64>,
}

fn cases() -> Vec<Case> {
    REFERENCE
        .lines()
        .skip(1)
        .map(|line| {
            let fields: Vec<&str> = line.split('\t').collect();
            let [mode, interval, width, seed, sum, first] = fields[..] else {
                panic!("not six fields: {line}");
            };
            Case {
                settings: SyncPulses {
                    mode: match mode {
                        "random" => SyncPulseMode::Random,
                        "fixed" => SyncPulseMode::Fixed,
                        other => panic!("unknown mode {other}"),
                    },
                    interval: interval.parse().unwrap(),
                    width: width.parse().unwrap(),
                    seed: seed.parse().unwrap(),
                },
                sum: sum.to_owned(),
                first: first
                    .split_whitespace()
                    .filter(|n| *n != "-") // refused
                    .map(|n| n.parse().unwrap())
                    .collect(),
            }
        })
        .collect()
}

#[test]
fn the_same_settings_are_refused_as_in_python() {
    let refused = cases().iter().filter(|c| c.sum == "refused").count();
    assert!(refused > 0 && refused < cases().len());
    for case in cases() {
        let answer = case.settings.check();
        assert_eq!(
            answer.is_err(),
            case.sum == "refused",
            "{:?}: {answer:?}",
            case.settings
        );
        assert_eq!(answer.err(), case.settings.intervals_us().err());
    }
}

#[test]
fn the_intervals_are_those_python_draws() {
    for case in cases().iter().filter(|c| c.sum != "refused") {
        let first: Vec<u64> = case
            .settings
            .intervals_us()
            .unwrap()
            .take(case.first.len())
            .collect();
        assert_eq!(first, case.first, "{:?}", case.settings);
        let sum: u64 = case.settings.intervals_us().unwrap().take(10_000).sum();
        assert_eq!(sum.to_string(), case.sum, "{:?}", case.settings);
    }
}

#[test]
fn a_refusal_names_the_setting() {
    let good = SyncPulses {
        mode: SyncPulseMode::Random,
        interval: 5.0,
        width: 0.05,
        seed: 7,
    };
    assert_eq!(good.check(), Ok(()));
    let message = |settings: SyncPulses| settings.check().unwrap_err();
    assert!(message(SyncPulses { width: 0.0, ..good }).starts_with("width"));
    assert!(message(SyncPulses {
        interval: 2000.0,
        ..good
    })
    .starts_with("interval"));
    assert!(message(SyncPulses {
        interval: 0.9,
        ..good
    })
    .starts_with("the shortest interval"));
}
