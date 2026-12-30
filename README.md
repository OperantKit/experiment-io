# experiment-io

:jp: [日本語版 README](README.ja.md)

experiment-io connects a session to devices. It reads responses from operanda (levers, keys, nose-poke sensors) and operates reinforcer devices (feeders, dippers, pumps), and the same loop runs with virtual subjects in simulated time, with a microcontroller over a serial port, or with a hardware-in-the-loop (HIL) process. Within [OperantKit](https://github.com/OperantKit) it is the hardware abstraction layer (HAL) under [session-runner](https://github.com/OperantKit/session-runner).

- **Test the session without hardware.** Seeded virtual subjects and a manual clock run a whole session in milliseconds, and it repeats exactly.
- **One loop for every backend.** `drive` polls the operanda, passes responses to the session, and has the reinforcer delivered by the device paired with the operandum that produced it.
- **Time-based schedules keep running** when no response arrives, so FI, VI, FT, VT, DRO, and time limits are evaluated.

Notes for AI coding agents are in [AGENTS.md](AGENTS.md).

## Installation


Python 3.11 or newer. Install from PyPI. The distribution is named `operantkit-experiment-io`; the import name is `experiment_io`. It has no dependencies of its own:

```bash
pip install operantkit-experiment-io
pip install pyserial     # optional: only to open a real serial port
```

The example below also needs a session, which comes from session-runner and the packages under it. Install it as well:

```bash
pip install operantkit-session-runner
```

No third-party packages are needed.

## Example

Drive a concurrent FR 5 FR 5 schedule from two virtual operanda, with one feeder per operandum, until ten reinforcers have been delivered:

```python
from contingency_dsl import parse
from contingency import from_dsl
from experiment_core import ReinforcementCountExit
from experiment_io import drive
from experiment_io.hw.backends.virtual import (
    ManualClock, MultiVirtualOperandum, MultiVirtualSubject, RecordingReinforcer,
)
from session_runner import SessionConfig, SessionRunner

clock = ManualClock()
subject = MultiVirtualSubject(rates_hz=[2.0, 0.5], seeds=[1, 2])  # seeded Poisson responders
operanda = MultiVirtualOperandum(subject, clock).split()
feeders = [RecordingReinforcer(operandum_index=i) for i in range(2)]

runner = SessionRunner(
    SessionConfig(
        name="conc-fr",
        schedule=from_dsl(parse("Conc(FR 5, FR 5)")),
        exit_condition=ReinforcementCountExit(count=10),
    ),
    clock=clock,
)
runner.start(start_time=clock())
drive(runner, operanda, feeders, clock, reinforcer_duration=3.0)

print(runner.state_name, runner.component_responses, [len(f.calls) for f in feeders], round(clock(), 1))
# FINISHED [45, 6] [9, 1] 49.8
```

The faster responder (2 responses/s) produced 9 of the 10 reinforcers, each delivered by the feeder paired with the operandum that completed the ratio; the clock includes 3 s of reinforcer access per delivery. Replacing `MultiVirtualOperandum` and `RecordingReinforcer` with `MultiSerialOperandum` and `SerialReinforcer` runs the same session on a microcontroller.

## What is included

| Part | Names | What it does |
|---|---|---|
| Loop | `drive`, `SessionDriverLike` | Runs any session object with the `SessionDriverLike` methods (typically `session_runner.SessionRunner`) from the devices until it finishes; `max_duration` and `max_steps` bound the loop, and `on_response` receives each response with its session time |
| Interfaces | `Clock`, `Operandum`, `Reinforcer`, `ResponseSample` (`experiment_io.hw`) | What a device backend has to provide |
| Virtual devices | `ManualClock`, `VirtualOperandum`, `MultiVirtualOperandum`, `RecordingReinforcer` | Simulated time, simulated operanda, and a reinforcer device that records each delivery |
| Virtual subjects | `VirtualSubject`, `MultiVirtualSubject` | Poisson responders (exponential interresponse times), one per operandum in the multi version |
| | `ScallopSubject` | Response rate grows with time since the last reinforcer: a post-reinforcement pause followed by accelerated responding under FI |
| | `SpacedRespondingSubject` | Interresponse times (IRTs) shaped by which IRTs are reinforced |
| | `IrtCopyistSubject` | Copies the IRTs that were reinforced (Tanno & Silberberg, 2012) |
| | `MprSubject` | Response rate set by the obtained reinforcement rate, the coupling of the schedule (`("FR", n)`, `("VR", n)` or `"interval"`, passed by the experimenter) and the response time, after Killeen's Mathematical Principles of Reinforcement; optional pause of a fraction of the last interval after each reinforcer; published parameters by default (rats on VR, Killeen & Sitomer, 2003; pigeons on FI, Killeen, 2023) |
| | `MatchingSubject` | Shifts responding toward the operandum with the higher local reinforcement rate (melioration; Herrnstein & Vaughan, 1980) |
| | `RaCSubject` | Two operanda (target, alternative) responding by Resurgence as Choice: the values of the options are temporally weighted histories of the session reinforcement rates, so the target recovers when the alternative is extinguished (resurgence); published simulation parameters by default (Shahan & Craig, 2017) |
| | `TrialSubject` (`experiment_io.hw.backends.trial_subject`) | Correct on a set proportion of trials in matching-to-sample and Go/NoGo, with an exponential latency; no learning |
| Serial | `SerialOperandum`, `MultiSerialOperandum`, `SerialReinforcer`, `open_serial` (`experiment_io.hw.backends.serial`) | A device that speaks newline-delimited JSON over any stream with `readline` / `write` / `flush`; `open_serial` opens a real port with pyserial |
| HIL | `HilBridge` (`experiment_io.hw.backends.hil_bridge`) | Starts a HIL program and talks to it over its standard input and output |
| Decision on the device | `drive_device`, `device_schedule_from_spec`, `check_decision_clock`, `probe_fixture` (`experiment_io.device`) | Loads an atomic schedule onto a device that decides the contingency itself, runs it until a number of reinforcers, and fetches the device's report; see [Decision on the device](#decision-on-the-device) |
| Real-time thread | `time_constraint` (`experiment_io.realtime`) | A context manager that runs the calling thread under the macOS time-constraint policy (period = the `poll_interval` you pass, computation = period / 5) and restores the standard policy on exit; elsewhere, or if the call fails, it changes nothing and its `RealtimeResult` says why |

Virtual subjects that serve several operanda do not respond during reinforcer access.

Under yoked VR and VI, `IrtCopyistSubject` reproduces the rate difference of Catania et al. (1977), VR responding faster, but not the convergence of the two rates in the midrange reported by Baum (1993): across pool sizes 5 to 200 and IRT variations (CV) 0.1 to 0.5, the ten-seed median of the reinforcement rate at which its VR / yoked VI rate ratio falls to 1.1 never lies within 300 to 600 reinforcers per hour. The yoked comparison (pool size 70 and CV 0.2, chosen from that sweep) is `tests/laws/test_ratio_vs_interval.py` in [operantkit-py](https://github.com/OperantKit/operantkit-py).

### Wire formats

Serial device, one JSON object per line:

```text
device -> host   {"op": 0, "ts": 1.25, "kind": "response"}
host -> device   {"cmd": "reinforcer", "op": 0, "duration": 3.0}
```

A pyserial `Serial` can be passed as is, and so can a text stream such as `io.StringIO`. Commands are written as UTF-8 bytes, or as text when the stream is a text stream. With `timeout=0` a read can return a line whose newline has not arrived yet; `SerialOperandum` keeps that part and reads the line once the rest arrives, so a response split across two polls is not lost.

For a concurrent schedule, one port can carry several operanda. `MultiSerialOperandum` is then the only reader of the port, and `split()` returns one operandum for each `op`: 0 for the first component of `Conc(...)`, 1 for the second, and so on. (Several `SerialOperandum` on one port would each drop the lines of the others.) `drive` hands responses that arrive together to the session in the order of arrival, also across operanda. Lines whose `op` belongs to no operandum are dropped, with one warning for each such `op`.

```python
# requires pyserial and a device on the port
from experiment_io.hw.backends.serial import MultiSerialOperandum, SerialReinforcer, open_serial

port = open_serial("/dev/ttyACM0")
operanda = MultiSerialOperandum(port, 2).split()
feeders = [SerialReinforcer(port, operandum_index=i) for i in range(2)]
```

When the port fails during a session, `drive` goes on if the devices were given `reopen`, a function that opens the port again and returns the new stream. The session clock, the time-based schedules, the end conditions and the devices on other ports keep running. `drive` closes the failed port and calls `reopen` in a thread, every 0.5 s (`reconnect_interval`) and without a limit, until it succeeds; any exception from `reopen` means "not yet". Responses that arrived before the failure are recorded. Responses made while the port is gone are not, unless the device keeps them and sends them later, in which case they get the session time at which they arrive. A reinforcer command that could not be sent is not sent later, and the session counts that reinforcer as usual.

`on_connection` is called with a `PortDisconnected`, `PortReconnected` or `ReinforcerUndelivered` (importable from `experiment_io`) each time, so that you can write them to your record; `drive` itself only logs a warning when `reopen` fails. A port that is only written to is found to be gone at the next command, not before.

Without `reopen`, `drive` stops with `DeviceDisconnected` (an `OSError`, importable from `experiment_io`), whose `operation` is `"read"` or `"write"` and whose `__cause__` is the port's own error. `drive_device` behaves the same way without its own `reopen` (see [Decision on the device](#decision-on-the-device)). In both cases a port that stays open and silent is not taken for a failure, because silence is also what a subject that does not respond looks like, so bound the session with `max_duration`.

```python
# requires pyserial and a device on the port
from experiment_io.hw.backends.serial import SerialOperandum, SerialReinforcer, open_serial

def reopen():
    return open_serial("/dev/ttyACM0")  # pyserial Serial, timeout=0

port = reopen()
lever = SerialOperandum(port, operandum_index=0, reopen=reopen)
feeder = SerialReinforcer(port, operandum_index=0, reopen=reopen)
```

HIL program, one JSON object per line on its standard input and output:

```text
host -> program  {"cmd": "start", "session_id": "..."}
                 {"cmd": "reinforcer", "op": 0, "duration": 3.0}
                 {"cmd": "stop"}
program -> host  {"event": "ready", "ts": 0.0}
                 {"event": "response", "op": 0, "ts": 1.25}
                 {"event": "reinforcer_done", "op": 0, "ts": 4.25}
                 {"event": "error", "msg": "..."}
```

Timestamps (`ts`) are seconds from the device's own clock; see [Session time](#session-time). Give `HilBridge` the program to start with `binary=` or the `OPERANTKIT_HIL_BINARY` environment variable:

```python
# requires a HIL program that speaks the protocol above
from experiment_io.hw.backends.hil_bridge import HilBridge

bridge = HilBridge(binary="/path/to/hil-program")
```

### Sync pulses

To align a session with devices that record on their own clocks (electrophysiology, photometry, cameras), the device can send the same pulses to all of them while the session runs. Each device records when the pulses came, and its clock is mapped to the apparatus's afterwards. The device decides when to send each pulse and stamps it with its own clock; the host only passes on the settings before the session. **Off by default**: without settings nothing is sent to the device and nothing is recorded.

`SyncPulses` (importable from `experiment_io`) holds the settings:

| Setting | Default | Meaning |
|---|---|---|
| `mode` | `"random"` | `"random"`: the intervals vary, so the sequence shows which pulse is which even when a device missed some (Akam et al., 2022). `"fixed"`: always the same interval, for a device that needs a regular signal; after a missed pulse the match is open |
| `interval` | `5.0` | Seconds from onset to onset: the mean of a uniform distribution from 0.1 to 1.9 times `interval`, or the fixed interval. At most 1000 |
| `width` | `0.05` | Seconds each pulse is on. At least 0.001, and at most half of the shortest interval |
| `seed` | drawn anew | Sets the random intervals. The same seed gives the same ones |

Each pulse arrives as a `SyncPulse` with `id` (from 1; a missing number is a pulse whose line was lost), `device_time` (its onset on the device's clock) and `ts` (session time). How to receive them depends on the backend:

| Backend | How |
|---|---|
| Decision on the device | `drive_device(..., sync_pulses=SyncPulses(), on_sync_pulse=...)` |
| Serial, decision on the host | `configure_sync_pulses(port, SyncPulses())` (`experiment_io.device`) before the session, and `SerialOperandum(..., on_sync_pulse=...)`. `ts` is `None`, because session time is the host's clock |
| Virtual | `SyncPulseClock(SyncPulses(), on_sync_pulse)` in place of `ManualClock`. Nothing is put out; it reports the pulses that a device with the same `seed` would send |

This session on a virtual clock lists the pulses:

```python
from experiment_io import SyncPulses
from experiment_io.hw.backends.virtual import SyncPulseClock

pulses = []
sync_clock = SyncPulseClock(SyncPulses(interval=5.0, seed=7), pulses.append)
sync_clock.advance(20.0)
print([(p.id, p.device_time) for p in pulses])
# [(1, 4.008468), (2, 4.659562), (3, 13.266409), (4, 19.012782)]
```

A device that sends pulses answers one more command and sends one more kind of line. The settings hold for the next session only:

```text
host -> device   {"cmd": "sync_pulse", "mode": "random", "interval": 5.0, "width": 0.05, "seed": 7}
device -> host   {"kind": "sync_pulse_set", ...}   or   {"kind": "error", "code": "...", "msg": "..."}
                 {"kind": "sync_pulse", "id": 1, "ts": 17.2, "seq": 14}
```

To write the pulses to a log, session-recorder has the type `sync_pulse` (`SYNC_PULSE_CODEBOOK`) and `OklSink.write_custom`.

### Session time

The session runs on the `clock` given to `drive`, and on nothing else. `drive` hands each response to the session with `clock()` read at that moment. The device's `ts` stays in `ResponseSample.timestamp` as a record and does not become session time: a line reaches the host 1 to 7 ms after the response (measured on a Teensy 4.1 over USB), after `drive` has already stamped a tick with the host clock, so the device time would move session time backwards and the schedule would stop with `ScheduleStateError: Non-monotonic time`. The device's clock therefore needs no alignment with the host's. In the upstream sources, the Teensy core sends a partly filled transmit buffer 75 µs after the last write to it (`usb_serial.c`, lines [63](https://github.com/PaulStoffregen/cores/blob/27adf000f85619481a47233bb977b64ac41f71d8/teensy4/usb_serial.c#L63) and [390](https://github.com/PaulStoffregen/cores/blob/27adf000f85619481a47233bb977b64ac41f71d8/teensy4/usb_serial.c#L390)), and pyserial's POSIX read with `timeout=0` returns at once when nothing has arrived ([`serialposix.py`, lines 569–578](https://github.com/pyserial/pyserial/blob/a5c48d445fbc1943d4fabf8d9090a50fda3172fd/serial/serialposix.py#L569-L578)), so a line is seen at the first poll after it arrives; the 1 to 7 ms itself is a measurement and does not follow from either source.

For a real device, pass `experiment_io.host_clock()`. It is `time.monotonic`, except where that clock moves in steps longer than 1 ms, and there it is `time.perf_counter`. On Windows with Python 3.11, `time.monotonic` moves in steps of about 15.6 ms: a 50 ms reinforcer was logged as 62 to 78 ms, and as 50.2 to 51.6 ms with `time.perf_counter` (measured on a Teensy 4.1). Call it once per session, because the two clocks have different zero points.

To keep the device's time, pass `on_response`; it receives each sample with the session time it was given:

```python
# requires the runner, lever and feeder from the examples above
log = []
drive(runner, [lever], [feeder], time.monotonic,
      on_response=lambda sample, t: log.append((sample.timestamp, t)))
```

When the driver's `handle_response` / `handle_response_on` accepts a `device_time` keyword, as `session_runner.SessionRunner` does, `drive` also passes the device's time as `device_time=sample.timestamp`, and it reaches the session's events (with session-recorder's `OklSink`, the `device_time` column of `response` lines). Drivers with only the two-argument methods are called as before.

Virtual operanda advance `clock` themselves, so for them the two times are equal.

During reinforcer access `drive` keeps polling every `poll_interval` and hands each arriving response to the session at that moment, polling once more before `end_reinforcement`, so the response lands between `reinforcer_start` and `reinforcer_end` in the record. The session records it without counting it toward the schedule. When several responses arrive in one read, as after a stall of the host or the port, the ones after the response that produced the reinforcer are handed over first, at the start of access, and are recorded without being counted in the same way. The record therefore keeps the order in which the responses arrived. Virtual subjects do not respond during access.

### Decision on the device

Where the contingency is decided is the researcher's choice: on the host (`drive` steps the session) or on the device (`drive_device`). Nothing switches between them on its own. The device speaks JSON lines:

```text
host -> device   {"cmd": "load", "schedule": {"type": "FR", "params": {"n": 5}},
                  "reinforcer": {"op": 0, "duration": 0.05}, "stop_after": {"reinforcers": 20}}
                 {"cmd": "start"}   {"cmd": "stop"}   {"cmd": "report"}
device -> host   {"kind": "loaded", "firmware": "..."}   {"kind": "error", "code": "...", "msg": "..."}
                 {"kind": "started", "ts": 12.5, "seq": 0}
                 {"kind": "response", "op": 0, "ts": 13.1, "seq": 1}
                 {"kind": "reinforcer_start", ...}   {"kind": "reinforcer_end", ...}   {"kind": "stopped", ...}
```

`drive_device` takes the schedule as a `{type, params}` spec (the conformance fixture form) and checks it before the port is opened: only the atomic schedules in `SUPPORTED_ON_DEVICE` pass, and the random ones (`SEEDED_ON_DEVICE`) need a `seed`. A refused schedule raises `DeviceUnsupportedError` with a message that ends in how to run it on the host instead. Session time is the device clock: `on_start(session_start, firmware)` receives the `ts` of `started`, and `on_event` receives each response and reinforcer edge with the device's `ts`. An `error` in answer to `load` raises `DeviceUnsupportedError` and one in answer to `start` raises `OSError`, both with the device's `code` and `msg`. An `error` during the session does not stop it: the returned `DeviceRun` counts them in `n_errors` and keeps the first one's `code` and `msg` in `first_error`. Turning an expression into a spec and writing a log are left to the caller.

Only the number of reinforcers and `max_duration` end the session. What else happens is passed to `on_status` as a `DeviceStatus`:

- **The port fails** (`disconnected`, `reconnected`). With `reopen`, `drive_device` opens the port again as `drive` does, and then only reads: it does not send `load`, `start` or `stop`. It asks for the `report`, because the device may have reached the number of reinforcers and stopped in the meantime; if so, the session ends. Without `reopen`, or before the device has answered `started`, it raises `DeviceDisconnected`.
- **The device stops early** (`stopped`) or restarts. `drive_device` keeps listening and does not load the schedule again. When somebody starts the device, its events go on in the same session (`started`), and the reinforcers of all its runs are added up.
- **The first line after an outage or a restart** (`resumed`). It says whether the device's clock started again and how many lines were lost; either is `None` when it cannot be told.

Session time never goes back. If the device's clock started again, session time goes on by the host's clock up to the first line, and from there by the device's clock plus a constant; `device_time` keeps the device's own value. Lines that the device kept during an outage get the time of the reconnection as `ts`.

`DeviceRun.n_reinforcers` counts the recorded reinforcers, and `reinforcers_exact` is false when the device may have delivered more. The end during an outage is recognized from `n` in the `report`. A device that leaves some reinforcers out of `n` (the Teensy firmware of contingency-bench stops counting at 2,000 and leaves out those that no response preceded, as under FT) can finish during an outage without being noticed, so give `max_duration`.

## Limitations

- The API can still change.
- No firmware is distributed. A serial device has to speak the JSON lines above; you write that program yourself.
- The `contingency-hil` program of [contingency-rs](https://github.com/OperantKit/contingency-rs) is a TCP server with a different message format, so `HilBridge` cannot drive it as is. Without `binary=` or `OPERANTKIT_HIL_BINARY`, `HilBridge` falls back to a built-in relative path that contingency-rs does not build.
- With a real clock, `drive` waits with `time.sleep` and polls every 1 ms by default (`poll_interval`). Hardware timing has not been measured.
- The macOS time-constraint thread (`experiment_io.realtime`) needs no administrator rights, but the kernel puts a thread that runs past its computation time back on the standard policy.
- The virtual subjects are models. They show that the program delivers the schedule you wrote, not what an animal will do.

## Development

```bash
git clone https://github.com/OperantKit/experiment-io && cd experiment-io
python -m venv .venv
.venv/bin/python -m pip install -e ".[test]"
.venv/bin/pytest
```

## References

- Akam, T., Lustig, A., Rowland, J. M., Kapanaiah, S. K., Esteve-Agraz, J., Panniello, M., Márquez, C., Kohl, M. M., Kätzel, D., Costa, R. M., & Walton, M. E. (2022). Open-source, Python-based, hardware and software for controlling behavioural neuroscience experiments. *eLife*, 11, e67846. https://doi.org/10.7554/eLife.67846
- Baum, W. M. (1993). Performances on ratio and interval schedules of reinforcement: Data and theory. *Journal of the Experimental Analysis of Behavior*, 59(2), 245–264. https://doi.org/10.1901/jeab.1993.59-245
- Catania, A. C., Matthews, T. J., Silverman, P. J., & Yohalem, R. (1977). Yoked variable-ratio and variable-interval responding in pigeons. *Journal of the Experimental Analysis of Behavior*, 28(2), 155–161. https://doi.org/10.1901/jeab.1977.28-155
- Herrnstein, R. J., & Vaughan, W. (1980). Melioration and behavioral allocation. In J. E. R. Staddon (Ed.), *Limits to action: The allocation of individual behavior* (pp. 143-176). Academic Press.
- Shahan, T. A., & Craig, A. R. (2017). Resurgence as choice. *Behavioural Processes*, 141, 100–127. https://doi.org/10.1016/j.beproc.2016.10.006
- Tanno, T., & Silberberg, A. (2012). The copyist model of response emission. *Psychonomic Bulletin & Review*, 19(5), 759–778. https://doi.org/10.3758/s13423-012-0267-1

## License

MIT. See [LICENSE](LICENSE).
