const MIN_S: f64 = 0.001;
const MAX_S: f64 = 1000.0;

fn to_us(seconds: f64) -> u64 {
    (seconds * 1e6 + 0.5) as u64
}

/// How the intervals between sync pulses are chosen.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SyncPulseMode {
    /// Uniform from 0.1 to 1.9 times the mean, so that the order of the
    /// intervals tells which pulse is which.
    Random,
    /// Always the same.
    Fixed,
}

/// The sync pulses an apparatus is to send to other recording devices during a
/// session. They have no part in what the session does.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct SyncPulses {
    /// How the intervals are chosen.
    pub mode: SyncPulseMode,
    /// Seconds from one onset to the next: the mean when random. The first
    /// pulse comes one interval after the start.
    pub interval: f64,
    /// Seconds each pulse is on.
    pub width: f64,
    /// Sets the random intervals.
    pub seed: u32,
}

impl SyncPulses {
    /// Whether an apparatus can follow these settings, and why not.
    ///
    /// `width` and `interval` must be from 0.001 to 1000 s, and the shortest
    /// interval at least two widths.
    pub fn check(&self) -> Result<(), String> {
        for (name, value) in [("width", self.width), ("interval", self.interval)] {
            // Refuses NaN too.
            if !(MIN_S..=MAX_S).contains(&value) {
                return Err(format!(
                    "{name} must be from {MIN_S} to {MAX_S} s, got {value}"
                ));
            }
        }
        let shortest = self.shortest_us();
        if shortest < 2 * to_us(self.width) {
            return Err(format!(
                "the shortest interval ({} s) must be at least two widths (2 x {} s)",
                shortest as f64 / 1e6,
                self.width
            ));
        }
        Ok(())
    }

    fn shortest_us(&self) -> u64 {
        match self.mode {
            SyncPulseMode::Random => to_us(self.interval) / 10,
            SyncPulseMode::Fixed => to_us(self.interval),
        }
    }

    /// The intervals in microseconds, without an end.
    ///
    /// The Python package and a device that follows the same rule draw the same
    /// ones from the same settings. An error is that of [`SyncPulses::check`].
    pub fn intervals_us(&self) -> Result<impl Iterator<Item = u64>, String> {
        self.check()?;
        let mode = self.mode;
        let interval = to_us(self.interval);
        let shortest = self.shortest_us();
        let span = 2 * (interval - shortest) + 1;
        let mut state = u64::from(self.seed);
        Ok(std::iter::from_fn(move || {
            if mode == SyncPulseMode::Fixed {
                return Some(interval);
            }
            // SplitMix64. Its upper 32 bits are scaled to the range in
            // integers, so that a device can draw the same intervals.
            state = state.wrapping_add(0x9E37_79B9_7F4A_7C15);
            let mut z = state;
            z = (z ^ (z >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
            z = (z ^ (z >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
            z ^= z >> 31;
            Some(shortest + (((z >> 32) * span) >> 32))
        }))
    }
}
