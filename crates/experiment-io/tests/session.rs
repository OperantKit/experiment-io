//! Sessions in which the host decides, written against `dyn Apparatus` and run
//! on the scripted apparatus and on a small one that reads lines of text.

use std::collections::VecDeque;

use experiment_io::{
    Apparatus, ApparatusEvent, ApparatusInfo, Clock, ManualClock, Operation, OutputCommand,
    PortError, ResponseSample, ScriptedApparatus,
};

const STEP: f64 = 0.25;
const FEEDER: usize = 0;
const LIGHT: usize = 1;
const TONE: usize = 2;

fn info() -> ApparatusInfo {
    ApparatusInfo {
        inputs: vec!["left".into(), "right".into()],
        outputs: vec!["feeder".into(), "light".into(), "tone".into()],
    }
}

/// Writes one row for each event.
fn log(rows: &mut Vec<String>, now: f64, events: &[ApparatusEvent]) {
    rows.extend(events.iter().map(|event| match event {
        ApparatusEvent::Response(r) => format!("{now} response {}", r.input),
        ApparatusEvent::LinkDown { cause, .. } => format!("{now} down: {cause}"),
        ApparatusEvent::LinkUp { .. } => format!("{now} up"),
        ApparatusEvent::SyncPulse {
            id, device_time, ..
        } => format!("{now} sync {id} at {device_time}"),
        other => format!("{now} {other:?}"),
    }));
}

/// Every `every` responses the feeder operates for one second. Responses while
/// it does, and those that arrive together after the last one needed, are logged
/// and not counted. A command that did not go out is logged and not repeated.
fn every_nth_response(
    apparatus: &mut dyn Apparatus,
    clock: &mut dyn Clock,
    every: usize,
    until: f64,
) -> Result<Vec<String>, PortError> {
    let mut rows = Vec::new();
    log_every_nth_response(apparatus, clock, every, until, &mut rows)?;
    Ok(rows)
}

/// The same; `rows` keeps what was logged when the session ends with an error.
fn log_every_nth_response(
    apparatus: &mut dyn Apparatus,
    clock: &mut dyn Clock,
    every: usize,
    until: f64,
    rows: &mut Vec<String>,
) -> Result<(), PortError> {
    let seconds = 1.0;
    apparatus.open(clock)?;
    let mut count = 0;
    let mut feeding_until = None;
    loop {
        let now = clock.now();
        let mut events = Vec::new();
        if let Err(error) = apparatus.poll(now, &mut events) {
            assert_eq!(events, [], "nothing comes with an error");
            return Err(error);
        }
        log(rows, now, &events);
        if feeding_until.is_none() {
            count += events
                .iter()
                .filter(|e| matches!(e, ApparatusEvent::Response(_)))
                .count();
            if count >= every {
                count = 0;
                feeding_until = Some(now + seconds);
                match apparatus.set_output(now, FEEDER, OutputCommand::Pulse { seconds }) {
                    Ok(()) => rows.push(format!("{now} feeder")),
                    Err(error @ (PortError::Down | PortError::WriteFailed { .. })) => {
                        events.clear();
                        apparatus.poll(now, &mut events)?;
                        log(rows, now, &events);
                        rows.push(format!("{now} not delivered: {error:?}"));
                    }
                    Err(error) => return Err(error),
                }
            }
        } else if feeding_until <= Some(now) {
            rows.push(format!("{now} feeder ends"));
            feeding_until = None;
        }
        if now >= until {
            apparatus.close();
            return Ok(());
        }
        clock.wait(STEP);
    }
}

fn response(input: usize) -> ApparatusEvent {
    ApparatusEvent::Response(ResponseSample {
        input,
        device_time: None,
        seq: None,
    })
}

fn down(operation: Operation) -> ApparatusEvent {
    ApparatusEvent::LinkDown {
        inputs: vec![0, 1],
        outputs: vec![FEEDER, LIGHT, TONE],
        operation,
        cause: "unplugged".into(),
    }
}

fn up() -> ApparatusEvent {
    ApparatusEvent::LinkUp {
        inputs: vec![0, 1],
        outputs: vec![FEEDER, LIGHT, TONE],
    }
}

fn scripted(script: Vec<(f64, ApparatusEvent)>, every: usize, until: f64) -> Vec<String> {
    let mut apparatus = ScriptedApparatus::new(info(), script);
    every_nth_response(&mut apparatus, &mut ManualClock(0.0), every, until).unwrap()
}

