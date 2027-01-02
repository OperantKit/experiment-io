//! A session in which the apparatus decides, on a small board written here
//! against `DecidingApparatus`.

use std::collections::VecDeque;

use experiment_io::{
    Apparatus, ApparatusEvent, ApparatusInfo, Clock, DecidingApparatus, ManualClock, OutputCommand,
    PortError, Program, ResponseSample, SyncPulseMode, SyncPulses,
};

/// What the clock of the board reads when the host's reads zero.
const AHEAD: f64 = 100.0;

/// Operates its feeder after every n-th response; the rule is that number.
struct Board {
    info: ApparatusInfo,
    responses: VecDeque<f64>,
    program: Option<(u64, Program)>,
    running: bool,
    count: u64,
    pulses: u64,
    off_at: Option<f64>,
    sync: Option<Box<dyn Iterator<Item = u64>>>,
    sync_at: Option<f64>,
    sync_id: u64,
    seq: u64,
    sent: Vec<ApparatusEvent>,
}

impl Board {
    fn new(responses: &[f64]) -> Self {
        Self {
            info: ApparatusInfo {
                inputs: vec!["lever".into()],
                outputs: vec!["feeder".into()],
            },
            responses: responses.iter().copied().collect(),
            program: None,
            running: false,
            count: 0,
            pulses: 0,
            off_at: None,
            sync: None,
            sync_at: None,
            sync_id: 0,
            seq: 0,
            sent: Vec::new(),
        }
    }

    fn number(&mut self) -> Option<u64> {
        self.seq += 1;
        Some(self.seq - 1)
    }

    fn edge(&mut self, at: f64, on: bool) {
        let seq = self.number();
        self.sent.push(ApparatusEvent::OutputEdge {
            output: 0,
            on,
            device_time: at + AHEAD,
            seq,
        });
    }

    /// Everything that happens on the board up to `now`, one thing at a time.
    fn run(&mut self, now: f64) {
        while self.running {
            let (every, program) = self.program.clone().unwrap();
            let next = [self.off_at, self.sync_at, self.responses.front().copied()]
                .into_iter()
                .flatten()
                .fold(f64::INFINITY, f64::min);
            if next > now {
                return;
            }
            if self.off_at == Some(next) {
                self.off_at = None;
                self.edge(next, false);
                if self.pulses == program.stop_after_pulses {
                    self.running = false;
                    let seq = self.number();
                    self.sent.push(ApparatusEvent::RunStopped {
                        device_time: next + AHEAD,
                        seq,
                        pulses: Some(self.pulses),
                    });
                }
            } else if self.sync_at == Some(next) {
                self.sync_id += 1;
                let seq = self.number();
                self.sent.push(ApparatusEvent::SyncPulse {
                    id: self.sync_id,
                    device_time: next + AHEAD,
                    seq,
                });
                let interval = self.sync.as_mut().unwrap().next().unwrap();
                self.sync_at = Some(next + interval as f64 / 1e6);
            } else {
                self.responses.pop_front();
                let seq = self.number();
                self.sent.push(ApparatusEvent::Response(ResponseSample {
                    input: 0,
                    device_time: Some(next + AHEAD),
                    seq,
                }));
                if self.off_at.is_none() {
                    self.count += 1;
                    if self.count == every {
                        self.count = 0;
                        self.pulses += 1;
                        self.off_at = Some(next + program.pulse_seconds);
                        self.edge(next, true);
                    }
                }
            }
        }
    }
}

impl Apparatus for Board {
    fn info(&self) -> &ApparatusInfo {
        &self.info
    }

    fn open(&mut self, _clock: &mut dyn Clock) -> Result<(), PortError> {
        self.sent.clear();
        Ok(())
    }

    fn poll(&mut self, now: f64, events: &mut Vec<ApparatusEvent>) -> Result<(), PortError> {
        self.run(now);
        events.append(&mut self.sent);
        Ok(())
    }

    fn set_output(
        &mut self,
        _now: f64,
        _output: usize,
        _command: OutputCommand,
    ) -> Result<(), PortError> {
        Err(PortError::Unsupported("commands from the host".into()))
    }

    fn request_sync_pulses(
        &mut self,
        pulses: &SyncPulses,
        _clock: &mut dyn Clock,
    ) -> Result<(), PortError> {
        let intervals = pulses
            .intervals_us()
            .map_err(|message| PortError::Refused {
                code: "bad_params".into(),
                message,
            })?;
        self.sync = Some(Box::new(intervals));
        Ok(())
    }

    fn close(&mut self) {}
}

impl DecidingApparatus for Board {
    fn load(
        &mut self,
        program: &Program,
        _clock: &mut dyn Clock,
    ) -> Result<Option<String>, PortError> {
        let every = program.rule.parse().map_err(|_| PortError::Refused {
            code: "bad_rule".into(),
            message: format!("{} is not a number", program.rule),
        })?;
        self.program = Some((every, program.clone()));
        Ok(Some("board".into()))
    }

