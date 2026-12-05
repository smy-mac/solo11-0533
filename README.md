# 桥口对位簿

离线登机桥接靠、故障撤离与重新接靠演练器。使用 Python 3.11+、SQLite 和标准库。场景中的机场、飞机及观测均为教学合成量。模型采用单桥、两节同轴、四个正交方向的离散步。

```sh
work=$(mktemp -d)
python3 -B -m boarding_bridge --help
python3 -B -m boarding_bridge --db "$work/bridge.db" init
python3 -B -m boarding_bridge --db "$work/bridge.db" load-seed --input fixtures/joint.json
python3 -B -m boarding_bridge --db "$work/bridge.db" show --scene joint
python3 -B -m boarding_bridge --db "$work/bridge.db" demo
python3 -B -m boarding_bridge --db "$work/bridge.db" audit --scene demo-freeze
python3 -B -m unittest discover -s tests -v
```

`demo` 也支持空库，演练场景使用 `demo-obstacle`、`demo-support`、`demo-normal` 和 `demo-freeze`。重复执行返回原回执。`init` 可重入。建议用 `mktemp -d` 存放数据库和自建请求文件。

## 命令与数据

以下省略命令前缀 `python3 -B -m boarding_bridge --db PATH`。每条写命令接受 `--input FILE`，写入文件的结构如下。

```json
{"scene_id":"joint","request_id":"approach-1","expected_version":1,"payload":{"a":"3","b":"3","z1":"3/10","z2":"3/5","direction":0}}
```

本例用于 `geometry move`。`scene_id` 为空间内的场景标识，`request_id` 在场景内唯一。`expected_version` 使用前一条成功写回执的 `version`。失败回执可原样重取。改变业务输入或证据后应使用新请求标识。

- **姿态**字段为 `a,b,z1,z2,direction`。方向 `0,1,2,3` 依次沿 `+x,+y,-x,-y`。两长度为 2–4 m 的 1/2 m 网格，两标高为 0–2 m 的 1/20 m 网格。
- **地图**字段为 `observation,rectangles`。矩形元素为 `{"id":"禁区名称","bounds":["xmin","xmax","ymin","ymax"]}`。坐标 −20 至 20 m，轴下界小于上界。同图 ID 唯一。空数组明确表示空图。
- **地面**字段为 `observation,direction,A,t,plus_contact,minus_contact`。轮轴位置 `A` 为 3–7 m 的 1/2 m 网格，偏心 `t` 为 −2 至 2 m。两个接触字段是 JSON 布尔值。
- **门测**字段为 `observation,model,P,q,H,direction,open`。二维停位位置 `P` 与机型固定偏移 `q` 各有两个 −20 至 20 m 分量，门槛 `H` 为 0–2 m。`model` 和 `q` 在场景第一次门测后固定。
- 地图、门测和每个 `(direction,A)` 地面流各自使用严格递增的正整数 `observation`。其他整数使用非负 JSON 整数。物理量传十进制或分数字符串，原始分子绝对值和正分母均至多 1000000。结果为既约分数字符串，力使用 kN，力矩使用 kN·m，坡度为无量纲比值。

| 命令 | 输入或查询参数 | 办理结果 |
| --- | --- | --- |
| `load-seed` | `expected_version=0`，载荷见下文 | 创建场景，版本为 1 |
| `geometry assess` | `--scene ID --input FILE`，文件为裸姿态 | 试算目标坡度、行程、扫掠、联锁和联合场景的轮载 |
| `geometry move` | 姿态 | 提交一步和原姿态引用 |
| `geometry survey` | 地图 | 全量换图并联动冻结 |
| `support sample` | 地面；或轮组台架专用 `{ground,pose,people}` | 登记一版地面，台架扩展同时保存测算证据 |
| `support assess` | `--scene ID`；台架须加 `--input FILE`，文件为 `{pose,people}` | 给出静态反力和拒绝依据；联合场景使用账本姿态和人数 |
| `dock observe` | 门测 | 登记新门测，提供当前 `g,d,h,c` |
| `dock couple`、`dock release` | `{}` | 空桥接靠、关闭接靠各自办理 |
| `dock flow` | `{kind,count}`；`count` 为 1–4 | `ENTER_TERMINAL` 入桥，`EXIT_AIRCRAFT` 入机，`EXIT_TERMINAL` 返楼 |
| `dock fault` | `{reason}`，故障描述字符串 | 冻结并推进故障代次 |
| `dock evacuate` | `{}` | 应急返回楼端一人 |
| `dock inspect` | 旧式点验 `{generation,pose_seq,survey_seq,sample_seq,drive,terminal}`；或范围签认 `{generation,pose_seq,maps,samples,witnesses,drive,terminal}`，末两项是肯定见证布尔值 | 旧式保存当前代次维修复核；范围式签出可随观测更新继续使用的复位许可（仅联合场景空桥 HOLD） |
| `dock reset` | `{}` | 空桥复核通过后关闭故障和旧接靠 |
| `dock bench-pose`、`dock bench-support` | 分别为姿态、地面 | 接靠台架专用，换证可触发冻结 |
| `show`、`geometry show`、`support show`、`dock show` | `--scene ID [--at SEQ]` | 显示全部或分组历史、当前或指定提交时状态；当前视图含拒绝回执 |
| `audit` | `--scene ID` | 临时内存库按接受事实重放，核对派生实体，定位首处差异 |

