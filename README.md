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
| `dock inspect` | `{generation,pose_seq,survey_seq,sample_seq,drive,terminal}`，末两项是肯定见证布尔值 | 保存当前代次维修复核 |
| `dock reset` | `{}` | 空桥复核通过后关闭故障和旧接靠 |
| `dock bench-pose`、`dock bench-support` | 分别为姿态、地面 | 接靠台架专用，换证可触发冻结 |
| `reconcile roster` | `{coupling_seq,entries:[{batch_seq,teams:[{team,count}]}]}` | 提交一次接靠的班组清册，按入桥批次列各班组人数，人数须与入桥实绩一致 |
| `reconcile settle` | `{coupling_seq}` | 空桥时按已入账实绩穷举相容归属，签出整场名额并把可证实班组名额落户 |
| `reconcile supplement` | `{coupling_seq,team,count}` 加 `batch_seq` 或 `request_id` 二选一 | 出口补单：普通出口引用批次序号，遭拒登机请求引用请求号；与既有补单联立无解则整单拒绝 |
| `show`、`geometry show`、`support show`、`dock show` | `--scene ID [--at SEQ]` | 显示全部或分组历史、当前或指定提交时状态；当前视图含拒绝回执 |
| `reconcile show`、`reconcile account` | `show` 同通用参数；`account --scene ID --input FILE`，文件为 `{coupling_seq}` | 分组查看清册、签单、补单；账户视图分列已落户与待落户份额及各班组独立销账能力 |
| `audit` | `--scene ID` | 临时内存库按接受事实重放，核对派生实体，定位首处差异 |

种子 `payload` 由 `mode` 决定。`joint` 提供 `pose,survey,samples,door`，期初姿态须通过常规坡度、占位和空载轮组校验。`geometry` 提供 `pose,survey`。`support` 可提供 `samples`，测算时再指定姿态和人数。`dock` 提供 `pose,survey`，可选 `samples,door`，可独立登记门测、接靠和办理客流。所有 `samples` 都是不同轮位的地面数组。`fixtures/` 提供正常、边界及失败输入，可用同表命令执行。

## 公式和业务状态

- 原点为 O，单位方向为 `u`，`v=(-u_y,u_x)`。`L=a+b`，接缝 `J=a·u`，桥头 `E=L·u`。每步同方向长度改变量各至多 1 m、标高各至多 3/10 m。回转保持长度和标高，每步只转一格。两节坡度为 `z1/a`、`(z2−z1)/b`。普通最大绝对坡度为 1/5，应急为 1/4，均含等值。
- 刚性占位由 O 和 E 各沿横向扩展 1/4 m；同向扫掠取起终最小外接矩形，回转取原点中心、半边长 `L+1/4` 的正方形。闭区间相切算碰撞。
- `A=L−1`，`W=12+N`，`Mx=6(a/2)+6(a+b/2)+N·L`，`My=W·t+N`。`R0=W−Mx/A`，`R±=Mx/(2A)±My/2`。两轮均接触且反力处于 `(0,7]`，楼端为 `[0,16]`。移动检查空载起终反力，客流检查当前及候选人数反力。
- `D=P+q`，`g=(D−E)·u`，`d=(D−E)·v`，`h=H−z2`，`c=1−g`。接靠要求门开、方向相同、`|d|≤1/4`、`|h|≤1/10`、`1/4≤c≤3/4`，并检查普通坡度、静态净空和空载支承。
- `FREE → COUPLED` 由空桥接靠产生。正常流量仅在证据仍当前的 `COUPLED` 状态办理，容量 4，累计入桥等于当前人数加累计入机、累计返楼。空桥解接后回到 `FREE`。在桥有人时所有姿态动作拒绝。
- 驱动故障、接靠期间换用相关证据，或自由态当前地图或地面更新后失效，可使状态进入 `HOLD`。换用相关证据或追加故障会推进代次。应急使用当前净空、应急坡度和撤离前后反力。空桥以当代同证据复核并实时通过静态普通校验后回到 `FREE`，可再办理调平和接靠。

## 班组结算

