# セッションの時刻

:gb: [English](../en/session-time.md)

セッションは `drive` に渡した `clock` だけで進みます。`drive` は反応をセッションに渡すとき、その瞬間の `clock()` を時刻にします。装置の `ts` は `ResponseSample.timestamp` に記録として残り、セッションの時刻にはなりません。装置の行がホストに届くのは反応の 1〜7 ミリ秒後 (Teensy 4.1 と USB で測った値) で、そのときには `drive` がホストの時計で tick を既に進めています。装置の時刻を使うとセッションの時刻が戻り、スケジュールが `ScheduleStateError: Non-monotonic time` で止まります。そのため、装置の時計をホストの時計に合わせる必要はありません。上流のソースでは、Teensy のコアは、埋まっていない送信バッファを最後の書き込みから 75 マイクロ秒後に送り (`usb_serial.c` の [63](https://github.com/PaulStoffregen/cores/blob/27adf000f85619481a47233bb977b64ac41f71d8/teensy4/usb_serial.c#L63) 行と [390](https://github.com/PaulStoffregen/cores/blob/27adf000f85619481a47233bb977b64ac41f71d8/teensy4/usb_serial.c#L390) 行)、pyserial の POSIX 版の read は `timeout=0` なら何も届いていないときすぐ戻る ([`serialposix.py` の 569〜578 行](https://github.com/pyserial/pyserial/blob/a5c48d445fbc1943d4fabf8d9090a50fda3172fd/serial/serialposix.py#L569-L578)) ので、行は届いた後の最初の poll で読まれます。1〜7 ミリ秒という値そのものは測定値で、どちらのソースからも導けません。

実際の装置では `experiment_io.host_clock()` を渡します。中身は `time.monotonic` で、その刻みが 1 ミリ秒より粗い環境でだけ `time.perf_counter` になります。Windows の Python 3.11 では `time.monotonic` が約 15.6 ミリ秒ずつ進むため、50 ミリ秒の強化子が 62〜78 ミリ秒と記録されました。`time.perf_counter` では 50.2〜51.6 ミリ秒でした (Teensy 4.1 で測った値)。2 つの時計は起点が違うので、1 つのセッションで呼ぶのは 1 回だけにします。

装置の時刻を残すには `on_response` を渡します。各サンプルと、それに付けたセッションの時刻を受け取ります。

```python
# requires a runner, a lever and a feeder
log = []
drive(runner, [lever], [feeder], time.monotonic,
      on_response=lambda sample, t: log.append((sample.timestamp, t)))
```

セッションの `handle_response` / `handle_response_on` が `device_time` キーワードを受け付けるとき (`session_runner.SessionRunner` は受け付けます)、`drive` は装置の時刻も `device_time=sample.timestamp` として渡し、それがセッションの出来事に入ります (session-recorder の `OklSink` なら `response` 行の `device_time` 列)。2 引数のメソッドだけを持つセッションは、これまでどおりに呼ばれます。

仮想のオペランダムは自分で `clock` を進めるので、2 つの時刻は同じです。

強化子への接近中も、`drive` は `poll_interval` ごとに装置を読み、届いた反応をその時点でセッションに渡します。`end_reinforcement` の前にもう一度読むので、接近中の反応は記録の `reinforcer_start` と `reinforcer_end` のあいだに並びます。セッションはそれを記録しますが、スケジュールには数えません。ホストやポートが一時的に止まった後のように、1 回の読み取りで反応がまとめて届いたときは、強化子を生んだ反応より後の分を接近の始めに先に渡し、同じように、数えずに記録します。そのため、記録は反応が届いた順に並びます。仮想被験体は接近中は反応しません。
