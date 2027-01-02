//! The apparatus without hardware: the time of every command, and links that
//! fail as its script says.

use experiment_io::{
    Apparatus, ApparatusEvent, ApparatusInfo, Clock, CommandRecord, ManualClock, Operation,
    OutputCommand, PortError, ResponseSample, ScriptedApparatus, SyncPulseMode, SyncPulses,
};

fn info() -> ApparatusInfo {
    ApparatusInfo {
        inputs: vec!["left".into(), "right".into()],
        outputs: vec!["left_red".into(), "left_green".into(), "feeder".into()],
    }
}

fn response(input: usize) -> ApparatusEvent {
    ApparatusEvent::Response(ResponseSample {
        input,
        device_time: None,
        seq: None,
    })
}

fn down(operation: Operation, outputs: Vec<usize>) -> ApparatusEvent {
    ApparatusEvent::LinkDown {
        inputs: vec![],
        outputs,
        operation,
        cause: "unplugged".into(),
    }
}

fn up(outputs: Vec<usize>) -> ApparatusEvent {
    ApparatusEvent::LinkUp {
        inputs: vec![],
        outputs,
    }
}

fn poll(apparatus: &mut ScriptedApparatus, now: f64) -> Vec<ApparatusEvent> {
    let mut events = Vec::new();
    apparatus.poll(now, &mut events).unwrap();
    events
}

fn failed() -> Result<(), PortError> {
    Err(PortError::WriteFailed {
        cause: "unplugged".into(),
    })
}

#[test]
fn named_outputs_are_recorded_with_the_time_of_each_call() {
    let mut apparatus = ScriptedApparatus::new(info(), vec![]);
    let output = |name: &str| info().outputs.iter().position(|n| n == name).unwrap();
    let mut clock = ManualClock(0.0);
    apparatus.open(&mut clock).unwrap();

    // A sample, a comparison in its place, and food.
    for (at, name, command) in [
        (1.0, "left_red", OutputCommand::On),
        (4.5, "left_red", OutputCommand::Off),
        (4.5, "left_green", OutputCommand::On),
        (6.25, "left_green", OutputCommand::Off),
        (6.25, "feeder", OutputCommand::Pulse { seconds: 3.0 }),
    ] {
        let now = clock.now();
        clock.wait(at - now);
        apparatus
            .set_output(clock.now(), output(name), command)
            .unwrap();
    }

    let recorded: Vec<_> = apparatus
        .commands()
        .iter()
        .map(|c| (c.time, info().outputs[c.output].clone(), c.command))
        .collect();
    assert_eq!(
        recorded,
        [
            (1.0, "left_red".into(), OutputCommand::On),
            (4.5, "left_red".into(), OutputCommand::Off),
            (4.5, "left_green".into(), OutputCommand::On),
            (6.25, "left_green".into(), OutputCommand::Off),
            (6.25, "feeder".into(), OutputCommand::Pulse { seconds: 3.0 }),
        ]
    );
    assert!(apparatus.commands().iter().all(|c| c.result.is_ok()));
}

#[test]
fn events_arrive_once_at_their_time_and_in_the_order_of_the_script() {
    let mut apparatus = ScriptedApparatus::new(
        info(),
        vec![(1.0, response(1)), (1.0, response(0)), (2.0, response(1))],
    );
    assert_eq!(poll(&mut apparatus, 0.5), []);
    assert_eq!(poll(&mut apparatus, 1.0), [response(1), response(0)]);
    assert_eq!(poll(&mut apparatus, 1.0), []);

    let mut events = vec![response(0)];
    apparatus.poll(5.0, &mut events).unwrap(); // appends
    assert_eq!(events, [response(0), response(1)]);
}

#[test]
fn opening_discards_what_came_before() {
    let mut apparatus =
        ScriptedApparatus::new(info(), vec![(1.0, response(0)), (2.0, response(1))]);
    apparatus.open(&mut ManualClock(2.0)).unwrap();
    assert_eq!(poll(&mut apparatus, 3.0), [response(1)]);
}

#[test]
fn opening_forgets_what_was_not_polled_and_that_a_link_was_down() {
    let mut apparatus = ScriptedApparatus::new(
        info(),
        vec![(1.0, response(0)), (1.0, down(Operation::Read, vec![0]))],
    );
    assert_eq!(
        apparatus.set_output(2.0, 0, OutputCommand::On),
        Err(PortError::Down)
    );
    apparatus.open(&mut ManualClock(3.0)).unwrap();
    assert_eq!(poll(&mut apparatus, 3.0), []);
    assert_eq!(apparatus.set_output(3.0, 0, OutputCommand::On), Ok(()));
}

