# シリアルの装置と HIL のプログラム

:gb: [English](../en/serial-and-hil.md)

シリアルの装置。1 行に JSON オブジェクト 1 つ:

```text
device -> host   {"op": 0, "ts": 1.25, "kind": "response"}
host -> device   {"cmd": "reinforcer", "op": 0, "duration": 3.0}
```

pyserial の `Serial` をそのまま渡せます。`io.StringIO` のような文字列のストリームも渡せます。命令は UTF-8 のバイト列で書き、文字列のストリームには文字列で書きます。`timeout=0` では、改行がまだ届いていない途中の行が読めることがあります。`SerialOperandum` はその途中の分を取っておき、残りが届いてから 1 行として読むので、2 回の poll に分かれた反応も失われません。

並立スケジュールでは、1 本のポートで複数のオペランダムを扱えます。このときポートを読むのは `MultiSerialOperandum` だけで、`split()` が `op` ごとに 1 つのオペランダムを返します。`op` は `Conc(...)` の 1 つ目の成分が 0、2 つ目が 1、… です (1 本のポートに `SerialOperandum` を複数付けると、互いに相手の行を捨ててしまいます)。まとめて届いた反応は、オペランダムが違っても、`drive` が届いた順にセッションへ渡します。どのオペランダムにも当たらない `op` の行は捨て、その `op` ごとに 1 回だけ警告します。

```python
# requires pyserial and a device on the port
from experiment_io.hw.backends.serial import MultiSerialOperandum, SerialReinforcer, open_serial

port = open_serial("/dev/ttyACM0")
operanda = MultiSerialOperandum(port, 2).split()
feeders = [SerialReinforcer(port, operandum_index=i) for i in range(2)]
```

セッションの途中でポートが失敗しても、装置に `reopen` (ポートを開き直して新しいストリームを返す関数) を渡してあれば、`drive` はセッションを続けます。セッションの時計、時間に基づくスケジュール、終了条件、ほかのポートの装置は止まりません。`drive` は失敗したポートを閉じ、`reopen` を別のスレッドで 0.5 秒 (`reconnect_interval`) ごとに、成功するまで回数の上限なしで呼びます。`reopen` が出す例外は、種類によらず「まだ開けない」とみなします。失敗の前に届いていた反応は記録されます。ポートが切れている間の反応は記録されません。装置がためておいて後で送ってきた場合は、届いたときのセッション時刻で記録されます。送れなかった強化子の命令は後から送り直さず、セッションはその強化子を普段どおり数えます。

`on_connection` は、そのたびに `PortDisconnected`、`PortReconnected`、`ReinforcerUndelivered` (`experiment_io` から import できます) のどれかを受け取るので、自分の記録に書けます。`drive` 自身がするのは、`reopen` が失敗したときに警告をログに出すことだけです。書くだけのポートが切れたことは、次の命令を送るときに初めて分かります。

`reopen` が無ければ、`drive` は `DeviceDisconnected` (`OSError` の一種。`experiment_io` から import できます) で止まります。`operation` は `"read"` か `"write"`、`__cause__` はポートが出した元の例外です。`drive_device` も、自分の `reopen` が無ければ同じ形で止まります ([機器での判断](device-decision.md) を参照)。どちらの場合も、ポートが開いたまま何も送ってこないことは失敗とみなしません。被験体が反応しないときと見分けが付かないためです。セッションの上限は `max_duration` で決めてください。

```python
# requires pyserial and a device on the port
from experiment_io.hw.backends.serial import SerialOperandum, SerialReinforcer, open_serial

def reopen():
    return open_serial("/dev/ttyACM0")  # pyserial の Serial、timeout=0

port = reopen()
lever = SerialOperandum(port, operandum_index=0, reopen=reopen)
feeder = SerialReinforcer(port, operandum_index=0, reopen=reopen)
```

HIL のプログラム。標準入力と標準出力の 1 行に JSON オブジェクト 1 つ:

```text
host -> program  {"cmd": "start", "session_id": "..."}
                 {"cmd": "reinforcer", "op": 0, "duration": 3.0}
                 {"cmd": "stop"}
program -> host  {"event": "ready", "ts": 0.0}
                 {"event": "response", "op": 0, "ts": 1.25}
                 {"event": "reinforcer_done", "op": 0, "ts": 4.25}
                 {"event": "error", "msg": "..."}
```

時刻 (`ts`) は装置自身の時計の秒です。[セッションの時刻](session-time.md) を参照してください。`HilBridge` に起動するプログラムを渡すには、`binary=` か環境変数 `OPERANTKIT_HIL_BINARY` を使います。

```python
# requires a HIL program that speaks the protocol above
from experiment_io.hw.backends.hil_bridge import HilBridge

bridge = HilBridge(binary="/path/to/hil-program")
```