    fn start(&mut self, clock: &mut dyn Clock) -> Result<(f64, Option<u64>), PortError> {
        let now = clock.now();
        self.running = true;
        if let Some(intervals) = &mut self.sync {
            self.sync_at = Some(now + intervals.next().unwrap() as f64 / 1e6);
        }
        Ok((now + AHEAD, self.number()))
    }

    fn stop(&mut self) -> Result<(), PortError> {
        self.running = false;
        Ok(())
    }

    fn request_report(&mut self) -> Result<(), PortError> {
        self.sent.push(ApparatusEvent::Report {
            pulses: Some(self.pulses),
            text: format!("{} pulses", self.pulses),
        });
        Ok(())
    }
}

fn program(rule: &str) -> Program {
    Program {
        rule: rule.into(),
        output: 0,
        pulse_seconds: 1.0,
        stop_after_pulses: 2,
    }
}

/// Only listens, until the board has stopped and reported. The times are
/// seconds since the start, on the clock of the board.
fn listen(
    board: &mut dyn DecidingApparatus,
    clock: &mut dyn Clock,
    program: &Program,
    sync: Option<&SyncPulses>,
) -> Result<Vec<String>, PortError> {
    board.open(clock)?;
    let firmware = board.load(program, clock)?;
    if let Some(sync) = sync {
        board.request_sync_pulses(sync, clock)?;
    }
    let (start, mut last) = board.start(clock)?;
    let mut rows = vec![format!("{} starts", firmware.unwrap_or_default())];
    loop {
        clock.wait(0.25);
        let mut events = Vec::new();
        board.poll(clock.now(), &mut events)?;
        for event in events {
            let (time, number, what) = match event {
                ApparatusEvent::Response(r) => {
                    (r.device_time.unwrap(), r.seq, "response".to_owned())
                }
                ApparatusEvent::OutputEdge {
                    on,
                    device_time,
                    seq,
                    ..
                } => (device_time, seq, if on { "on" } else { "off" }.to_owned()),
                ApparatusEvent::SyncPulse {
                    id,
                    device_time,
                    seq,
                } => (device_time, seq, format!("sync {id}")),
                ApparatusEvent::RunStopped {
                    device_time,
                    seq,
                    pulses,
                } => {
                    board.request_report()?;
                    (device_time, seq, format!("stopped after {pulses:?}"))
                }
                ApparatusEvent::Report { text, .. } => {
                    rows.push(format!("report: {text}"));
                    board.close();
                    return Ok(rows);
                }
                other => panic!("{other:?}"),
            };
            assert_eq!(
                number,
                last.map(|n| n + 1),
                "a message before {what} is missing"
            );
            last = number;
            rows.push(format!("{} {what}", time - start));
        }
    }
}

#[test]
fn the_host_listens_while_the_apparatus_decides() {
    let mut board = Board::new(&[0.5, 1.0, 1.5, 2.5, 3.0]);
    let rows = listen(&mut board, &mut ManualClock(0.0), &program("2"), None).unwrap();
    assert_eq!(
        rows,
        [
            "board starts",
            "0.5 response",
            "1 response",
            "1 on",
            "1.5 response",
            "2 off",
            "2.5 response",
            "3 response",
            "3 on",
            "4 off",
            "4 stopped after Some(2)",
            "report: 2 pulses",
        ]
    );
}

#[test]
fn sync_pulses_asked_for_before_the_start_come_in_the_same_stream() {
    let sync = SyncPulses {
        mode: SyncPulseMode::Fixed,
        interval: 0.75,
        width: 0.01,
        seed: 0,
    };
    let program = Program {
        stop_after_pulses: 1,
        ..program("2")
    };
    let mut board = Board::new(&[0.5, 1.0]);
    let rows = listen(&mut board, &mut ManualClock(0.0), &program, Some(&sync)).unwrap();
    assert_eq!(
        rows,
        [
            "board starts",
            "0.5 response",
            "0.75 sync 1",
            "1 response",
            "1 on",
            "1.5 sync 2",
            "2 off",
            "2 stopped after Some(1)",
            "report: 1 pulses",
        ]
    );
}

#[test]
fn what_the_apparatus_cannot_follow_is_refused_before_the_start() {
    let refusal = |rule: &str, sync: Option<&SyncPulses>| {
        let mut board = Board::new(&[0.5]);
        let error = listen(&mut board, &mut ManualClock(0.0), &program(rule), sync).unwrap_err();
        assert!(!board.running);
        match error {
            PortError::Refused { code, .. } => code,
            other => panic!("{other:?}"),
        }
    };
    assert_eq!(refusal("often", None), "bad_rule");
    let too_wide = SyncPulses {
        mode: SyncPulseMode::Fixed,
        interval: 1.0,
        width: 0.75,
        seed: 0,
    };
    assert_eq!(refusal("2", Some(&too_wide)), "bad_params");
}