#[test]
fn a_script_need_not_be_in_the_order_of_time() {
    let script = vec![(2.0, response(1)), (1.0, response(0)), (2.0, response(0))];
    let mut apparatus = ScriptedApparatus::new(info(), script.clone());
    assert_eq!(poll(&mut apparatus, 1.0), [response(0)]);
    assert_eq!(poll(&mut apparatus, 2.0), [response(1), response(0)]);

    let mut apparatus = ScriptedApparatus::new(info(), script);
    assert_eq!(
        poll(&mut apparatus, 2.0),
        [response(0), response(1), response(0)]
    );
}

#[test]
fn what_is_about_an_input_or_output_it_does_not_have_is_dropped() {
    let edge = |output| ApparatusEvent::OutputEdge {
        output,
        on: true,
        device_time: 1.0,
        seq: None,
    };
    let link_down = |inputs, outputs| ApparatusEvent::LinkDown {
        inputs,
        outputs,
        operation: Operation::Read,
        cause: "unplugged".into(),
    };
    let link_up = |inputs, outputs| ApparatusEvent::LinkUp { inputs, outputs };
    let mut apparatus = ScriptedApparatus::new(
        info(),
        vec![
            (1.0, response(7)),
            (1.0, response(1)),
            (1.0, response(2)),
            (1.0, edge(9)),
            (1.0, edge(2)),
            (1.0, edge(3)),
            // A link that carries others too is reported for those it has.
            (2.0, link_down(vec![1, 2], vec![0, 3])),
            (3.0, link_up(vec![1, 2], vec![0, 3])),
            // A link that carries only others is none of this apparatus.
            (4.0, link_down(vec![2], vec![3])),
            (5.0, link_up(vec![2], vec![3])),
        ],
    );
    assert_eq!(poll(&mut apparatus, 1.0), [response(1), edge(2)]);
    assert_eq!(
        poll(&mut apparatus, 5.0),
        [link_down(vec![1], vec![0]), link_up(vec![1], vec![0])]
    );
}

#[test]
fn a_command_to_an_output_it_does_not_have_is_unsupported() {
    let mut apparatus = ScriptedApparatus::new(info(), vec![]);
    let result = apparatus.set_output(1.0, 3, OutputCommand::On);
    assert!(
        matches!(result, Err(PortError::Unsupported(_))),
        "{result:?}"
    );
    assert_eq!(
        apparatus.commands(),
        [CommandRecord {
            time: 1.0,
            output: 3,
            command: OutputCommand::On,
            result,
        }]
    );
}

#[test]
fn a_link_that_fails_in_reading_takes_no_commands_until_it_works_again() {
    let mut apparatus = ScriptedApparatus::new(
        info(),
        vec![
            (1.0, down(Operation::Read, vec![0, 1])),
            (3.0, up(vec![0, 1])),
        ],
    );
    let mut set = |now, output| apparatus.set_output(now, output, OutputCommand::On);
    assert_eq!(set(0.5, 0), Ok(()));
    assert_eq!(set(1.0, 0), Err(PortError::Down));
    assert_eq!(set(2.0, 1), Err(PortError::Down));
    assert_eq!(set(2.0, 2), Ok(())); // on another link
    assert_eq!(set(3.0, 1), Err(PortError::Down)); // nobody was told yet
    assert_eq!(
        poll(&mut apparatus, 3.0),
        [down(Operation::Read, vec![0, 1]), up(vec![0, 1])]
    );
    assert_eq!(apparatus.set_output(3.0, 1, OutputCommand::On), Ok(()));
}

#[test]
fn a_link_that_fails_in_writing_is_noticed_by_the_next_command() {
    let mut apparatus = ScriptedApparatus::new(
        info(),
        vec![
            (1.0, down(Operation::Write, vec![1, 2])),
            (1.5, response(0)),
            (2.0, up(vec![1, 2])),
            (4.0, response(1)),
        ],
    );
    assert_eq!(poll(&mut apparatus, 1.0), []); // nothing was written
    assert_eq!(apparatus.set_output(1.2, 0, OutputCommand::On), Ok(())); // another link
    assert_eq!(apparatus.set_output(1.6, 2, OutputCommand::On), failed());
    assert_eq!(
        apparatus.set_output(1.7, 1, OutputCommand::On),
        Err(PortError::Down)
    );
    // What arrived before the failure comes before it.
    assert_eq!(
        poll(&mut apparatus, 1.7),
        [response(0), down(Operation::Write, vec![1, 2])]
    );
    assert_eq!(poll(&mut apparatus, 2.0), [up(vec![1, 2])]);
    assert_eq!(apparatus.set_output(2.5, 2, OutputCommand::On), Ok(()));
    assert_eq!(poll(&mut apparatus, 4.0), [response(1)]);
}

