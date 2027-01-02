use std::time::{Duration, Instant};

/// The clock of a session, in seconds. It never goes back.
pub trait Clock {
    /// The current time.
    fn now(&mut self) -> f64;
    /// Wait for `seconds`. A clock that is moved by hand moves by that much.
    /// A time that is not above zero is no wait.
    fn wait(&mut self, seconds: f64);
}

/// The monotonic clock of the host. It reads zero when it is made.
#[derive(Debug)]
pub struct HostClock(Instant);

impl HostClock {
    /// A clock that starts now. Take every time of one session from one clock.
    pub fn new() -> Self {
        Self(Instant::now())
    }
}

impl Default for HostClock {
    fn default() -> Self {
        Self::new()
    }
}

impl Clock for HostClock {
    fn now(&mut self) -> f64 {
        self.0.elapsed().as_secs_f64()
    }

    fn wait(&mut self, seconds: f64) {
        if seconds > 0.0 {
            // The conversion fails only for a time longer than any wait.
            std::thread::sleep(Duration::try_from_secs_f64(seconds).unwrap_or(Duration::MAX));
        }
    }
}

/// A clock that moves only when told to, for tests and simulations. The field
/// is the current time.
#[derive(Debug, Clone, PartialEq)]
pub struct ManualClock(pub f64);

impl Clock for ManualClock {
    fn now(&mut self) -> f64 {
        self.0
    }

    fn wait(&mut self, seconds: f64) {
        if seconds > 0.0 {
            self.0 += seconds;
        }
    }
}
