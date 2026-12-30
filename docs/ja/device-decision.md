# 機器での判断

:gb: [English](../en/device-decision.md)

随伴性をどこで判断するかは研究者が選びます。ホスト (`drive` がセッションを進める) か、機器 (`drive_device`) かです。どちらかへ勝手に切り替わることはありません。機器とは JSON の行でやりとりします:

```text
host -> device   {"cmd": "load", "schedule": {"type": "FR", "params": {"n": 5}},
                  "reinforcer": {"op": 0, "duration": 0.05}, "stop_after": {"reinforcers": 20}}
                 {"cmd": "start"}   {"cmd": "stop"}   {"cmd": "report"}
device -> host   {"kind": "loaded", "firmware": "..."}   {"kind": "error", "code": "...", "msg": "..."}
                 {"kind": "started", "ts": 12.5, "seq": 0}
                 {"kind": "response", "op": 0, "ts": 13.1, "seq": 1}
                 {"kind": "reinforcer_start", ...}   {"kind": "reinforcer_end", ...}   {"kind": "stopped", ...}
```

`drive_device` はスケジュールを `{type, params}` の形 (適合試験の fixture と同じ形) で受け取り、ポートを開く前に検めます。通るのは `SUPPORTED_ON_DEVICE` の単一スケジュールだけで、乱数を使うもの (`SEEDED_ON_DEVICE`) には `seed` が要ります。通らないスケジュールは `DeviceUnsupportedError` になり、そのメッセージの最後にホストで動かす方法が書かれます。セッションの時刻は機器の時計です。`on_start(session_start, firmware)` は `started` の `ts` を受け取り、`on_event` は反応と強化子の始まり・終わりを機器の `ts` 付きで 1 つずつ受け取ります。`load` への返事が `error` なら `DeviceUnsupportedError`、`start` への返事が `error` なら `OSError` になり、どちらにも機器の `code` と `msg` が入ります。セッション中の `error` ではセッションは止まりません。戻り値の `DeviceRun` の `n_errors` がその件数で、`first_error` が最初の 1 件の `code` と `msg` です。式から形への変換とログの書き込みは、呼び出し側が行います。

セッションを終わらせるのは、強化子の数と `max_duration` だけです。ほかに起きたことは、`DeviceStatus` として `on_status` に渡します:

- **ポートが切れたとき** (`disconnected`、`reconnected`)。`reopen` があれば、`drive` と同じようにポートを開き直し、その後は読むだけです。`load`、`start`、`stop` は送りません。切れている間に機器が決めた数の強化子に達して止まっていることがあるので、`report` を求め、達していればセッションを終えます。`reopen` が無いときと、機器が `started` を返す前は、`DeviceDisconnected` を出します。
- **機器が途中で止まったとき** (`stopped`) と、再起動したとき。`drive_device` は受信を続け、スケジュールを入れ直しません。誰かが機器を開始させると、その後の事象は同じセッションに続き (`started`)、強化子の数は前の分と通算します。
- **切断か再起動の後の最初の行** (`resumed`)。機器の時計が始めからになったかと、失われた行の数が入ります。分からないものは `None` です。

セッションの時刻は逆戻りしません。機器の時計が始めからになったときは、最初の行まではホストの時計で進め、その後は機器の時計に一定の値を足します。機器自身の値は `device_time` に残ります。切断の間に機器がためていた行の `ts` は、再接続した時刻になります。

`DeviceRun.n_reinforcers` は記録できた強化子の数です。機器がそれより多く出した可能性があるときは、`reinforcers_exact` が偽になります。切断の間に終わったことは、`report` の `n` で見分けます。`n` に入らない強化子がある機器では、切断の間に終わっても気づけないことがあるので、`max_duration` を付けてください。たとえば contingency-bench の Teensy のファームウェアは、2,000 で数えるのをやめ、FT のように反応が先に無い強化子は数えません。