结算只办离线联合（`joint`）场景中一次接靠的合成班组配额，且不改变客流台账，只向 `team_rosters`、`settlement_vouchers`、`settlement_supplements` 三张只读表追加行，因此既有按人数办理的演练无须先补清册。结算引用同一次接靠的已入账批次：入桥批次提供班组人数，出口实绩决定去向，只有实际 `EXIT_AIRCRAFT` 销为登机（`BOARDING`），普通 `EXIT_TERMINAL` 与冻结后的应急撤离仍归候机楼（`RETURN`）。冻结发生后，从该次故障关联的接靠撤离的人继续对这批人结算。出口只能取该时刻已经入桥、尚未离桥的人，班组名额一经匹配到一次离桥就不能再用。

归属由穷举求解器推断：枚举所有同时满足在桥人数守恒、班组入桥容量和时间先后的完整归属，再统计哪些班组名额在 *每一种* 相容归属中都成立。签单只允许落户这种被所有相容归属证实的名额，不能挑一份刚好对得平的名单签字。

默认签法为 `team_first`（班组优先）：已证实的班组名额直接落到班组账，该班组随即取得独立可用的销账凭据；其余整场名额签为共用待落户份额，保留候选班组证据，等出口补单再从原签单划出。整场的全部席位（两登机、一回楼）在签单时当即生效，待落户份额不计入任何班组的独立销账。另一种整场共用签法是先签一张整场凭据、暂不落户任何班组，两种签法都保证整场席位立即生效，且每个已签班组名额都在所有相容归属中成立。补单成功后系统对全部出口重算归属：补单本身及其逼出的确定名额一并落户，划出的名额在补单行记录原签单序号与来源份额，整场席位数不会因补单增加。补单若与已收补单联立后无任何相容归属，则整单拒绝、不推进场景，同号重送取回原回执。账户视图把 `settled_shares`（已落户，含来源凭据）与 `pending_shares`（待落户）分列，避免同一席同时交给整场和班组重复使用。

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
| `POSE_MISSING`、`SUPPORT_NOT_APPLICABLE`、`SUPPORT_NOT_MEASURED`、`ALIGNMENT_NOT_APPLICABLE`、`NO_ACTIVE_COUPLING`、`NO_ACTIVE_FAULT`、`NO_ACTIVE_REPAIR` | 当前视图的空值原因 |
| `INVALID_INPUT`、`ARGUMENT`、`UNINITIALIZED`、`UNKNOWN_SCHEMA`、`EXECUTION_ERROR` | 输入、命令行、初始化、版本或执行错误 |
| `COUPLING_CLOSED`、`COUPLING_NO_ENTRY`、`ROSTER_MISSING`、`ROSTER_DUPLICATE` | 接靠已关闭、接靠无入桥实绩、缺清册、同接靠清册冲突 |
| `ROSTER_BATCH_UNKNOWN`、`ROSTER_BATCH_DUPLICATE`、`ROSTER_COUNT_MISMATCH`、`ROSTER_INCOMPLETE` | 清册批次不存在、重复、人数不符或未覆盖全部入桥批次 |
| `BRIDGE_OCCUPIED`、`SETTLEMENT_DUPLICATE`、`SETTLEMENT_MISSING`、`UNKNOWN_TEAM` | 非空桥结算、重复签单、未签先补、补单班组不在清册 |
| `EXIT_NOT_BOOKED`、`REQUEST_NOT_FOUND`、`REQUEST_ALREADY_BOOKED`、`SUPPLEMENT_EXCEEDS_EXIT`、`ATTRIBUTION_CONFLICT`、`ATTRIBUTION_TOO_MANY` | 出口未入账、请求号不存在、请求已成实绩、补单超出口人数、归属联立无解、相容归属超枚举上限 |

退出码 `0` 表示成功，`1` 表示业务拒绝、试算未通过或审计不一致，`2` 表示结构或命令输入错误，`3` 表示执行错误。业务写在 `BEGIN IMMEDIATE` 中优先查幂等回执，再检查版本。成功提交同一序号的事件、业务行、投影与回执，异常回滚全事务，拒绝保留回执但不推进版本。历史查询使用当时证据。审计通过公开写入口在临时库重建已接受事件。

## 首版范围

可扩展方向包括非正交连续回转与曲线包络、三节非共线桥体、轮胎与悬架动态分载、柔性接口材料疲劳、摆动机身动态跟随及失联切离、一机多桥、双向客流与无障碍分流、独立地面应急出口与接收交班。
