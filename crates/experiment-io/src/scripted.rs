use std::collections::VecDeque;

use crate::{Apparatus, ApparatusEvent, ApparatusInfo, Clock, Operation, OutputCommand, PortError};

/// One call of [`Apparatus::set_output`] on a [`ScriptedApparatus`].
#[derive(Debug, Clone, PartialEq)]
pub struct CommandRecord {
    /// The session time of the call.
    pub time: f64,
    /// The output.
    pub output: usize,
    /// The command.
    pub command: OutputCommand,
    /// What the call returned. The output changed only if this is `Ok`.
    pub result: Result<(), PortError>,
}

/// An apparatus without hardware: its events come from a list, and it keeps
/// every command with the time of the call.
///
/// Links fail and come back as the script says:
///
/// - From the time of a [`LinkDown`](ApparatusEvent::LinkDown), polled or not,
///   until [`Apparatus::poll`] hands over the next
///   [`LinkUp`](ApparatusEvent::LinkUp), a command to one of its outputs is
///   answered with [`PortError::Down`].
/// - A `LinkDown` in writing is noticed only by a command. It waits for the
///   first one to one of its outputs, which is answered with
///   [`PortError::WriteFailed`], and a `LinkUp` of the same outputs waits
///   behind it.
///
/// Sync pulses are events of the script; their times come from
/// [`SyncPulses::intervals_us`](crate::SyncPulses::intervals_us).
#[derive(Debug, Clone)]
pub struct ScriptedApparatus {
    info: ApparatusInfo,
    /// What has not happened yet, in the order of time.
    script: VecDeque<(f64, ApparatusEvent)>,
    /// What happened and was not polled yet.
    arrived: Vec<ApparatusEvent>,
    /// The outputs on links that are down, or whose return was not polled yet.
    down: Vec<usize>,
    commands: Vec<CommandRecord>,
}

impl ScriptedApparatus {
    /// An apparatus to which each event happens at the session time beside it.
    /// Events of one time arrive in the order of the list. An input or output
    /// that `info` does not have is dropped, as [`Apparatus::poll`] says.
    pub fn new(info: ApparatusInfo, mut script: Vec<(f64, ApparatusEvent)>) -> Self {
        script.retain_mut(|(_, event)| keep_known(&info, event));
        script.sort_by(|a, b| a.0.total_cmp(&b.0));
        Self {
            info,
            script: script.into(),
            arrived: Vec::new(),
            down: Vec::new(),
            commands: Vec::new(),
        }
    }

    /// Every call of [`Apparatus::set_output`], in order.
    pub fn commands(&self) -> &[CommandRecord] {
        &self.commands
    }

    /// Let everything up to `now` happen, except failures in writing and what
    /// waits behind them.
    fn advance(&mut self, now: f64) {
        let mut unnoticed = Vec::new();
        let mut waiting = Vec::new();
        while self.script.front().is_some_and(|(at, _)| *at <= now) {
            let Some((at, event)) = self.script.pop_front() else {
                break;
            };
            let waits = match &event {
                ApparatusEvent::LinkDown {
                    outputs,
                    operation: Operation::Write,
                    ..
                } => {
                    unnoticed.extend_from_slice(outputs);
                    true
                }
                ApparatusEvent::LinkUp { outputs, .. } => {
                    let before = unnoticed.len();
                    unnoticed.retain(|output| !outputs.contains(output));
                    unnoticed.len() < before
                }
                _ => false,
            };
            if waits {
                waiting.push((at, event));
            } else {
                self.arrive(event);
            }
        }
        for entry in waiting.into_iter().rev() {
            self.script.push_front(entry);
        }
    }

    fn arrive(&mut self, event: ApparatusEvent) {
        if let ApparatusEvent::LinkDown { outputs, .. } = &event {
            self.down.extend_from_slice(outputs);
        }
        self.arrived.push(event);
    }

    fn send(&mut self, now: f64, output: usize) -> Result<(), PortError> {
        if output >= self.info.outputs.len() {
            return Err(PortError::Unsupported(format!("output {output}")));
        }
        self.advance(now);
        if self.down.contains(&output) {
            return Err(PortError::Down);
        }
        // What is still due is a failure in writing, or waits behind one.
        let failure = self
            .script
            .iter()
            .take_while(|(at, _)| *at <= now)
            .enumerate()
            .find_map(|(i, (_, event))| match event {
                ApparatusEvent::LinkDown { outputs, cause, .. } if outputs.contains(&output) => {
                    Some((i, cause.clone()))
                }
                _ => None,
            });
        let Some((i, cause)) = failure else {
            return Ok(());
        };
        if let Some((_, event)) = self.script.remove(i) {
            self.arrive(event);
        }
        Err(PortError::WriteFailed { cause })
    }
}

/// Leave only the inputs and outputs of `info` in `event`, and say whether it is
/// still about any.
fn keep_known(info: &ApparatusInfo, event: &mut ApparatusEvent) -> bool {
    match event {
        ApparatusEvent::Response(sample) => sample.input < info.inputs.len(),
        ApparatusEvent::OutputEdge { output, .. } => *output < info.outputs.len(),
        ApparatusEvent::LinkDown {
            inputs, outputs, ..
        }
        | ApparatusEvent::LinkUp { inputs, outputs } => {
            inputs.retain(|input| *input < info.inputs.len());
            outputs.retain(|output| *output < info.outputs.len());
            !(inputs.is_empty() && outputs.is_empty())
        }
        _ => true,
    }
}

impl Apparatus for ScriptedApparatus {
    fn info(&self) -> &ApparatusInfo {
        &self.info
    }

    /// Discards the events of the script before the time of `clock`.
    fn open(&mut self, clock: &mut dyn Clock) -> Result<(), PortError> {
        let now = clock.now();
        self.script.retain(|(at, _)| *at >= now);
        self.arrived.clear();
        self.down.clear();
        Ok(())
    }

    fn poll(&mut self, now: f64, events: &mut Vec<ApparatusEvent>) -> Result<(), PortError> {
        self.advance(now);
        for event in &self.arrived {
            match event {
                // Again, for a link that failed once more after its return.
                ApparatusEvent::LinkDown { outputs, .. } => self.down.extend_from_slice(outputs),
                ApparatusEvent::LinkUp { outputs, .. } => {
                    self.down.retain(|output| !outputs.contains(output));
                }
                _ => {}
            }
        }
        events.append(&mut self.arrived);
        Ok(())
    }

    fn set_output(
        &mut self,
        now: f64,
        output: usize,
        command: OutputCommand,
    ) -> Result<(), PortError> {
        let result = self.send(now, output);
        self.commands.push(CommandRecord {
            time: now,
            output,
            command,
            result: result.clone(),
        });
        result
    }

    /// Changes nothing.
    fn close(&mut self) {}
}
