use std::fmt;

use crate::{Clock, SyncPulses};

/// What an apparatus has. Inputs and outputs are referred to by their position
/// in these lists.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ApparatusInfo {
    /// Where responses are made: levers, keys.
    pub inputs: Vec<String>,
    /// What can be switched on and off: feeders, lights, tones.
    pub outputs: Vec<String>,
}

/// One response.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct ResponseSample {
    /// The input it was made on.
    pub input: usize,
    /// The time the apparatus gave it, on its own clock.
    pub device_time: Option<f64>,
    /// The number the apparatus gave the message.
    pub seq: Option<u64>,
}

/// A command for an output.
#[derive(Debug, Clone, Copy, PartialEq)]
pub enum OutputCommand {
    /// Switch on, until told otherwise.
    On,
    /// Switch off.
    Off,
    /// Switch on; the apparatus itself switches off again.
    Pulse {
        /// How long the output stays on.
        seconds: f64,
    },
}

/// What was being done when a link failed.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Operation {
    /// Reading from the apparatus.
    Read,
    /// Writing to it.
    Write,
}

/// What comes from an apparatus. Events are handed over in the order in which
/// they arrived.
#[derive(Debug, Clone, PartialEq)]
pub enum ApparatusEvent {
    /// A response was made.
    Response(ResponseSample),
    /// The link that carries these inputs and outputs failed. It is being
    /// opened again.
    LinkDown {
        /// The inputs on the link.
        inputs: Vec<usize>,
        /// The outputs on the link.
        outputs: Vec<usize>,
        /// What failed.
        operation: Operation,
        /// Why, in the words of the system.
        cause: String,
    },
    /// The link that carries these inputs and outputs works again.
    LinkUp {
        /// The inputs on the link.
        inputs: Vec<usize>,
        /// The outputs on the link.
        outputs: Vec<usize>,
    },
    /// The onset of a sync pulse.
    SyncPulse {
        /// The number of the pulse, from 1.
        id: u64,
        /// The onset, on the clock of the apparatus.
        device_time: f64,
        /// The number the apparatus gave the message.
        seq: Option<u64>,
    },
    /// The apparatus reported that it could not do something.
    Fault {
        /// A short name of the fault.
        code: String,
        /// The fault in words.
        message: String,
    },
    /// The apparatus switched an output by itself. Like the events below, it
    /// comes only from a [`DecidingApparatus`].
    OutputEdge {
        /// The output.
        output: usize,
        /// Whether it is on now.
        on: bool,
        /// When, on the clock of the apparatus.
        device_time: f64,
        /// The number the apparatus gave the message.
        seq: Option<u64>,
    },
    /// The apparatus started its program again, after it had stopped or
    /// restarted. The first start is not an event but what
    /// [`DecidingApparatus::start`] returns.
    RunStarted {
        /// When, on the clock of the apparatus.
        device_time: f64,
        /// The number the apparatus gave the message.
        seq: Option<u64>,
    },
    /// The apparatus stopped its program.
    RunStopped {
        /// When, on the clock of the apparatus.
        device_time: f64,
        /// The number the apparatus gave the message.
        seq: Option<u64>,
        /// How often it operated the output of the program.
        pulses: Option<u64>,
    },
    /// The answer to [`DecidingApparatus::request_report`].
    Report {
        /// How often it operated the output of the program.
        pulses: Option<u64>,
        /// The report as the apparatus sent it.
        text: String,
    },
}

/// Why an apparatus did not do what was asked.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum PortError {
    /// The link is down and nothing was sent.
    Down,
    /// Sending failed on the way. The command may have arrived.
    WriteFailed {
        /// Why, in the words of the system.
        cause: String,
    },
    /// The link failed and there is no way to open it again. The session
    /// cannot go on.
    Lost {
        /// What failed.
        operation: Operation,
        /// Why, in the words of the system.
        cause: String,
    },
    /// The apparatus did not answer.
    NoReply {
        /// What it was asked.
        to: &'static str,
    },
    /// The apparatus refused.
    Refused {
        /// A short name of the reason.
        code: String,
        /// The reason in words.
        message: String,
    },
    /// This apparatus has no such input, output or operation.
    Unsupported(String),
}

