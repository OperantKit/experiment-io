# Serial devices and HIL programs

:jp: [日本語版](../ja/serial-and-hil.md)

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

Without `reopen`, `drive` stops with `DeviceDisconnected` (an `OSError`, importable from `experiment_io`), whose `operation` is `"read"` or `"write"` and whose `__cause__` is the port's own error. `drive_device` behaves the same way without its own `reopen` (see [Decision on the device](device-decision.md)). In both cases a port that stays open and silent is not taken for a failure, because silence is also what a subject that does not respond looks like, so bound the session with `max_duration`.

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

Timestamps (`ts`) are seconds from the device's own clock; see [Session time](session-time.md). Give `HilBridge` the program to start with `binary=` or the `OPERANTKIT_HIL_BINARY` environment variable:

```python
# requires a HIL program that speaks the protocol above
from experiment_io.hw.backends.hil_bridge import HilBridge

bridge = HilBridge(binary="/path/to/hil-program")
```
