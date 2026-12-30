# Decision on the device

:jp: [日本語版](../ja/device-decision.md)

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