种子 `payload` 由 `mode` 决定。`joint` 提供 `pose,survey,samples,door`，期初姿态须通过常规坡度、占位和空载轮组校验。`geometry` 提供 `pose,survey`。`support` 可提供 `samples`，测算时再指定姿态和人数。`dock` 提供 `pose,survey`，可选 `samples,door`，可独立登记门测、接靠和办理客流。所有 `samples` 都是不同轮位的地面数组。`fixtures/` 提供正常、边界及失败输入，可用同表命令执行。

## 公式和业务状态

- 原点为 O，单位方向为 `u`，`v=(-u_y,u_x)`。`L=a+b`，接缝 `J=a·u`，桥头 `E=L·u`。每步同方向长度改变量各至多 1 m、标高各至多 3/10 m。回转保持长度和标高，每步只转一格。两节坡度为 `z1/a`、`(z2−z1)/b`。普通最大绝对坡度为 1/5，应急为 1/4，均含等值。
- 刚性占位由 O 和 E 各沿横向扩展 1/4 m；同向扫掠取起终最小外接矩形，回转取原点中心、半边长 `L+1/4` 的正方形。闭区间相切算碰撞。
- `A=L−1`，`W=12+N`，`Mx=6(a/2)+6(a+b/2)+N·L`，`My=W·t+N`。`R0=W−Mx/A`，`R±=Mx/(2A)±My/2`。两轮均接触且反力处于 `(0,7]`，楼端为 `[0,16]`。移动检查空载起终反力，客流检查当前及候选人数反力。
- `D=P+q`，`g=(D−E)·u`，`d=(D−E)·v`，`h=H−z2`，`c=1−g`。接靠要求门开、方向相同、`|d|≤1/4`、`|h|≤1/10`、`1/4≤c≤3/4`，并检查普通坡度、静态净空和空载支承。
- `FREE → COUPLED` 由空桥接靠产生。正常流量仅在证据仍当前的 `COUPLED` 状态办理，容量 4，累计入桥等于当前人数加累计入机、累计返楼。空桥解接后回到 `FREE`。在桥有人时所有姿态动作拒绝。
- 驱动故障、接靠期间换用相关证据，或自由态当前地图或地面更新后失效，可使状态进入 `HOLD`。换用相关证据或追加故障会推进代次。应急使用当前净空、应急坡度和撤离前后反力。空桥以当代同证据复核并实时通过静态普通校验后回到 `FREE`，可再办理调平和接靠。

### 范围签认与换证

仅联合场景的空桥 `HOLD` 可办理范围式 `dock inspect`。载荷含至多八张候选地图 `maps`、至多八份同轮位候选样本 `samples`，以及两端共同见证的配对清单 `witnesses`（每项为 `{survey,sample}`）。候选按现有地图、地面格式校验，以忽略观测序号后的规范化内容识别；内容重复的候选或见证在输入层直接拒绝，候选必须包含当前地图与当前轮位样本，见证只能引用候选内内容。预先送验的候选不会登记为实际观测。

签认只接受同时满足以下条件的配对：两端对该配对有肯定见证（`drive`、`terminal` 均为真），且以签认时桥身姿态通过普通坡度、静态净空（相切即 `OBSTACLE`）与空载轮载核定（双轮接触仍可能判 `INSTABILITY`/`OVERLOAD`）。值班台只下发一份签认单，地图班与轮组班各持一张准用清单；两张清单必须构成完整双团——任取一张准用图与一份准用样本，该配对都已见证且静态合格，因此不会暗中授权未见证组合。当前组合本身不合格时报验不生效。

