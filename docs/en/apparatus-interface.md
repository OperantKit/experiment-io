# The apparatus interface in Rust

:jp: [日本語版](../ja/apparatus-interface.md)

The crate `experiment-io` in [`crates/experiment-io`](../../crates/experiment-io) is the interface between a session and its apparatus for programs in Rust. An apparatus has inputs, on which responses are made, and named outputs, which are switched on and off. The interface does not say what an output stands for: a feeder, a light and a tone are operated in the same way, and whether one of them is a reinforcer or a stimulus is known only to the code that runs the session.

The crate depends on no other crate. It contains the types, two clocks and an apparatus without hardware for tests. **No implementation for a device is included, and no OperantKit command uses this crate.** Sessions on serial devices run with the Python package.

```toml
[dependencies]
experiment-io = { git = "https://github.com/OperantKit/experiment-io" }
```

Rust 1.84 or newer is required. The crate is not on crates.io, and its API is not stable.

## The parts

| Part | What it is |
|---|---|
| `Apparatus` | The host decides. `poll` appends what has arrived, in the order in which it arrived; `set_output` switches an output `On` or `Off`, or for a time (`Pulse`), after which the apparatus switches it off by itself |
| `DecidingApparatus` | The apparatus decides by itself, following a `Program`, and the host listens |
| `ApparatusEvent` | What arrives: responses, sync pulses, faults, the failure and the return of a link, and, from an apparatus that decides, the switching of its outputs |
| `PortError` | Why a command was not carried out. After `Down` (nothing was sent) and `WriteFailed` (it may have arrived) the session goes on; `Lost` ends it |
| `Clock` | Session time in seconds. `HostClock` is the monotonic clock of the host, `ManualClock` moves only when told to |
| `ScriptedApparatus` | An apparatus without hardware. Its events come from a list, and it keeps every command with the time of the call |
| `SyncPulses` | The settings of [sync pulses](sync-pulses.md) |

Responses and failures come in one list, so the order between them is known: what arrived before a link failed comes before `LinkDown`. An implementation opens a failed link again by itself and reports `LinkUp`; until `poll` has handed that over, commands to the outputs of the link return `Down`. A command that could not be sent is not sent later. After such a command, one more `poll` hands over the responses that arrived before the failure and then, if the session has not seen it yet, the failure itself. The session can then log both before the command.

## Lights and a feeder on a scripted apparatus

Here a red light is on until the first response, which operates the feeder.

```rust
use experiment_io::{
    Apparatus, ApparatusEvent, ApparatusInfo, Clock, ManualClock, OutputCommand, PortError,
    ResponseSample, ScriptedApparatus,
};

fn main() -> Result<(), PortError> {
    let info = ApparatusInfo {
        inputs: vec!["left_key".into()],
        outputs: vec!["left_red".into(), "feeder".into()],
    };
    let (red, feeder) = (0, 1);

    // One response, 2.5 s after the start.
    let peck = ResponseSample { input: 0, device_time: None, seq: None };
    let script = vec![(2.5, ApparatusEvent::Response(peck))];
    let mut apparatus = ScriptedApparatus::new(info, script);
    let mut clock = ManualClock(0.0);

    apparatus.open(&mut clock)?;
    apparatus.set_output(clock.now(), red, OutputCommand::On)?;
    let mut events = Vec::new();
    while events.is_empty() {
        clock.wait(0.5);
        apparatus.poll(clock.now(), &mut events)?;
    }
    apparatus.set_output(clock.now(), red, OutputCommand::Off)?;
    apparatus.set_output(clock.now(), feeder, OutputCommand::Pulse { seconds: 3.0 })?;
    apparatus.close();

    let sent: Vec<_> = apparatus.commands().iter().map(|c| (c.time, c.output, c.command)).collect();
    assert_eq!(
        sent,
        [
            (0.0, red, OutputCommand::On),
            (2.5, red, OutputCommand::Off),
            (2.5, feeder, OutputCommand::Pulse { seconds: 3.0 }),
        ]
    );
    Ok(())
}
```

The times are those at which the host gave the commands. When an output really changed is known only if the apparatus reports it.

## What the Python package does, written with this interface

The third column says who does it in Rust:

- **crate**: this crate has it.
- **device**: the implementation of `Apparatus` for a device. None is included.
- **session**: the code that runs the session, written against `Apparatus`.