/// An apparatus at the other end of a stream of lines `<input> <time>`, which
/// arrive in the given pieces. It cannot open the stream again, and only its
/// feeder can switch itself off.
struct TextApparatus {
    info: ApparatusInfo,
    pieces: VecDeque<(f64, &'static str)>,
    fails_at: f64,
    unread: String,
    written: Vec<String>,
}

impl TextApparatus {
    fn new(pieces: &[(f64, &'static str)]) -> Self {
        Self {
            info: info(),
            pieces: pieces.iter().copied().collect(),
            fails_at: f64::INFINITY,
            unread: String::new(),
            written: Vec::new(),
        }
    }
}

impl Apparatus for TextApparatus {
    fn info(&self) -> &ApparatusInfo {
        &self.info
    }

    fn open(&mut self, _clock: &mut dyn Clock) -> Result<(), PortError> {
        Ok(())
    }

    fn poll(&mut self, now: f64, events: &mut Vec<ApparatusEvent>) -> Result<(), PortError> {
        let before = events.len();
        while self.pieces.front().is_some_and(|(at, _)| *at <= now) {
            self.unread.push_str(self.pieces.pop_front().unwrap().1);
        }
        while let Some(end) = self.unread.find('\n') {
            let line: String = self.unread.drain(..=end).collect();
            let (input, time) = line.trim_end().split_once(' ').unwrap();
            let input: usize = input.parse().unwrap();
            if input < self.info.inputs.len() {
                events.push(ApparatusEvent::Response(ResponseSample {
                    input,
                    device_time: Some(time.parse().unwrap()),
                    seq: None,
                }));
            }
        }
        if now >= self.fails_at && events.len() == before {
            return Err(PortError::Lost {
                operation: Operation::Read,
                cause: "unplugged".into(),
            });
        }
        Ok(())
    }

    fn set_output(
        &mut self,
        _now: f64,
        output: usize,
        command: OutputCommand,
    ) -> Result<(), PortError> {
        if output != FEEDER && matches!(command, OutputCommand::Pulse { .. }) {
            return Err(PortError::Unsupported(format!(
                "pulses of {}",
                self.info.outputs[output]
            )));
        }
        self.written.push(format!("{output} {command:?}"));
        Ok(())
    }

    fn close(&mut self) {}
}

#[test]
fn responses_on_two_inputs_keep_the_order_in_which_they_arrived() {
    let rows = scripted(
        vec![
            (1.0, response(1)),
            (1.0, response(0)),
            (1.0, response(1)),
            (1.5, response(0)),
        ],
        9,
        2.0,
    );
    assert_eq!(
        rows,
        [
            "1 response 1",
            "1 response 0",
            "1 response 1",
            "1.5 response 0"
        ]
    );
}

#[test]
fn responses_arrive_while_an_output_is_on() {
    let rows = scripted(
        vec![
            (0.5, response(0)),
            (1.0, response(0)),
            (1.5, response(0)),
            (1.75, response(1)),
            (2.5, response(0)),
            (3.0, response(0)),
        ],
        2,
        3.0,
    );
    assert_eq!(
        rows,
        [
            "0.5 response 0",
            "1 response 0",
            "1 feeder",
            "1.5 response 0",
            "1.75 response 1",
            "2 feeder ends",
            "2.5 response 0",
            "3 response 0",
            "3 feeder",
        ]
    );
}

#[test]
fn a_failed_write_is_logged_after_what_arrived_before_it() {
    let rows = scripted(
        vec![(0.5, response(0)), (0.5, down(Operation::Write))],
        1,
        2.0,
    );
    assert_eq!(
        rows,
        [
            "0.5 response 0",
            "0.5 down: unplugged",
            "0.5 not delivered: WriteFailed { cause: \"unplugged\" }",
            "1.5 feeder ends",
        ]
    );
}

#[test]
fn an_output_that_is_due_while_the_link_is_down_is_not_delivered_later() {
    let script = vec![
        (0.5, response(0)),
        (1.0, response(0)), // the last thing that arrives before the link fails
        (1.0, down(Operation::Read)),
        (1.5, up()),
    ];
    let mut apparatus = ScriptedApparatus::new(info(), script);
    let rows = every_nth_response(&mut apparatus, &mut ManualClock(0.0), 2, 3.0).unwrap();
    assert_eq!(
        rows,
        [
            "0.5 response 0",
            "1 response 0",
            "1 down: unplugged",
            "1 not delivered: Down",
            "1.5 up",
            "2 feeder ends",
        ]
    );
    assert_eq!(apparatus.commands().len(), 1);
}

#[test]
fn a_session_goes_on_after_the_link_is_back() {
    let rows = scripted(
        vec![
            (0.5, down(Operation::Read)),
            (2.0, up()),
            (2.5, response(1)),
        ],
        1,
        4.0,
    );
    assert_eq!(
        rows,
        [
            "0.5 down: unplugged",
            "2 up",
            "2.5 response 1",
            "2.5 feeder",
            "3.5 feeder ends",
        ]
    );
}

#[test]
fn a_link_that_cannot_be_opened_again_ends_the_session() {
    // The second response is read together with the failure.
    let mut text = TextApparatus::new(&[(0.5, "0 70.1\n"), (1.0, "1 70.6\n")]);
    text.fails_at = 1.0;
    let mut clock = ManualClock(0.0);
    let mut rows = Vec::new();
    assert_eq!(
        log_every_nth_response(&mut text, &mut clock, 9, 5.0, &mut rows),
        Err(PortError::Lost {
            operation: Operation::Read,
            cause: "unplugged".into(),
        })
    );
    assert_eq!(rows, ["0.5 response 0", "1 response 1"]);
    assert_eq!(clock.now(), 1.25);
}

#[test]
fn sync_pulses_keep_their_place_among_the_responses() {
    let pulse = |id, device_time| ApparatusEvent::SyncPulse {
        id,
        device_time,
        seq: None,
    };
    let rows = scripted(
        vec![
            (1.0, response(0)),
            (1.0, pulse(1, 17.5)),
            (1.0, response(1)),
            (2.0, pulse(3, 19.0)), // the message of pulse 2 was lost
        ],
        9,
        2.0,
    );
    assert_eq!(
        rows,
        [
            "1 response 0",
            "1 sync 1 at 17.5",
            "1 response 1",
            "2 sync 3 at 19"
        ]
    );
}

/// Switches outputs at their times and keeps what arrives in between.
fn play(
    apparatus: &mut dyn Apparatus,
    clock: &mut dyn Clock,
    timetable: &[(f64, usize, OutputCommand)],
) -> Vec<ApparatusEvent> {
    apparatus.open(clock).unwrap();
    let mut events = Vec::new();
    for &(at, output, command) in timetable {
        while clock.now() < at {
            clock.wait(STEP);
            apparatus.poll(clock.now(), &mut events).unwrap();
        }
        apparatus.set_output(clock.now(), output, command).unwrap();
    }
    events
}

#[test]
fn outputs_follow_a_timetable_whatever_the_responses() {
    // A tone that overlaps the end of a light, twice.
    let timetable = [
        (1.0, LIGHT, OutputCommand::On),
        (2.5, TONE, OutputCommand::On),
        (3.0, LIGHT, OutputCommand::Off),
        (3.5, TONE, OutputCommand::Off),
        (8.0, LIGHT, OutputCommand::On),
        (9.5, TONE, OutputCommand::On),
        (10.0, LIGHT, OutputCommand::Off),
        (10.5, TONE, OutputCommand::Off),
    ];
    for script in [vec![], vec![(2.0, response(0)), (9.0, response(1))]] {
        let responses: Vec<_> = script.iter().map(|(_, event)| event.clone()).collect();
        let mut apparatus = ScriptedApparatus::new(info(), script);
        let events = play(&mut apparatus, &mut ManualClock(0.0), &timetable);
        assert_eq!(events, responses);
        let sent: Vec<_> = apparatus
            .commands()
            .iter()
            .map(|c| (c.time, c.output, c.command))
            .collect();
        assert_eq!(sent, timetable);
    }
}

#[test]
fn the_same_session_runs_on_another_apparatus() {
    let mut text = TextApparatus::new(&[(0.5, "0 70.1\n1 70.2\n"), (2.0, "1 71.9\n")]);
    let rows = every_nth_response(&mut text, &mut ManualClock(0.0), 2, 2.0).unwrap();
    let same = scripted(
        vec![(0.5, response(0)), (0.5, response(1)), (2.0, response(1))],
        2,
        2.0,
    );
    assert_eq!(rows, same);
    assert_eq!(text.written, ["0 Pulse { seconds: 1.0 }"]);
}

#[test]
fn a_command_an_output_cannot_follow_is_unsupported() {
    let mut text = TextApparatus::new(&[]);
    let result = text.set_output(0.0, LIGHT, OutputCommand::Pulse { seconds: 1.0 });
    assert_eq!(
        result,
        Err(PortError::Unsupported("pulses of light".into()))
    );
    assert_eq!(text.set_output(0.0, LIGHT, OutputCommand::On), Ok(()));
    assert_eq!(text.written, ["1 On"]);
}

#[test]
fn a_message_that_arrives_in_pieces_is_one_response() {
    let mut text = TextApparatus::new(&[(0.5, "0 70"), (1.0, ".125"), (1.5, "\n1 71.0\n")]);
    let mut events = Vec::new();
    text.poll(1.0, &mut events).unwrap();
    assert_eq!(events, []);
    text.poll(1.5, &mut events).unwrap();
    let sample = |input, device_time| {
        ApparatusEvent::Response(ResponseSample {
            input,
            device_time: Some(device_time),
            seq: None,
        })
    };
    assert_eq!(events, [sample(0, 70.125), sample(1, 71.0)]);
}

#[test]
fn a_response_on_an_input_the_apparatus_does_not_name_is_dropped() {
    let mut text = TextApparatus::new(&[(0.5, "1 70.1\n7 70.2\n0 70.3\n")]);
    let rows = every_nth_response(&mut text, &mut ManualClock(0.0), 9, 1.0).unwrap();
    assert_eq!(rows, ["0.5 response 1", "0.5 response 0"]);
}
