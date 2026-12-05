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
| `dock flow` | `{kind,count}`；`count` 为 1–4 | `ENTER_TERMINAL` 入桥，`EXIT_AIRCRAFT` 入机，`EXIT_TERMINAL` 返楼（仅未启用具名站位的接靠） |
| `dock lane-dispatch` | `{items:[{ref?,passenger,action,sides?}],policy?}` | 具名报送并签出放行单；每张单只准一人一个明确动作，返回已签单与各请求处置 |
| `dock lane-report` | `{slip? 或 request?,result,witness?,note?}` | 对一张已签单回报 `EXECUTED`/`NOT_EXECUTED`；执行才改站位与实绩，未执行只结单 |
| `dock fault` | `{reason}`，故障描述字符串 | 冻结并推进故障代次 |
| `dock evacuate` | `{}` 或 `{passenger,witness?,note?}` | 应急返回楼端一人；具名台账启用且有未结单时先报 `LANE_OPEN_ACTIONS`，否则按 `passenger` 具名应急撤离 |
| `dock inspect` | `{generation,pose_seq,survey_seq,sample_seq,drive,terminal}`，末两项是肯定见证布尔值 | 保存当前代次维修复核 |
| `dock reset` | `{}` | 空桥复核通过后关闭故障和旧接靠 |
| `dock bench-pose`、`dock bench-support` | 分别为姿态、地面 | 接靠台架专用，换证可触发冻结 |
| `show`、`geometry show`、`support show`、`dock show` | `--scene ID [--at SEQ]` | 显示全部或分组历史、当前或指定提交时状态；当前视图含拒绝回执 |
| `audit` | `--scene ID` | 临时内存库按接受事实重放，核对派生实体，定位首处差异 |

种子 `payload` 由 `mode` 决定。`joint` 提供 `pose,survey,samples,door`，期初姿态须通过常规坡度、占位和空载轮组校验。`geometry` 提供 `pose,survey`。`support` 可提供 `samples`，测算时再指定姿态和人数。`dock` 提供 `pose,survey`，可选 `samples,door`，可独立登记门测、接靠和办理客流。所有 `samples` 都是不同轮位的地面数组。`fixtures/` 提供正常、边界及失败输入，可用同表命令执行。

## 具名站位放行（按旅客与 + / - 站位）

只处理从候机楼上桥的旅客。空桥 `dock couple` 完成后，第一次 `dock lane-dispatch` 即为当前接靠启用具名台账（绑定该次接靠序号与代次）；同一次接靠内的入桥 `ENTER_TERMINAL`、换边 `SWITCH_SIDE`、返楼 `EXIT_TERMINAL` 都认人。启用后旧的人数批次入口 `dock flow` 对该接靠返回 `LANE_NAMED_ONLY`，不能再增减具名库存；从未启用的场景照旧。查询走 `dock show`（及顶层 `show`）的 `lane` 视图，分清三类：`positions` 为已确认站位（含已返楼标记）、`open_slips` 为已发未结单、`requests` 中 `PENDING/REJECTED` 为还没获准的请求；`history` 另含 `lane_requests/lane_slips/lane_reports` 三张表。

报送载荷：

```json
{"scene_id":"lane","request_id":"batch-1","expected_version":7,"payload":{"policy":"PREFER","items":[
  {"ref":"jia-switch","passenger":"甲","action":"SWITCH_SIDE","sides":["-"]},
  {"ref":"bing-enter","passenger":"丙","action":"ENTER_TERMINAL","sides":["+","-"]}
]}}
```

