# 多节拍教学回放语言（rplang）

一门只依赖 Python 标准库的**离线回放语言及执行工具**，资料只涉及教学演练与
合成轨迹。同一份课段程序可以同时交给低频播放器（大屏，每秒一拍）和快节拍
记录端（计数垫，每四分之一秒一拍），并在暂停/恢复、换机、复课时保持确定性
与不重复计分。

## 设计要点如何对应需求

| 需求 | 实现 |
| --- | --- |
| 带时钟的信号，每个时钟有周期和相位 | `clock 名 every 周期 ms phase 相位`，拍集合 = 相位 + k·周期 |
| 延时、保持、采样、明示初值的反馈 | `delay(x, 初值)`、`hold/sample hold`、`x when 时钟`、`初值 -> 反馈` |
| 一拍读哪个值不受消息处理先后影响 | 全局事件按 (时刻, 时钟声明顺序) 合并；delay/fby 读上一拍、hold 读最近发布值，全部为纯函数式确定求值 |
| 代数环以“确实可能相遇的一拍”为准 | 即时依赖图只收录同时钟或 horizon 内能同拍相遇的边，再做环检测；delay/fby 切断即时环 |
| 跨时钟无重采样约定时指出源位置 | 目标周期须为源周期整数倍且 horizon 内确实相遇，否则报带行列号的 `SemanticError` |
| 展示时钟不可达分支不拒绝整课 | 不可达课段只产生告警，输出标记为 Unknown |
| 有限历史终端、窗口缺值标未知 | `Terminal` 环形缓冲按容量裁剪；`window(x, n)` 不足历史以 `Unknown` 补齐 |
| 历史需求超过终端能力由本地端解释 | `LocalInterpreter` 保留完整窗口，与终端共享提示台账 |
| 暂停/恢复不重放已用提示 | `on pause freeze 时钟`；提示台账 `used_cues` 跨暂停与换机持久，重复提示记 `already_scored` |
| 换机接续保留相位与初值 | `EngineSnapshot` 迁移时钟相位、delay/fby/hold/window 全部状态 |
| 按实际呈现与响应时段评分 | 只认 `presented` 中 `once`；`cached`/冻结拍不重复计分；无连续时钟停留证据记 `pending`（待核）|
| 差异归因 | `diff` 区分 source_changed / clock_changed / input_changed / recovery_gap / identical |
| 另一组周期与反馈配置可继续编译运行复课 | `alternatives`/配置文件经 `apply_config` 后走完整编译与运行 |

## 语言语法

```
clock 名 every 数值 (ms|s) phase 数值 [ms]
signal 名 on 时钟 = 表达式
signal 名 on 时钟 = input 序列名
segment 名 on 时钟 active 起[:止]
  signal ...
  score dwell 示范信号 [with 响应信号] [over 阈值] [for N ticks]
  score match 示范信号 with 响应信号 [on 时钟] [within 时限ms]
score ...                     # 也可写在顶层
on pause freeze 时钟
```

表达式（优先级从低到高）：`初值 -> 反馈`、`or`、`and`、`not`、比较、
`+ -`、`* / %`、`when 时钟` 后缀，以及原子：

- 数值/`true`/`false`/`unknown`
- `hold x` 或 `sample hold x`：零阶保持到较慢时钟
- `x when 时钟`：在共同拍下采样到目标时钟
- `delay(x, 初值)`：同时钟单位延迟，初值必须明示
- `window(x, n)`：最近 n 拍固定长度窗口，缺值为 `unknown`
- `if 条件 then a else b`
- 内置 `abs/min/max` 与教学函数 `response(x)`

注释以 `#` 起到行尾。

## 三值逻辑

`unknown` 是显式单例，贯穿算术、比较、窗口与暂停拍：

- 任何算术/函数遇到 `unknown` 传播为 `unknown`（除 0 也得 `unknown`）；
- `and/or` 做短路三值判断；`if` 条件为 `unknown` 时两支都求值以维持
  delay/window 副作用，结果为 `unknown`；
- 窗口不足历史、暂停冻结拍、不可达分支、输入轨迹缺采样，统一是 `unknown`。

## 资料契约（records.json）

时间单位为虚拟毫秒。字段：

- `clocks`：每个时钟的 `[周期, 相位]`，与源码声明核对；
- `caps`：终端能力，`history` 为可保留的已完成独立节拍数；
- `samples`：合成输入 `[时间, 值]`；
- `control`：`start/pause/resume` 与 `move [from,to,time]`（换机）；
- `presented`：画面回执 `[时钟, 拍时刻, "once"|"cached"]`；
- `responses`：学员响应 `[时间, "时钟/拍时刻"]`；
- `published_plan`：下发窗口与起始相位；
- `pause_mode`：`keep_source_clock_suspend_screen_delivery`（源时钟继续、
  被 freeze 的展示时钟暂停投递，恢复不补拍）；
- `alternatives`：替代周期/相位/反馈初值配置。

## 命令行

```bash
python3 -m rplang.cli compile 课段.txt [--horizon MS]
python3 -m rplang.cli run 课段.txt 记录.json [--config cfg.json] \
        [--out run.json] [--run-id 名]
python3 -m rplang.cli resume 课段.txt 记录.json run.json [--out r2.json]
python3 -m rplang.cli diff run1.json run2.json
python3 -m rplang.cli configs 课段.txt 记录.json
```

`run` 产出的运行记录含：源/配置/输入哈希、时钟指纹、各终端实际可用信号
（`availability`）、逐拍观察、评分依据、暂停区间与换机快照摘要。`resume`
按记录中的时钟指纹重建相位，并把已评分提示标记为 `already_scored`，
保证回看不会把同一段停留重复计分。

## 作为库使用

```python
from rplang.runner import run_lesson
from rplang.records import load_records

records = load_records("samples/records.json")
result = run_lesson(open("samples/lesson.txt").read(), records, run_id="t1")
for item in result.record.scores:
    print(item["cue_id"], item["status"], item["basis"])
```

## 测试

```bash
python3 -m unittest -v          # 含原有交接校验
python3 -m unittest discover -s tests -v
```

测试覆盖时钟相遇数学、确定性重放、跨时钟约定与源位置报错、代数环、
delay/fby 反馈、窗口 Unknown、暂停冻结、终端容量与本地解释、提示去重、
换机接续、dwell/match 评分、复课不重复计分、差异归因与替代配置。

## 资料安全

样本均为虚构教学数据。读取外部资料目录时建议用隔离环境运行，例如
`python3 -I`，并把资料放在独立目录、以路径参数传入。
