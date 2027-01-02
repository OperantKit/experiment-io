//! The interface between a session and its apparatus: the responses that come
//! in, the named outputs that are switched on and off, and the state of the
//! link between host and apparatus.
//!
//! An apparatus here has inputs and outputs and nothing else. What an output
//! stands for in an experiment, and when it is operated, is decided by the code
//! that calls [`Apparatus`]. This crate has no dependencies and talks to no
//! device by itself; [`ScriptedApparatus`] stands in for one.
//!
//! ```
//! use experiment_io::{
//!     Apparatus, ApparatusEvent, ApparatusInfo, Clock, ManualClock, OutputCommand,
//!     ResponseSample, ScriptedApparatus,
//! };
//!
//! # fn main() -> Result<(), experiment_io::PortError> {
//! let info = ApparatusInfo {
//!     inputs: vec!["lever".into()],
//!     outputs: vec!["house_light".into(), "feeder".into()],
//! };
//! let press = ResponseSample { input: 0, device_time: None, seq: None };
//! let mut apparatus =
//!     ScriptedApparatus::new(info, vec![(1.5, ApparatusEvent::Response(press))]);
//! let mut clock = ManualClock(0.0);
//!
//! apparatus.open(&mut clock)?;
//! apparatus.set_output(clock.now(), 0, OutputCommand::On)?;
//! clock.wait(2.0);
//! let mut events = Vec::new();
//! apparatus.poll(clock.now(), &mut events)?;
//! assert_eq!(events, [ApparatusEvent::Response(press)]);
//!
//! apparatus.set_output(clock.now(), 1, OutputCommand::Pulse { seconds: 3.0 })?;
//! let sent: Vec<_> = apparatus.commands().iter().map(|c| (c.time, c.output)).collect();
//! assert_eq!(sent, [(0.0, 0), (2.0, 1)]);
//! # Ok(())
//! # }
//! ```

#![forbid(unsafe_code)]
#![warn(missing_docs)]

#[cfg(doctest)]
#[doc = include_str!("../../../docs/en/apparatus-interface.md")]
struct InterfaceDoctests;

#[cfg(doctest)]
#[doc = include_str!("../../../docs/ja/apparatus-interface.md")]
struct InterfaceJaDoctests;

mod apparatus;
mod clock;
mod scripted;
mod sync_pulses;

pub use apparatus::{
    Apparatus, ApparatusEvent, ApparatusInfo, DecidingApparatus, Operation, OutputCommand,
    PortError, Program, ResponseSample,
};
pub use clock::{Clock, HostClock, ManualClock};
pub use scripted::{CommandRecord, ScriptedApparatus};
pub use sync_pulses::{SyncPulseMode, SyncPulses};
