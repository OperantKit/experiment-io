# experiment-io

:jp: [日本語版 README](README.ja.md)

**An abstraction layer for experimental apparatus.**

It defines the operandum, the device that delivers reinforcers, and the clock as three protocols, and drives a session through them. A simulated subject and a real device are different implementations of the same protocols. When the apparatus changes, the schedule and the driving procedure do not.

| Protocol | Contract |
|---|---|
| `Operandum` | `poll()` returns the responses since the previous call. |
| `Reinforcer` | `deliver(duration)` delivers a reinforcer for `duration` seconds. |
| `Clock` | A call returns a monotonic time in seconds. |

## Guarantees

- **One source of time.** Session time advances by the one clock that was given. The times stamped by a device are kept in the record and take no part in decisions.
- **Order of arrival is preserved.** Responses that arrive together are passed to the session in the order in which they arrived. Those after the reinforced one are recorded and do not count toward the next requirement.
- **Disconnection is explicit.** A failed port is never taken for silence. Without a way to reopen it, the session ends with `DeviceDisconnected`. With one, reconnection is attempted while session time goes on.
- **No late delivery.** A reinforcer that could not be sent because of a disconnection is not delivered afterward.
- **Simulations are reproducible.** A simulated subject with a fixed seed and a `ManualClock` reproduce the same session.

[Session time](docs/en/session-time.md) · [Disconnection and reconnection](docs/en/serial-and-hil.md)

## Interface

A complete session without apparatus:

```python
from contingency_dsl import parse
from contingency import from_dsl
from experiment_core import ReinforcementCountExit
from experiment_io import drive
from experiment_io.hw.backends.virtual import (
    ManualClock, RecordingReinforcer, VirtualOperandum, VirtualSubject,
)
from session_runner import SessionConfig, SessionRunner

clock = ManualClock()
lever = VirtualOperandum(0, VirtualSubject(rate_hz=2.0, seed=1), clock)  # Poisson, 2 responses/s on average
feeder = RecordingReinforcer(operandum_index=0)

session = SessionRunner(
    SessionConfig("demo", from_dsl(parse("FR 5")), ReinforcementCountExit(count=10)),
    clock=clock,
)
session.start(clock())
drive(session, [lever], [feeder], clock, reinforcer_duration=3.0)

print(session.total_responses, len(feeder.calls), round(clock(), 1))  # 50 10 53.6
```

50 responses, 10 reinforcers, and a session of 53.6 seconds. The time is simulated, so nothing waits for it.

## Simulated subjects

| Subject | Rule of responding |
|---|---|
| `VirtualSubject` | A Poisson process at a constant rate |
| `ScallopSubject` | A rate that rises with the time since the last reinforcer |
| `MatchingSubject` | Responses divided between two operanda according to their reinforcers |
| `TrialSubject` | Correct on a set proportion of trials in matching-to-sample and Go/NoGo |

[Other subjects, and an example with a concurrent schedule](docs/en/parts.md)

## Serial connection

Host and device exchange one JSON object per line. Only the devices and the clock are replaced. `drive` stays the same.

```python
# requires pyserial and a device on the port
import time
from experiment_io.hw.backends.serial import SerialOperandum, SerialReinforcer, open_serial

port = open_serial("/dev/ttyACM0")
lever = SerialOperandum(port, operandum_index=0)
feeder = SerialReinforcer(port, operandum_index=0)
clock = time.monotonic
```

```text
device -> host   {"op": 0, "ts": 1.25, "kind": "response"}
host -> device   {"cmd": "reinforcer", "op": 0, "duration": 3.0}
```

The decision to reinforce can also be placed on the device, where it does not wait for a round trip to the host. [Decisions on the device](docs/en/device-decision.md) Recordings from electrophysiology, photometry, and cameras are aligned in time through [sync pulses](docs/en/sync-pulses.md).

## Rust

The crate in [`crates/experiment-io`](crates/experiment-io) is the interface to an apparatus for programs in Rust: responses, named outputs that are switched on and off, and the state of the link. It has an apparatus without hardware for tests and no implementation for a device. [The apparatus interface in Rust](docs/en/apparatus-interface.md)

## Installation

Python 3.11 or newer is required.

```bash
pip install operantkit-experiment-io operantkit-session-runner
pip install pyserial     # for serial ports
```

The import name is `experiment_io`. The package itself depends on the standard library only.

## Scope

- No program for the device is included. The firmware is written by the user, following the line format above.
- Timing accuracy on real devices is not guaranteed. By default, `drive` reads the devices every millisecond.
- A simulated subject is a model. It shows how a schedule works and does not predict the behavior of an animal.
- The API is not stable.

## Position

| Layer | Package |
|---|---|
| Deciding reinforcement | [contingency-py](https://github.com/OperantKit/contingency-py) |
| Running sessions | [session-runner](https://github.com/OperantKit/session-runner) |
| **Device input and output** | **experiment-io** |
| Recording | [session-recorder](https://github.com/OperantKit/session-recorder) |

Sessions on serial devices can also be run from the command line with [operantkit-cli](https://github.com/OperantKit/operantkit-cli).

## Verification

```bash
pip install -e ".[test]"
pytest
cargo test               # the Rust crate
```

## Documents

- [Devices and simulated subjects](docs/en/parts.md)
- [Serial devices and HIL](docs/en/serial-and-hil.md)
- [Apparatus wire format](https://github.com/OperantKit/contingency-rs/blob/main/docs/en/apparatus-wire.md) (contingency-rs): the messages `HilBridge` exchanges
- [The apparatus interface in Rust](docs/en/apparatus-interface.md): the crate, and what each part of the Python package is in it
- [Notes for AI coding agents](AGENTS.md)

MIT License. [LICENSE](LICENSE)
