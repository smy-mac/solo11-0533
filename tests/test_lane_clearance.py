"""具名站位放行（按旅客与 + / - 站位办理）的离线联合演练验收。

全部用例只走正常入口：Ledger.write（与 `python -m boarding_bridge` 相同的
请求信封）与 Ledger.show 查询，外加一次 CLI 端到端接线检查。

覆盖题面三段验收：
1. 默认 PREFER 口径：同批报送里只签甲的换边单，丙的正侧意愿保留到换边实报后；
   先递丙的回报因未领单被拒收；轮载数字 13/2、153/20、133/20 逐一核对。
2. FALLBACK 口径：首次办理即把丙派到接受的负侧并同时签甲的单，丙的回报
   凭已领负侧单入账；两种口径都不提前改甲的站位。
3. 中断：冻结后旧单不再授权新动作、新放行停办、普通撤离提示未确认动作；
   关库重开后补交现场见证补记丙；随后具名应急返楼并核验轮载；重送入桥
   确认不得把已返楼的丙放回桥上；冻结与撤离实绩保留，审计通过。
"""

import json
import sys
import tempfile
import unittest
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from boarding_bridge.audit import audit
from boarding_bridge.demo import POSE, ground, joint
from boarding_bridge.ledger import Ledger, encode

ROOT = Path(__file__).resolve().parents[1]
TARGET = dict(POSE, b='3')  # 把桥伸到 a=b=3（A=5）
SCENE = 'lane-clearance'


def envelope(scene, rid, version, payload):
    return dict(scene_id=scene, request_id=rid, expected_version=version, payload=payload)


def positions(view):
    return {p['passenger']: p for p in view['lane']['positions']}


class LaneClearanceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'lane.sqlite'
        self.ledger = Ledger(self.path)
        self.addCleanup(lambda: self.ledger.close())
        self.ledger.initialize()
        self.versions = {}
        self.counter = 0

    # ---- 正常入口辅助 -------------------------------------------------

    def write(self, command, payload=None, rid=None, scene=SCENE, expect_ok=True):
        self.counter += 1
        rid = rid or f'auto-{self.counter}'
        version = self.versions.get(scene, 0)
        req = envelope(scene, rid, version, payload or {})
        result = self.ledger.write(command, req)
        if result.get('ok'):
            self.versions[scene] = result['version']
        if expect_ok:
            self.assertTrue(result.get('ok'), result)
        return result

    def view(self, scene=SCENE):
        return self.ledger.show(scene)

    def setup_coupled(self, sample_t='1/10'):
        """仓内联合演练：伸到 a=b=3，轴位 5 登记 t=1/10 的合格样本，再接靠。"""
        self.write('load-seed', joint(), 'seed-joint')
        self.write('geometry move', TARGET, 'extend-a-b-3')
        self.write('support sample', ground('5', sample_t, 2), 'sample-axle5-tilt')
        self.write('dock couple', {}, 'couple-empty-bridge')
        view = self.view()
        self.assertEqual((view['pose']['a'], view['pose']['b'], view['pose']['A']), ('3', '3', '5'))
        self.assertEqual(view['support']['reasons'], [])
        self.assertEqual((view['support']['R_plus'], view['support']['R_minus']), ('21/5', '3'))
        return view

    def enter_jia_yi_on_plus(self):
        """甲、乙都在正侧实报入桥；此时正轮反力 13/2。"""
        result = self.write('dock lane-dispatch', dict(policy='PREFER', items=[
            dict(ref='jia-enter', passenger='甲', action='ENTER_TERMINAL', sides=['+']),
            dict(ref='yi-enter', passenger='乙', action='ENTER_TERMINAL', sides=['+'])]),
            'dispatch-enter-jia-yi')
        ids = {o['ref']: o['id'] for o in result['detail']['issued']}
        self.assertEqual(set(ids), {'jia-enter', 'yi-enter'})
        self.write('dock lane-report', dict(slip=ids['jia-enter'], result='EXECUTED'),
                   'report-jia-enter')
        self.write('dock lane-report', dict(slip=ids['yi-enter'], result='EXECUTED'),
                   'report-yi-enter')
        view = self.view()
        self.assertEqual((view['state']['people'], view['state']['entered']), (2, 2))
        pos = positions(view)
        self.assertEqual(pos['甲']['side'], '+')
        self.assertEqual(pos['乙']['side'], '+')
        self.assertEqual((view['support']['R_plus'], view['support']['R_minus']), ('13/2', '31/10'))
        return ids

    # ---- 1. 默认 PREFER 口径：只发甲的换边单，丙等回报后走正侧 --------

    def test_default_prefer_signs_jia_switch_only_then_bing_plus(self):
        self.setup_coupled()
        self.enter_jia_yi_on_plus()

        # 同一份报送：甲换负侧；丙入桥，优先正侧、接受负侧。
        batch = self.write('dock lane-dispatch', dict(items=[
            dict(ref='jia-switch', passenger='甲', action='SWITCH_SIDE', sides=['-']),
            dict(ref='bing-enter', passenger='丙', action='ENTER_TERMINAL', sides=['+', '-'])]),
            'dispatch-key-batch')
        issued = batch['detail']['issued']
        # 只要有一项可单独放行就至少签一张，而不是一律拒发。
        self.assertEqual(len(issued), 1)
        jia_slip = issued[0]
        self.assertEqual((jia_slip['passenger'], jia_slip['action'], jia_slip['side']),
                         ('甲', 'SWITCH_SIDE', '-'))
        # 每张单只准一个人做一个明确动作。
        self.assertEqual(jia_slip['allowed_sides'], ['-'])
        outcomes = {o['ref']: o for o in batch['detail']['requests']}
        bing = outcomes['bing-enter']
        self.assertEqual(bing['status'], 'PENDING')
        self.assertIn('OVERLOAD', bing['reasons'])
        # 直接签丙站正侧时，丙先走（甲尚未换边）正轮到 153/20。
        blocking = bing['blocking']
        self.assertEqual([b['R_plus'] for b in blocking], ['153/20'])
        self.assertEqual((blocking[0]['plus'], blocking[0]['minus'], blocking[0]['people']), (3, 0, 3))

        # 查询分得清已确认站位、已发未结单、未获准请求；甲的站位不被预计动作提前改动。
        view = self.view()
        pos = positions(view)
        self.assertEqual(pos['甲']['side'], '+')
        self.assertEqual(pos['乙']['side'], '+')
        self.assertNotIn('丙', pos)
        self.assertEqual([s['id'] for s in view['lane']['open_slips']], [jia_slip['id']])
        pending = [q for q in view['lane']['requests'] if q['ref'] == 'bing-enter']
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]['status'], 'PENDING')
        self.assertEqual(view['state']['people'], 2)

        # 先递交丙的执行回报：丙尚未领单，必须拒收，且不改变库存。
        early = self.write('dock lane-report',
                           dict(request='bing-enter', result='EXECUTED'),
                           'report-bing-before-slip', expect_ok=False)
        self.assertEqual(early['reasons'], ['LANE_NO_SLIP'])
        view = self.view()
        self.assertEqual(view['state']['people'], 2)
        self.assertEqual([s['id'] for s in view['lane']['open_slips']], [jia_slip['id']])

        # 甲的换边实报入账后，甲才真正站到负侧。
        self.write('dock lane-report', dict(slip=jia_slip['id'], result='EXECUTED'),
                   'report-jia-switch')
        view = self.view()
        pos = positions(view)
        self.assertEqual(pos['甲']['side'], '-')
        self.assertEqual((view['support']['R_plus'], view['support']['R_minus']), ('11/2', '41/10'))

        # 换边已确认，再准丙走他优先的正侧。
        approve = self.write('dock lane-dispatch', dict(items=[
            dict(ref='bing-enter-plus', passenger='丙', action='ENTER_TERMINAL', sides=['+'])]),
            'dispatch-bing-plus-after-switch')
        bing_slip = approve['detail']['issued'][0]['id']
        self.write('dock lane-report', dict(slip=bing_slip, result='EXECUTED'),
                   'report-bing-enter-plus')

        # 整批实际结束：两正一负，正轮只有 133/20。
        view = self.view()
        pos = positions(view)
        self.assertEqual({k: pos[k]['side'] for k in ('甲', '乙', '丙')},
                         {'甲': '-', '乙': '+', '丙': '+'})
        self.assertEqual((view['state']['people'], view['state']['entered']), (3, 3))
        self.assertEqual((view['support']['R_plus'], view['support']['R_minus']),
                         ('133/20', '83/20'))
        self.assertEqual(view['lane']['open_slips'], [])

        # 同一张单换请求号重复确认只入账一次。
        dup = self.write('dock lane-report',
                         dict(slip=jia_slip['id'], result='EXECUTED'),
                         'report-jia-switch-duplicate-rid')
        self.assertTrue(dup['detail']['duplicate'])
        self.assertFalse(dup['detail']['booked'])
        self.assertEqual(self.view()['state']['entered'], 3)
        # 相互矛盾的确认必须拒收，且不得回滚已确认站位。
        conflict = self.write('dock lane-report',
                              dict(slip=jia_slip['id'], result='NOT_EXECUTED'),
                              'report-jia-switch-contradiction', expect_ok=False)
        self.assertEqual(conflict['reasons'], ['CONFLICTING_REPORT'])
        view = self.view()
        self.assertEqual({p['passenger']: p['side']
                          for p in view['lane']['positions'] if p['on_bridge']},
                         {'甲': '-', '乙': '+', '丙': '+'})
        self.assertTrue(audit(self.ledger, SCENE)['ok'])

    # ---- 2. FALLBACK 口径：首次即派丙负侧，丙先回报也能入账 -------------

    def test_fallback_policy_assigns_bing_minus_and_early_report_books(self):
        self.setup_coupled()
        self.enter_jia_yi_on_plus()
        batch = self.write('dock lane-dispatch', dict(policy='FALLBACK', items=[
            dict(ref='jia-switch', passenger='甲', action='SWITCH_SIDE', sides=['-']),
            dict(ref='bing-enter', passenger='丙', action='ENTER_TERMINAL', sides=['+', '-'])]),
            'dispatch-key-fallback')
        issued = {o['ref']: o for o in batch['detail']['issued']}
        self.assertEqual(set(issued), {'jia-switch', 'bing-enter'})
        self.assertEqual(issued['jia-switch']['side'], '-')
        bing_slip = issued['bing-enter']
        self.assertEqual(bing_slip['side'], '-')  # 丙接受负侧，首次办理即派负侧
        # 两张单任意子集先完成都合格；丙单独从负侧上桥时就是两正一负 133/20。
        states = {(s['plus'], s['minus']): s for s in bing_slip['safety']}
        self.assertTrue(all(s['reasons'] == [] for s in bing_slip['safety']))
        self.assertEqual(states[(2, 1)]['R_plus'], '133/20')

        # 同一份报送后先递丙的执行回报：凭已领的负侧单（用请求引用解析）入账。
        report = self.write('dock lane-report',
                            dict(request='bing-enter', result='EXECUTED'),
                            'report-bing-minus-before-jia')
        self.assertTrue(report['detail']['booked'])
        view = self.view()
        pos = positions(view)
        self.assertEqual(pos['丙']['side'], '-')
        self.assertTrue(pos['丙']['on_bridge'])
        # 甲迟迟未回报，站位仍是正侧，绝不因预计换边提前改动。
        self.assertEqual(pos['甲']['side'], '+')
        self.assertEqual((view['state']['people'], view['state']['entered']), (3, 3))
        self.assertEqual(view['support']['R_plus'], '133/20')
        # 甲的换边单仍在未结列表中。
        self.assertEqual([s['id'] for s in view['lane']['open_slips']],
                         [issued['jia-switch']['id']])

        self.write('dock lane-report',
                   dict(slip=issued['jia-switch']['id'], result='EXECUTED'),
                   'report-jia-switch-fallback')
        view = self.view()
        pos = positions(view)
        self.assertEqual({k: pos[k]['side'] for k in ('甲', '乙', '丙')},
                         {'甲': '-', '乙': '+', '丙': '-'})
        # 最终甲负、乙正、丙负：正轮 113/20。
        self.assertEqual(view['support']['R_plus'], '113/20')
        self.assertTrue(audit(self.ledger, SCENE)['ok'])

    # ---- 3. 中断：冻结、关库重开、补证、具名返楼、防重复入账 -------------

    def test_report_not_executed_only_closes_slip(self):
        self.setup_coupled()
        self.enter_jia_yi_on_plus()
        batch = self.write('dock lane-dispatch', dict(items=[
            dict(ref='jia-switch', passenger='甲', action='SWITCH_SIDE', sides=['-'])]),
            'dispatch-jia-switch-cancelled')
        slip_id = batch['detail']['issued'][0]['id']
        # 确认未执行：只结单，不改站位与客流实绩。
        closed = self.write('dock lane-report',
                            dict(slip=slip_id, result='NOT_EXECUTED'),
                            'report-jia-switch-not-executed')
        self.assertFalse(closed['detail']['booked'])
        view = self.view()
        slip_view = next(s for s in view['lane']['slips'] if s['id'] == slip_id)
        self.assertEqual(slip_view['status'], 'CLOSED')
        self.assertEqual(slip_view['outcome'], 'NOT_EXECUTED')
        pos = positions(view)
        self.assertEqual(pos['甲']['side'], '+')
        self.assertEqual((view['state']['people'], view['state']['entered'],
                          view['state']['returned']), (2, 2, 0))
        self.assertEqual(view['lane']['open_slips'], [])
        # 换请求号重复同一未执行确认：只入账一次（幂等重复）。
        dup = self.write('dock lane-report',
                         dict(slip=slip_id, result='NOT_EXECUTED'),
                         'report-jia-switch-not-executed-dup')
        self.assertTrue(dup['detail']['duplicate'])
        # 与已结结论矛盾的执行确认拒收。
        conflict = self.write('dock lane-report',
                              dict(slip=slip_id, result='EXECUTED'),
                              'report-jia-switch-executed-conflict', expect_ok=False)
        self.assertEqual(conflict['reasons'], ['CONFLICTING_REPORT'])
        self.assertEqual(self.view()['state']['people'], 2)
        self.assertTrue(audit(self.ledger, SCENE)['ok'])

    def test_freeze_reopen_witness_supplement_and_named_evacuation(self):
        self.setup_coupled()
        self.enter_jia_yi_on_plus()
        batch = self.write('dock lane-dispatch', dict(items=[
            dict(ref='jia-switch', passenger='甲', action='SWITCH_SIDE', sides=['-']),
            dict(ref='bing-enter', passenger='丙', action='ENTER_TERMINAL', sides=['+', '-'])]),
            'dispatch-key-interrupt')
        jia_slip = next(o['id'] for o in batch['detail']['issued'] if o['passenger'] == '甲')
        self.write('dock lane-report', dict(slip=jia_slip, result='EXECUTED'),
                   'report-jia-switch-interrupt')
        approve = self.write('dock lane-dispatch', dict(items=[
            dict(ref='bing-enter-plus', passenger='丙', action='ENTER_TERMINAL', sides=['+'])]),
            'dispatch-bing-open-before-fault')
        bing_slip = approve['detail']['issued'][0]['id']

        # 丙已领入桥单但未回报，此时冻结场景。
        fault = self.write('dock fault', dict(reason='DRIVE-LANE'), 'fault-drive-lane')
        self.assertEqual(fault['status'], 'HOLD')

        # 关库重开（同一 SQLite 文件的新连接）。
        self.ledger.close()
        self.ledger = Ledger(self.path)

        view = self.view()
        self.assertEqual(view['state']['status'], 'HOLD')
        self.assertEqual([s['id'] for s in view['lane']['open_slips']], [bing_slip])

        # 先尝试普通撤离：提示有未确认的动作；人数和站位不变。
        blocked = self.write('dock evacuate', {}, 'evac-blocked-by-open-slip', expect_ok=False)
        self.assertEqual(blocked['reasons'], ['LANE_OPEN_ACTIONS'])
        self.assertTrue(any(a['id'] == bing_slip for a in blocked['open_actions']))
        view = self.view()
        self.assertEqual((view['state']['people'], view['state']['returned'],
                          view['state']['entered']), (2, 0, 2))
        pos = positions(view)
        self.assertEqual(pos['甲']['side'], '-')
        self.assertEqual(pos['乙']['side'], '+')
        self.assertNotIn('丙', pos)

        # 冻结期间新放行停办。
        held = self.write('dock lane-dispatch', dict(items=[
            dict(ref='yi-switch', passenger='乙', action='SWITCH_SIDE', sides=['-'])]),
            'dispatch-during-freeze', expect_ok=False)
        self.assertEqual(held['reasons'], ['HOLD'])

        # 冻结中结算未结旧单必须补交现场见证；无见证的回报拒收且不动账。
        no_witness = self.write('dock lane-report',
                                dict(slip=bing_slip, result='EXECUTED'),
                                'report-bing-without-witness', expect_ok=False)
        self.assertEqual(no_witness['reasons'], ['LANE_WITNESS_REQUIRED'])
        self.assertEqual(self.view()['state']['people'], 2)

        # 补交现场见证，确认丙在冻结前已按单上桥：补记丙一次，甲乙实绩保留。
        witness = self.write('dock lane-report',
                             dict(slip=bing_slip, result='EXECUTED', witness=True,
                                  note='现场见证：冻结前已按单从正侧上桥'),
                             'witness-bing-boarded-before-freeze')
        self.assertTrue(witness['detail']['booked'])
        view = self.view()
        self.assertEqual(view['state']['status'], 'HOLD')  # 场景仍在冻结中
        self.assertIsNotNone(view['fault'])
        self.assertEqual((view['state']['people'], view['state']['entered']), (3, 3))
        pos = positions(view)
        self.assertEqual((pos['丙']['side'], pos['丙']['on_bridge']), ('+', True))
        self.assertEqual({k: pos[k]['side'] for k in ('甲', '乙')}, {'甲': '-', '乙': '+'})

        # 按具名办理丙返楼：用当前地面样本与丙真正占用的正侧核验撤离前后轮载。
        evac = self.write('dock evacuate', dict(passenger='丙'), 'evacuate-bing-named')
        self.assertTrue(evac['detail']['named'])
        self.assertEqual((evac['detail']['passenger'], evac['detail']['side']), ('丙', '+'))
        evidence = evac['detail']['evidence']
        self.assertEqual(evidence['grade']['reasons'], [])  # 应急工况坡度 1/4
        self.assertEqual(evidence['support']['R_plus'], '133/20')
        self.assertEqual(evidence['candidate_support']['R_plus'], '11/2')

        view = self.view()
        self.assertEqual(view['state']['status'], 'HOLD')
        # 剩甲负、乙正；返楼累计只增加一人。
        self.assertEqual((view['state']['people'], view['state']['returned'],
                          view['state']['entered']), (2, 1, 3))
        pos = positions(view)
        self.assertEqual({k: (pos[k]['side'], pos[k]['on_bridge']) for k in ('甲', '乙', '丙')},
                         {'甲': ('-', True), '乙': ('+', True), '丙': ('+', False)})

        # 重送丙的入桥确认：同单重复只能入账一次，不能把已返楼的丙放回桥上。
        resend = self.write('dock lane-report',
                             dict(slip=bing_slip, result='EXECUTED'),
                             'resend-bing-entry-after-exit')
        self.assertTrue(resend['detail']['duplicate'])
        view = self.view()
        self.assertEqual((view['state']['people'], view['state']['returned'],
                          view['state']['entered']), (2, 1, 3))
        self.assertFalse(positions(view)['丙']['on_bridge'])

        # 矛盾确认仍拒收。
        contradiction = self.write('dock lane-report',
                                    dict(slip=bing_slip, result='NOT_EXECUTED'),
                                    'contradict-bing-after-exit', expect_ok=False)
        self.assertEqual(contradiction['reasons'], ['CONFLICTING_REPORT'])
        view = self.view()
        self.assertEqual((view['state']['people'], view['state']['returned']), (2, 1))

        # 查账：审计重放一致，先前冻结与具名撤离实绩都还在。
        self.assertTrue(audit(self.ledger, SCENE)['ok'])
        history = view['history']
        faults = [f for f in history['fault_cases'] if f.get('reason')]
        self.assertEqual([f['reason'] for f in faults], ['DRIVE-LANE'])
        evacuations = history['evacuation_batches']
        self.assertEqual(len(evacuations), 1)
        self.assertEqual((evacuations[0]['named'], evacuations[0]['passenger'],
                          evacuations[0]['side'], evacuations[0]['before'],
                          evacuations[0]['after']),
                         (True, '丙', '+', 3, 2))
        self.assertIn('lane_slips', history)
        self.assertTrue(any(s['id'] == bing_slip and s['status'] == 'DONE'
                            for s in view['lane']['slips']))

    # ---- 4. 未启用场景照旧；启用后人数入口不再增减具名库存 -------------

    def test_count_flow_unchanged_without_lane_and_blocked_after_enable(self):
        plain = 'plain-scene'
        self.write('load-seed', joint(), 'seed-plain', scene=plain)
        self.write('geometry move', TARGET, 'move-plain', scene=plain)
        self.write('dock couple', {}, 'couple-plain', scene=plain)
        flow = self.write('dock flow', dict(kind='ENTER_TERMINAL', count=2),
                          'flow-count-two', scene=plain)
        self.assertTrue(flow['ok'])
        self.assertEqual(self.view(plain)['state']['people'], 2)

        self.setup_coupled()
        self.enter_jia_yi_on_plus()
        blocked = self.write('dock flow', dict(kind='ENTER_TERMINAL', count=1),
                             'count-flow-after-lane-enabled', expect_ok=False)
        self.assertEqual(blocked['reasons'], ['LANE_NAMED_ONLY'])
        self.assertEqual(self.view()['state']['people'], 2)

    # ---- 5. CLI 正常入口接线（请求文件 + show 查询） --------------------

    def cli(self, *args, status=0):
        output = StringIO()
        with patch.object(sys, 'argv', ['bridge', '--db', str(self.path), *args]), \
                patch('sys.stdout', output):
            from boarding_bridge.__main__ import main
            actual = main()
        self.assertEqual(actual, status, output.getvalue())
        return json.loads(output.getvalue())

    def test_cli_lane_dispatch_and_report_wired(self):
        self.setup_coupled()
        req = envelope(SCENE, 'cli-dispatch', self.versions[SCENE], dict(items=[
            dict(ref='cli-jia', passenger='甲', action='ENTER_TERMINAL', sides=['+'])]))
        dispatch_file = self.tmp.name + '/cli-dispatch.json'
        Path(dispatch_file).write_text(encode(req), encoding='utf-8')
        out = self.cli('dock', 'lane-dispatch', '--input', dispatch_file)
        self.assertTrue(out['ok'], out)
        slip_id = out['detail']['issued'][0]['id']

        report_req = envelope(SCENE, 'cli-report', out['version'],
                              dict(slip=slip_id, result='EXECUTED'))
        report_file = self.tmp.name + '/cli-report.json'
        Path(report_file).write_text(encode(report_req), encoding='utf-8')
        reported = self.cli('dock', 'lane-report', '--input', report_file)
        self.assertTrue(reported['ok'], reported)
        self.assertTrue(reported['detail']['booked'])

        shown = self.cli('dock', 'show', '--scene', SCENE)
        self.assertEqual(shown['lane']['people'], 1)
        self.assertEqual(shown['lane']['positions'][0]['passenger'], '甲')
        self.assertEqual(shown['support']['R_plus'], '107/20')  # 甲单人正侧 N=1


if __name__ == '__main__':
    unittest.main()
