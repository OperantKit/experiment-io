//! The clock of the host and the clock that is moved by hand.

use experiment_io::{Clock, HostClock, ManualClock};

#[test]
fn a_manual_clock_moves_by_what_it_waits() {
    let mut clock = ManualClock(10.0);
    assert_eq!(clock.now(), 10.0);
    clock.wait(0.5);
    clock.wait(0.0);
    assert_eq!(clock.now(), 10.5);
}

#[test]
fn the_host_clock_starts_at_zero_and_waits_at_least_as_long_as_told() {
    let mut clock = HostClock::new();
    let start = clock.now();
    assert!((0.0..1.0).contains(&start), "{start}");
    clock.wait(0.02);
    let end = clock.now();
    assert!(end - start >= 0.02, "{start} to {end}");
}

#[test]
fn no_clock_goes_back() {
    for seconds in [-1.0, f64::NEG_INFINITY, f64::NAN] {
        let mut manual = ManualClock(3.0);
        manual.wait(seconds);
        assert_eq!(manual.now(), 3.0);

        let mut host = HostClock::new();
        let before = host.now();
        host.wait(seconds);
        assert!(host.now() >= before);
    }
}