impl fmt::Display for PortError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Down => write!(f, "the link to the apparatus is down; nothing was sent"),
            Self::WriteFailed { cause } => write!(f, "writing to the apparatus failed: {cause}"),
            Self::Lost { operation, cause } => {
                let doing = match operation {
                    Operation::Read => "reading from",
                    Operation::Write => "writing to",
                };
                write!(f, "the apparatus was lost while {doing} it: {cause}")
            }
            Self::NoReply { to } => write!(f, "the apparatus did not answer {to}"),
            Self::Refused { code, message } => {
                write!(f, "the apparatus refused: {code}: {message}")
            }
            Self::Unsupported(what) => write!(f, "this apparatus does not support {what}"),
        }
    }
}

impl std::error::Error for PortError {}

/// An apparatus as the host sees it. The host decides when an output is
/// switched.
pub trait Apparatus {
    /// What the apparatus has.
    fn info(&self) -> &ApparatusInfo;

    /// Begin a session: discard what arrived before, and wait until the
    /// apparatus is ready.
    fn open(&mut self, clock: &mut dyn Clock) -> Result<(), PortError>;

    /// Append what has arrived to `events`, in the order in which it arrived.
    /// Does not wait. `now` is the current time of the session's clock.
    ///
    /// A failed link that is being opened again is not an error but
    /// [`ApparatusEvent::LinkDown`], after everything that arrived before it.
    ///
    /// With an error nothing is appended. What arrived before a failure that
    /// ends the session is handed over first, with `Ok`, and the next call
    /// returns [`PortError::Lost`].
    ///
    /// Every input and output in an event is a position in [`Apparatus::info`].
    /// A message about any other is dropped. The events of a link name only the
    /// inputs and outputs in `info`, and are dropped when there is none.
    fn poll(&mut self, now: f64, events: &mut Vec<ApparatusEvent>) -> Result<(), PortError>;

    /// Switch an output. `now` is the current time of the session's clock.
    /// Call [`Apparatus::poll`] with the same time first: a link that works again
    /// is used only after `poll` has handed over its return.
    ///
    /// After [`PortError::Down`] and [`PortError::WriteFailed`] the session goes
    /// on, and the command is not sent again later. The
    /// [`ApparatusEvent::LinkDown`] of that link was handed over before, or the
    /// next [`Apparatus::poll`] hands it over, after everything that arrived
    /// before the failure. Commands to the outputs of a failed link return
    /// `Down` until `poll` hands over its [`ApparatusEvent::LinkUp`], even if
    /// the link works again earlier.
    ///
    /// So a session that gets one of these two errors calls `poll` once more
    /// and logs what comes before it logs the command that was not carried out.
    /// Its log then has the order in which things happened: the responses that
    /// arrived before, the failure of the link, the command.
    fn set_output(
        &mut self,
        now: f64,
        output: usize,
        command: OutputCommand,
    ) -> Result<(), PortError>;

    /// Ask for sync pulses during the session that is about to begin.
    ///
    /// Call it after [`Apparatus::open`] and before the session begins: before
    /// [`DecidingApparatus::start`] when the apparatus decides, and before the
    /// first [`Apparatus::poll`] when the host does. Settings that do not pass
    /// [`SyncPulses::check`] are answered with [`PortError::Refused`], and an
    /// apparatus that sends no sync pulses answers [`PortError::Unsupported`].
    fn request_sync_pulses(
        &mut self,
        _pulses: &SyncPulses,
        _clock: &mut dyn Clock,
    ) -> Result<(), PortError> {
        Err(PortError::Unsupported("sync pulses".into()))
    }

    /// End the session and release the apparatus.
    fn close(&mut self);
}

/// A rule that an apparatus follows by itself, and what it operates.
#[derive(Debug, Clone, PartialEq)]
pub struct Program {
    /// The rule, in a form that only the apparatus reads.
    pub rule: String,
    /// The output it operates.
    pub output: usize,
    /// How long the output stays on each time.
    pub pulse_seconds: f64,
    /// The apparatus stops by itself after this many times.
    pub stop_after_pulses: u64,
}

/// An apparatus that can decide by itself when to switch an output. The host
/// then only listens.
pub trait DecidingApparatus: Apparatus {
    /// Hand over the program. Returns the name the firmware gives itself.
    fn load(
        &mut self,
        program: &Program,
        clock: &mut dyn Clock,
    ) -> Result<Option<String>, PortError>;

    /// Start the program. Returns the time on the clock of the apparatus and
    /// the number of that message.
    fn start(&mut self, clock: &mut dyn Clock) -> Result<(f64, Option<u64>), PortError>;

    /// Stop the program.
    fn stop(&mut self) -> Result<(), PortError>;

    /// Ask for a report. It arrives as [`ApparatusEvent::Report`].
    fn request_report(&mut self) -> Result<(), PortError>;
}
