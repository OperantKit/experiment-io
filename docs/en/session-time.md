# Session time

:jp: [日本語版](../ja/session-time.md)

The session runs on the `clock` given to `drive`, and on nothing else. `drive` hands each response to the session with `clock()` read at that moment. The device's `ts` stays in `ResponseSample.timestamp` as a record and does not become session time: a line reaches the host 1 to 7 ms after the response (measured on a Teensy 4.1 over USB), after `drive` has already stamped a tick with the host clock, so the device time would move session time backwards and the schedule would stop with `ScheduleStateError: Non-monotonic time`. The device's clock therefore needs no alignment with the host's. In the upstream sources, the Teensy core sends a partly filled transmit buffer 75 µs after the last write to it (`usb_serial.c`, lines [63](https://github.com/PaulStoffregen/cores/blob/27adf000f85619481a47233bb977b64ac41f71d8/teensy4/usb_serial.c#L63) and [390](https://github.com/PaulStoffregen/cores/blob/27adf000f85619481a47233bb977b64ac41f71d8/teensy4/usb_serial.c#L390)), and pyserial's POSIX read with `timeout=0` returns at once when nothing has arrived ([`serialposix.py`, lines 569–578](https://github.com/pyserial/pyserial/blob/a5c48d445fbc1943d4fabf8d9090a50fda3172fd/serial/serialposix.py#L569-L578)), so a line is seen at the first poll after it arrives; the 1 to 7 ms itself is a measurement and does not follow from either source.

For a real device, pass `experiment_io.host_clock()`. It is `time.monotonic`, except where that clock moves in steps longer than 1 ms, and there it is `time.perf_counter`. On Windows with Python 3.11, `time.monotonic` moves in steps of about 15.6 ms: a 50 ms reinforcer was logged as 62 to 78 ms, and as 50.2 to 51.6 ms with `time.perf_counter` (measured on a Teensy 4.1). Call it once per session, because the two clocks have different zero points.

To keep the device's time, pass `on_response`; it receives each sample with the session time it was given:

```python
# requires a runner, a lever and a feeder
log = []
drive(runner, [lever], [feeder], time.monotonic,
      on_response=lambda sample, t: log.append((sample.timestamp, t)))
```

When the driver's `handle_response` / `handle_response_on` accepts a `device_time` keyword, as `session_runner.SessionRunner` does, `drive` also passes the device's time as `device_time=sample.timestamp`, and it reaches the session's events (with session-recorder's `OklSink`, the `device_time` column of `response` lines). Drivers with only the two-argument methods are called as before.

Virtual operanda advance `clock` themselves, so for them the two times are equal.

During reinforcer access `drive` keeps polling every `poll_interval` and hands each arriving response to the session at that moment, polling once more before `end_reinforcement`, so the response lands between `reinforcer_start` and `reinforcer_end` in the record. The session records it without counting it toward the schedule. When several responses arrive in one read, as after a stall of the host or the port, the ones after the response that produced the reinforcer are handed over first, at the start of access, and are recorded without being counted in the same way. The record therefore keeps the order in which the responses arrived. Virtual subjects do not respond during access.