默认取舍与候选排列顺序无关：在所有包含当前地图、当前样本的双团中，先最大化可交接配对数，配对数相同时优先保留更多准用地图（优先保住地图班先换的机会），再以规范化内容字典序确定唯一结果。回执 `detail` 给出 `policy`、`pairs`、两张清单 `maps`/`samples` 及其内容、被剔除组合及理由 `exclusions`、合格但未见证的 `unwitnessed`。

签认后从常规入口报送更高序号的地图或当前轮位样本：新观测内容落在对应清单内时实际登记观测，保持 `HOLD` 与原故障代次，许可继续有效，随后可直接用新观测 `dock reset`；落在清单外时观测同样入账，但许可立即失效并按原语义推进故障代次，复位拒绝。门测更新、显式报故障及其他原本推进代次的动作照旧撤销该代许可。用更高序号把两侧报回旧内容也不会恢复旧许可，重开账簿后旧回执仍按幂等取原值。实际复位以当前观测重新做静态校验，成功后关闭故障与可能遗留的接靠，回到 `FREE`。旧式点验请求（带 `survey_seq,sample_seq`）与旧账完全照原语义办理。

## 理由码与退出码

| 理由码 | 含义 |
| --- | --- |
| `NO_MOTION`、`TRAVEL`、`TURN_STEP`、`SLOPE` | 无动作、超步幅、非法回转、指定段超坡 |
| `MAP_MISSING`、`OBSTACLE` | 缺地图、静态占位或扫掠撞禁区 |
| `SUPPORT_MISSING`、`CONTACT`、`INSTABILITY`、`OVERLOAD` | 缺轮位证据、轮未接触、非正轮载或楼端负反力、额定载荷超限 |
| `DOOR_MISSING`、`DOOR_CLOSED`、`DIRECTION`、`LATERAL`、`HEIGHT`、`GAP`、`COMPRESSION` | 缺门测、门关闭、朝向错误、横偏大、高差大、间隙大、压缩大 |
| `OCCUPIED`、`HOLD`、`RELEASE_REQUIRED`、`NOT_FREE`、`NOT_COUPLED`、`NOT_HOLD` | 人数或状态阻断 |
| `STALE_COUPLING`、`INVENTORY`、`CAPACITY` | 接靠证据过期、人数不足、容量超限 |
| `STALE_GENERATION`、`STALE_EVIDENCE`、`NEGATIVE_WITNESS`、`REPAIR_REQUIRED` | 旧代次、旧引用、维修见证不肯定、缺当前复核 |
| `LATE_OBSERVATION`、`AIRCRAFT_CONFIG`、`SAMPLE_POSITION` | 迟到或同序、机型参数不符、测算轮位与样本不符 |
| `VERSION_CONFLICT`、`REQUEST_ID_CONFLICT`、`SCENE_EXISTS`、`SCENE_MISSING`、`MODE`、`BENCH_ONLY` | 版本、回执、场景或台架约束 |
| `POSE_MISSING`、`SUPPORT_NOT_APPLICABLE`、`SUPPORT_NOT_MEASURED`、`ALIGNMENT_NOT_APPLICABLE`、`NO_ACTIVE_COUPLING`、`NO_ACTIVE_FAULT`、`NO_ACTIVE_REPAIR`、`NO_ACTIVE_PERMIT` | 当前视图的空值原因 |
| `INVALID_INPUT`、`ARGUMENT`、`UNINITIALIZED`、`UNKNOWN_SCHEMA`、`EXECUTION_ERROR` | 输入、命令行、初始化、版本或执行错误 |

退出码 `0` 表示成功，`1` 表示业务拒绝、试算未通过或审计不一致，`2` 表示结构或命令输入错误，`3` 表示执行错误。业务写在 `BEGIN IMMEDIATE` 中优先查幂等回执，再检查版本。成功提交同一序号的事件、业务行、投影与回执，异常回滚全事务，拒绝保留回执但不推进版本。历史查询使用当时证据。审计通过公开写入口在临时库重建已接受事件。

## 首版范围

可扩展方向包括非正交连续回转与曲线包络、三节非共线桥体、轮胎与悬架动态分载、柔性接口材料疲劳、摆动机身动态跟随及失联切离、一机多桥、双向客流与无障碍分流、独立地面应急出口与接收交班。