| Python | Rust | Where |
|---|---|---|
| **Responses and outputs** | | |
| `ResponseSample` | `ResponseSample`. The time stamped by the device is `device_time`, and there is no `metadata` | crate |
| `Operandum.poll()` | `Apparatus::poll`, for all inputs at once | crate |
| `Reinforcer.deliver(duration)` | `set_output(…, Pulse { seconds })` | crate |
| `close()` of an operandum or reinforcer | `Apparatus::close` | crate |
| `RecordingReinforcer` | `ScriptedApparatus::commands`, with the time of each call | crate |
| `VirtualOperandum` with a simulated subject | `ScriptedApparatus` for responses at given times. The models of subjects are not part of the interface | crate, session |
| **Time** | | |
| `Clock`, and `advance` of a simulated clock | `Clock::now` and `Clock::wait` | crate |
| `ManualClock` | `ManualClock` | crate |
| `host_clock()` | `HostClock` | crate |
| `time_constraint` (`realtime`) | Not part of the interface. It is a setting of the thread that reads the device | device |
| **Running a session** | | |
| `drive(…)` | A loop over `poll`, `set_output` and `Clock::wait` | session |
| Responses during access to the reinforcer | Keep calling `poll` during it | session |
| Several operanda, in the order of arrival | The order of the events. A response on an input that the apparatus does not have is dropped by the implementation | crate, device |
| `on_response(sample, now)` | The session writes `device_time` to its log | session |
| `SessionDriverLike` | Not needed: the session calls its own code | session |
| `TrialSubject` | A source of responses for the session's own loop | session |
| **A port that fails** | | |
| `DeviceDisconnected` | `LinkDown`, or the error `Lost` when the link cannot be opened again | crate |
| `PortDisconnected`, `PortReconnected` | `LinkDown` and `LinkUp`, with the inputs and outputs on the link. The session keeps the time of the failure | crate |
| `ReinforcerUndelivered` | `set_output` returns `Down` (`attempted` is false) or `WriteFailed` (`attempted` is true) | crate |
| `reopen`, `reconnect_interval` | Settings of the implementation | device |
| The limit on the time a write may take | `WriteFailed` when it is exceeded | device |
| **Serial devices and programs** | | |
| `SerialOperandum`, `MultiSerialOperandum`, `SerialReinforcer`, `open_serial` | One implementation for the port, with its inputs and outputs. Exclusive or shared opening of a port is a setting of it | device |
| A second port that is only written to | The same, with a link that carries outputs only. The `inputs` of its `LinkDown` are empty | device |
| `HilBridge`: `start()`, `stop()` | `open` and `close` | device |
| `HilBridge.deliver`, `HilBridge.reinforcers()` | `set_output(…, Pulse { seconds })` | crate |
| `HilBridge.set_stimulus(name, on)` | `set_output(…, On)` and `set_output(…, Off)` | crate |
| An `error` line of a program or device | `Fault` | crate |
| The text lines of contingency-rs ([`serial_backend.rs`](https://github.com/OperantKit/contingency-rs/blob/main/src/hw/serial_backend.rs)) | `Pulse` is the line `D`, `On` and `Off` the line `S`. The implementation fills in the magnitude that `D` carries, and `device_time` is `None` | device |
| **Sync pulses** | | |
| `SyncPulses`, `intervals_us()` | `SyncPulses`, `intervals_us`: the same settings are refused, and the same seed gives the same intervals. None of the settings has a default: `mode`, `interval`, `width` and `seed` are all given | crate |
| `SyncPulses.command()` | The implementation writes the settings in the form of its device | device |
| `configure_sync_pulses` | `request_sync_pulses`, after `open` and before the session begins | crate |
| `SyncPulse`, `on_sync_pulse` | `ApparatusEvent::SyncPulse`. The session gives it its session time | crate |
| `SyncPulseClock` | `SyncPulse` events in the script of a `ScriptedApparatus`, at the times from `intervals_us` | crate |
| **[Decision on the device](device-decision.md)** | | |
| `drive_device(…)` | A loop over `load`, `start` and `poll` of `DecidingApparatus` | session |
| The contents of `load` | `Program`. The rule is text that only the apparatus reads | crate |
| `DeviceUnsupportedError`, and the `OSError` of a device that does not answer | The errors `Refused` and `NoReply` of `load` and `start` | crate |
| `device_schedule_from_spec`, `SUPPORTED_ON_DEVICE`, `SEEDED_ON_DEVICE`, `check_decision_clock` | Not part of the interface, because they name schedules | session |
| `DeviceEvent` | `Response` and `OutputEdge` | crate |
| `DeviceStatus` | `LinkDown`, `LinkUp`, `RunStopped` and `RunStarted`. That a run goes on after an outage, and how the clock of the device maps to session time, is worked out by the session | crate, session |
| `DeviceRun` | Counted by the session. The report of the device is `Report` | session |
| `probe_fixture` | Not part of the interface: it sends a device one line at a time and reads one answer to each | device |

The magnitude of an output is not part of the interface. The Python package does not send one either.