- `passenger` 为 1–128 字的非空标签；`action` 取 `ENTER_TERMINAL/SWITCH_SIDE/EXIT_TERMINAL`。`sides` 用 `+`、`-` 表示两侧，按优先顺序排列：入桥给 1–2 个允许站位（首选在前，次选表示也接受），换边恰好一个目标侧，返楼不需要（以确认站位为准）。
- 签单是两阶段记账：`lane-dispatch` 只签发放行单（每张单只准一个人做一个明确动作，同一旅客不能同时持两张未结单），`lane-report` 回报后才改站位与客流实绩。回报可用 `slip`（签单号，形如 `L<事件序号>-<签单序号>`）或 `request`（报送项的 `uid` 或客户端 `ref`）定位。
- 签单安全判据：把现有未结单与本次拟签单合在一起，枚举“任意一部分先完成”的全部子集（已发未报动作可能做了也可能没做、顺序任意），每个可达状态都必须满足桥上限 4 人与仓内轮载边界（两轮接触且 `R±∈(0,7]`、楼端 `R0∈[0,16]`）。只要有一项能在所有这些状态下单独放行，办理就至少签出一张，其余项以 `PENDING` 留下等回报；绝不靠一律拒发通过验收。响应 `issued` 为已签单（含每个可达状态的 `safety` 摘要），`requests` 逐项给出 `ISSUED/PENDING/REJECTED` 与阻塞理由（含违规状态的轮载分数）。
- 默认口径 `policy:"PREFER"`：每项只采用最优先的允许站位；该站位在任意子集下不合格时整项留待回报，不擅自降级。题面主例中同批甲换负侧、丙首选正侧（也接受负侧）时，默认只签甲的换边单——丙若在甲换边前先走正侧，正轮为 `153/20` 超限，而整批终态两正一负正轮仅 `133/20`，两张单不能这样一起签；甲换边实报后再签丙正侧。`policy:"FALLBACK"` 则按顺序尝试全部允许站位，首次可行即签，可在首次办理时把丙派到负侧并同时签甲的单，使甲迟报时丙仍能从负侧上桥。两种口径都不会因预计换边而提前改动甲的确认站位。
- 回报 `result:"EXECUTED"` 才入账（入桥增 `entered/people` 并登记站位，换边改侧，返楼增 `returned` 并减 `people`）；`"NOT_EXECUTED"` 只把单结为 `CLOSED`。同一单换请求号重复确认同一结论只入账一次（响应 `duplicate:true,booked:false`）；结论相互矛盾返回 `CONFLICTING_REPORT` 拒收。
- `dock fault` 冻结后状态为 `HOLD`：新 `lane-dispatch` 停办（`HOLD`），未结旧单不能再授权新动作但也不视为肯定没执行。冻结中结算未结单必须带 `"witness":true` 补交现场见证（否则 `LANE_WITNESS_REQUIRED`）；已结单的重复/矛盾确认仍按幂等规则处理。存在未结单时 `dock evacuate`（空载荷）返回 `LANE_OPEN_ACTIONS` 并列出未确认动作，人数站位不变；清账后可用 `{"passenger":"丙"}` 按具名办理应急返楼，仍走原有应急坡度工况（1/4），轮载前后核验使用该旅客真正占用的一侧与当前地面样本。

`dock lane-dispatch` 另有等价命令别名 `dock lane-submit`、`dock lane-issue`、`dock lane`；回报别名 `dock lane-confirm`、`dock lane-reply`、`dock report`、`dock confirm`。验收见 `tests/test_lane_clearance.py`（`python3 -m unittest discover -s tests` 连同原有 11 个用例一起在本地 SQLite 上验证）。

## 公式和业务状态

- 原点为 O，单位方向为 `u`，`v=(-u_y,u_x)`。`L=a+b`，接缝 `J=a·u`，桥头 `E=L·u`。每步同方向长度改变量各至多 1 m、标高各至多 3/10 m。回转保持长度和标高，每步只转一格。两节坡度为 `z1/a`、`(z2−z1)/b`。普通最大绝对坡度为 1/5，应急为 1/4，均含等值。
- 刚性占位由 O 和 E 各沿横向扩展 1/4 m；同向扫掠取起终最小外接矩形，回转取原点中心、半边长 `L+1/4` 的正方形。闭区间相切算碰撞。
- `A=L−1`，`W=12+N`，`Mx=6(a/2)+6(a+b/2)+N·L`，`My=W·t+B`；具名站位启用时横向旅客项 `B=n₊−n₋`（正侧人数减负侧人数，`+`/`-` 只改变该横向力矩），未启用的旧入口沿用 `B=N`。`R0=W−Mx/A`，`R±=Mx/(2A)±My/2`。两轮均接触且反力处于 `(0,7]`，楼端为 `[0,16]`。移动检查空载起终反力，客流检查当前及候选人数反力；具名签单对“现有未结单与新单任意子集完成”的全部可达状态逐一核验。
- `D=P+q`，`g=(D−E)·u`，`d=(D−E)·v`，`h=H−z2`，`c=1−g`。接靠要求门开、方向相同、`|d|≤1/4`、`|h|≤1/10`、`1/4≤c≤3/4`，并检查普通坡度、静态净空和空载支承。
- `FREE → COUPLED` 由空桥接靠产生。正常流量仅在证据仍当前的 `COUPLED` 状态办理，容量 4，累计入桥等于当前人数加累计入机、累计返楼。空桥解接后回到 `FREE`。在桥有人时所有姿态动作拒绝。
- 驱动故障、接靠期间换用相关证据，或自由态当前地图或地面更新后失效，可使状态进入 `HOLD`。换用相关证据或追加故障会推进代次。应急使用当前净空、应急坡度和撤离前后反力。空桥以当代同证据复核并实时通过静态普通校验后回到 `FREE`，可再办理调平和接靠。