#[test]
fn a_failure_noticed_after_the_link_could_be_opened_is_followed_by_its_return() {
    let mut apparatus = ScriptedApparatus::new(
        info(),
        vec![
            (1.0, down(Operation::Write, vec![2])),
            (2.0, up(vec![2])),
            (3.0, response(0)),
        ],
    );
    assert_eq!(poll(&mut apparatus, 3.0), [response(0)]);
    assert_eq!(apparatus.set_output(3.5, 2, OutputCommand::On), failed());
    assert_eq!(
        poll(&mut apparatus, 3.5),
        [down(Operation::Write, vec![2]), up(vec![2])]
    );
    assert_eq!(apparatus.set_output(3.5, 2, OutputCommand::On), Ok(()));
}

#[test]
fn after_a_failed_write_the_link_is_down_until_its_return_is_polled() {
    let mut apparatus = ScriptedApparatus::new(
        info(),
        vec![(1.0, down(Operation::Write, vec![2])), (2.0, up(vec![2]))],
    );
    assert_eq!(apparatus.set_output(3.0, 2, OutputCommand::On), failed());
    assert_eq!(
        apparatus.set_output(3.5, 2, OutputCommand::On),
        Err(PortError::Down)
    );
    assert_eq!(
        poll(&mut apparatus, 3.5),
        [down(Operation::Write, vec![2]), up(vec![2])]
    );
    assert_eq!(apparatus.set_output(3.5, 2, OutputCommand::On), Ok(()));
}

#[test]
fn a_link_that_failed_again_before_its_return_was_polled_is_down() {
    let mut apparatus = ScriptedApparatus::new(
        info(),
        vec![
            (1.0, down(Operation::Read, vec![0])),
            (2.0, up(vec![0])),
            (3.0, down(Operation::Read, vec![0])),
            (4.0, up(vec![0])),
        ],
    );
    assert_eq!(poll(&mut apparatus, 1.0).len(), 1);
    assert_eq!(poll(&mut apparatus, 3.0).len(), 2);
    assert_eq!(
        apparatus.set_output(3.0, 0, OutputCommand::On),
        Err(PortError::Down)
    );
    assert_eq!(poll(&mut apparatus, 4.0), [up(vec![0])]);
    assert_eq!(apparatus.set_output(4.0, 0, OutputCommand::On), Ok(()));
}

#[test]
fn a_failure_nobody_noticed_does_not_hold_back_another_link() {
    let mut apparatus = ScriptedApparatus::new(
        info(),
        vec![
            (1.0, down(Operation::Read, vec![0])),
            (1.5, down(Operation::Write, vec![2])),
            (2.0, up(vec![0])),
        ],
    );
    assert_eq!(
        poll(&mut apparatus, 2.0),
        [down(Operation::Read, vec![0]), up(vec![0])]
    );
    assert_eq!(apparatus.set_output(2.5, 0, OutputCommand::On), Ok(()));
    assert_eq!(apparatus.set_output(2.5, 2, OutputCommand::On), failed());
}

#[test]
fn a_failure_nobody_noticed_does_not_hold_back_the_next_one() {
    let mut apparatus = ScriptedApparatus::new(
        info(),
        vec![
            (1.0, down(Operation::Write, vec![2])),
            (2.0, up(vec![2])),
            (3.0, down(Operation::Read, vec![2])),
            (4.0, up(vec![2])),
        ],
    );
    assert_eq!(
        poll(&mut apparatus, 4.0),
        [down(Operation::Read, vec![2]), up(vec![2])]
    );
    assert_eq!(apparatus.set_output(5.0, 2, OutputCommand::On), failed());
    assert_eq!(
        poll(&mut apparatus, 5.0),
        [down(Operation::Write, vec![2]), up(vec![2])]
    );
}

#[test]
fn sync_pulses_are_written_into_the_script() {
    let settings = SyncPulses {
        mode: SyncPulseMode::Random,
        interval: 5.0,
        width: 0.05,
        seed: 7,
    };
    let mut apparatus = ScriptedApparatus::new(info(), vec![]);
    assert!(matches!(
        apparatus.request_sync_pulses(&settings, &mut ManualClock(0.0)),
        Err(PortError::Unsupported(_))
    ));

    let mut total = 0;
    let script = settings
        .intervals_us()
        .unwrap()
        .zip(1..)
        .map(|(interval, id)| {
            total += interval;
            let device_time = total as f64 / 1e6;
            let pulse = ApparatusEvent::SyncPulse {
                id,
                device_time,
                seq: None,
            };
            (device_time, pulse)
        })
        .take_while(|(at, _)| *at <= 20.0)
        .collect();
    let mut apparatus = ScriptedApparatus::new(info(), script);
    let onsets: Vec<_> = poll(&mut apparatus, 20.0)
        .into_iter()
        .map(|event| match event {
            ApparatusEvent::SyncPulse {
                id, device_time, ..
            } => (id, device_time),
            other => panic!("{other:?}"),
        })
        .collect();
    // The pulses that Python's virtual clock reports for the same settings.
    assert_eq!(
        onsets,
        [(1, 4.008468), (2, 4.659562), (3, 13.266409), (4, 19.012782)]
    );
}
