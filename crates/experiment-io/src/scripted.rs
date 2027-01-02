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
/// - From a [`LinkDown`](ApparatusEvent::LinkDown) to the next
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
    script: Vec<(f64, ApparatusEvent)>,
    /// What happened and was not polled yet.
    arrived: Vec<ApparatusEvent>,
    /// The outputs on links that are down.
    down: Vec<usize>,
    commands: Vec<CommandRecord>,
}

impl ScriptedApparatus {
    /// An apparatus to which each event happens at the session time beside it.
    /// Events of one time arrive in the order of the list.
    pub fn new(info: ApparatusInfo, mut script: Vec<(f64, ApparatusEvent)>) -> Self {
        script.sort_by(|a, b| a.0.total_cmp(&b.0));
        Self {
            info,
            script,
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
        for (at, event) in std::mem::take(&mut self.script) {
            let waits = at > now
                || match &event {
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
                self.script.push((at, event));
            } else {
                self.arrive(event);
            }
        }
    }

    fn arrive(&mut self, event: ApparatusEvent) {
        match &event {
            ApparatusEvent::LinkDown { outputs, .. } => self.down.extend_from_slice(outputs),
            ApparatusEvent::LinkUp { outputs, .. } => {
                self.down.retain(|output| !outputs.contains(output));
            }
            _ => {}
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
            .enumerate()
            .find_map(|(i, (at, event))| match event {
                ApparatusEvent::LinkDown { outputs, cause, .. }
                    if *at <= now && outputs.contains(&output) =>
                {
                    Some((i, cause.clone()))
                }
                _ => None,
            });
        let Some((i, cause)) = failure else {
            return Ok(());
        };
        let (_, event) = self.script.remove(i);
        self.arrive(event);
        self.advance(now); // the link may be open again already
        Err(PortError::WriteFailed { cause })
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