## 理由码与退出码

| 理由码 | 含义 |
| --- | --- |
| `NO_MOTION`、`TRAVEL`、`TURN_STEP`、`SLOPE` | 无动作、超步幅、非法回转、指定段超坡 |
| `MAP_MISSING`、`OBSTACLE` | 缺地图、静态占位或扫掠撞禁区 |
| `SUPPORT_MISSING`、`CONTACT`、`INSTABILITY`、`OVERLOAD` | 缺轮位证据、轮未接触、非正轮载或楼端负反力、额定载荷超限 |
| `DOOR_MISSING`、`DOOR_CLOSED`、`DIRECTION`、`LATERAL`、`HEIGHT`、`GAP`、`COMPRESSION` | 缺门测、门关闭、朝向错误、横偏大、高差大、间隙大、压缩大 |
| `OCCUPIED`、`HOLD`、`RELEASE_REQUIRED`、`NOT_FREE`、`NOT_COUPLED`、`NOT_HOLD` | 人数或状态阻断 |
| `LANE_NAMED_ONLY`、`LANE_NOT_ENABLED`、`LANE_NO_SLIP`、`LANE_SLIP_NOT_FOUND`、`LANE_REQUEST_NOT_FOUND`、`LANE_NO_IDENTIFIER`、`LANE_NO_SLIP_ISSUED` | 具名台账未启用、人数入口越权、单/请求不存在或尚未领单、本批无单可签 |
| `PASSENGER_OPEN_SLIP`、`PASSENGER_ON_BRIDGE`、`PASSENGER_NOT_ON_BRIDGE`、`LANE_SAME_SIDE`、`CONFLICTING_REPORT`、`LANE_WITNESS_REQUIRED`、`LANE_OPEN_ACTIONS`、`LANE_PASSENGER_REQUIRED`、`LANE_PERSON_ABSENT` | 同一旅客重复持单、在册状态不符、换边到同侧、确认相互矛盾、冻结补证缺见证、撤离时有未确认动作、具名撤离缺旅客或人不在桥 |
| `STALE_COUPLING`、`INVENTORY`、`CAPACITY` | 接靠证据过期、人数不足、容量超限 |
| `STALE_GENERATION`、`STALE_EVIDENCE`、`NEGATIVE_WITNESS`、`REPAIR_REQUIRED` | 旧代次、旧引用、维修见证不肯定、缺当前复核 |
| `LATE_OBSERVATION`、`AIRCRAFT_CONFIG`、`SAMPLE_POSITION` | 迟到或同序、机型参数不符、测算轮位与样本不符 |
| `VERSION_CONFLICT`、`REQUEST_ID_CONFLICT`、`SCENE_EXISTS`、`SCENE_MISSING`、`MODE`、`BENCH_ONLY` | 版本、回执、场景或台架约束 |
| `POSE_MISSING`、`SUPPORT_NOT_APPLICABLE`、`SUPPORT_NOT_MEASURED`、`ALIGNMENT_NOT_APPLICABLE`、`NO_ACTIVE_COUPLING`、`NO_ACTIVE_FAULT`、`NO_ACTIVE_REPAIR` | 当前视图的空值原因 |
| `INVALID_INPUT`、`ARGUMENT`、`UNINITIALIZED`、`UNKNOWN_SCHEMA`、`EXECUTION_ERROR` | 输入、命令行、初始化、版本或执行错误 |

退出码 `0` 表示成功，`1` 表示业务拒绝、试算未通过或审计不一致，`2` 表示结构或命令输入错误，`3` 表示执行错误。业务写在 `BEGIN IMMEDIATE` 中优先查幂等回执，再检查版本。成功提交同一序号的事件、业务行、投影与回执，异常回滚全事务，拒绝保留回执但不推进版本。历史查询使用当时证据。审计通过公开写入口在临时库重建已接受事件。

## 首版范围

可扩展方向包括非正交连续回转与曲线包络、三节非共线桥体、轮胎与悬架动态分载、柔性接口材料疲劳、摆动机身动态跟随及失联切离、一机多桥、双向客流与无障碍分流、独立地面应急出口与接收交班。
