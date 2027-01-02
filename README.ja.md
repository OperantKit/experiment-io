# experiment-io

:gb: [English README](README.md)

**実験装置の抽象層。**

オペランダム・強化子の提示装置・時計を 3 つのプロトコルとして定め、それらを通じてセッションを駆動する。模擬の被験体と実際の装置は、同じプロトコルの異なる実装である。装置を替えても、スケジュールと駆動の手続きは変わらない。

| プロトコル | 契約 |
|---|---|
| `Operandum` | `poll()` は、前回の呼び出し以後の反応を返す。 |
| `Reinforcer` | `deliver(duration)` は、強化子を `duration` 秒提示する。 |
| `Clock` | 呼び出すと、単調に進む時刻を秒で返す。 |

## 保証

- **時刻の一元性。** セッションの時刻は、与えられた 1 つの時計だけで進む。装置が付けた時刻は記録に残し、判定には用いない。
- **到着順の保存。** 1 度にまとめて届いた反応も、届いた順にセッションへ渡す。強化を生じた反応より後に届いた分は、記録し、次の要求には数えない。
- **切断の明示。** ポートの失敗を沈黙として扱わない。再接続の手段を与えなければ `DeviceDisconnected` で終え、与えればセッションの時間を止めずに再接続を試みる。
- **遅延提示の禁止。** 切断により送れなかった強化子を、後から提示しない。
- **模擬の再現性。** 乱数の種を定めた模擬の被験体と `ManualClock` は、同一のセッションを再現する。

[セッションの時刻](docs/ja/session-time.md) · [切断と再接続](docs/ja/serial-and-hil.md)

## インタフェース

装置を持たないセッションの全体を示す。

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
lever = VirtualOperandum(0, VirtualSubject(rate_hz=2.0, seed=1), clock)  # 毎秒平均 2 回のポアソン反応
feeder = RecordingReinforcer(operandum_index=0)

session = SessionRunner(
    SessionConfig("demo", from_dsl(parse("FR 5")), ReinforcementCountExit(count=10)),
    clock=clock,
)
session.start(clock())
drive(session, [lever], [feeder], clock, reinforcer_duration=3.0)

print(session.total_responses, len(feeder.calls), round(clock(), 1))  # 50 10 53.6
```

反応 50 回、強化子 10 回、セッション時間 53.6 秒。時間は模擬であり、実時間を待たない。

## 模擬の被験体

| 被験体 | 反応の規則 |
|---|---|
| `VirtualSubject` | 一定の率のポアソン過程 |
| `ScallopSubject` | 直前の強化子からの時間とともに率が上がる |
| `MatchingSubject` | 強化子の配分に応じて、2 つのオペランダムに反応を分ける |
| `TrialSubject` | 見本合わせと Go/NoGo で、決めた割合の試行に正答する |

[ほかの被験体と、並立スケジュールの例](docs/ja/parts.md)

## シリアル接続

装置とは、1 行に 1 つの JSON をやり取りする。装置と時計だけを差し替え、`drive` は変えない。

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

強化の判定を装置に置くこともできる。判定がホストとの往復を待たない。[機器での判断](docs/ja/device-decision.md) 電気生理・フォトメトリ・カメラの記録とは、[同期パルス](docs/ja/sync-pulses.md)によって時刻を対応づける。

## Rust

[`crates/experiment-io`](crates/experiment-io) の crate は、Rust のプログラムのための装置のインタフェースである。反応、入・切できる名前つきの出力、接続の状態を定める。機材を使わない試験用の装置を含み、実際の装置につなぐ実装は含まない。[Rust の装置のインタフェース](docs/ja/apparatus-interface.md)

## 導入

Python 3.11 以上を要する。

```bash
pip install operantkit-experiment-io operantkit-session-runner
pip install pyserial     # シリアルポートを用いるとき
```

import 名は `experiment_io` である。本体は標準ライブラリのみに依存する。

## 境界

- 装置側のプログラムを含まない。ファームウェアは、上の行形式に従って利用者が用意する。
- 実装置での時間の精度を保証しない。`drive` は既定で 1 ミリ秒ごとに装置を読む。
- 模擬の被験体はモデルである。示すのはスケジュールの働きであり、動物の行動の予測ではない。
- API は安定していない。

## 位置

| 層 | パッケージ |
|---|---|
| 強化の判定 | [contingency-py](https://github.com/OperantKit/contingency-py) |
| セッションの進行 | [session-runner](https://github.com/OperantKit/session-runner) |
| **装置の入出力** | **experiment-io** |
| 記録 | [session-recorder](https://github.com/OperantKit/session-recorder) |

シリアルの装置でのセッションは、[operantkit-cli](https://github.com/OperantKit/operantkit-cli) のコマンドからも実行できる。

## 検証

```bash
pip install -e ".[test]"
pytest
cargo test               # Rust の crate
```

## 文書

- [装置と模擬の被験体](docs/ja/parts.md)
- [シリアルの装置と HIL](docs/ja/serial-and-hil.md)
- [装置との通信形式](https://github.com/OperantKit/contingency-rs/blob/main/docs/ja/apparatus-wire.md) (contingency-rs): `HilBridge` がやりとりするメッセージ
- [Rust の装置のインタフェース](docs/ja/apparatus-interface.md): crate の説明と、Python のパッケージの各部分との対応
- [AI のコーディングエージェント向けの案内](AGENTS.md)

MIT ライセンス。[LICENSE](LICENSE)
