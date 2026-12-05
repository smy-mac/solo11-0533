import json
import tempfile
import unittest
from pathlib import Path

from boarding_bridge.audit import audit
from boarding_bridge.demo import joint
from boarding_bridge.input import Invalid
from boarding_bridge.ledger import Ledger, encode
from boarding_bridge.reconciliation import BOARDING, RETURN

TARGET = dict(a='3', b='3', z1='3/10', z2='3/5', direction=0)


def request(scene, rid, version, payload):
    return dict(scene_id=scene, request_id=rid, expected_version=version, payload=payload)


class ReconciliationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'bridge.sqlite'
        self.ledger = Ledger(self.path)
        self.addCleanup(lambda: self.ledger.close())
        self.ledger.initialize()
        self.version = 0
        self.scene = 'drill'

    def write(self, rid, command, payload=None, expect_ok=True):
        result = self.ledger.write(command, request(self.scene, rid, self.version, payload or {}))
        self.assertEqual(result['ok'], expect_ok, result)
        if result['ok']:
            self.version = result['version']
        return result

    def account(self, coupling_seq):
        return self.ledger.reconcile_account(self.scene, coupling_seq)

    def build_drill(self):
        """题目规定的离线联合演练：b=3 接靠后的入桥、登机、冻结与撤离。"""
        self.write('seed', 'load-seed', joint())
        self.write('approach', 'geometry move', TARGET)
        couple = self.write('couple', 'dock couple')
        coupling_seq = couple['seq']
        enter1 = self.write('enter-jia', 'dock flow',
                            dict(kind='ENTER_TERMINAL', count=1))
        board1 = self.write('board-jia', 'dock flow',
                            dict(kind='EXIT_AIRCRAFT', count=1))
        enter2 = self.write('enter-yi-bing', 'dock flow',
                            dict(kind='ENTER_TERMINAL', count=2))
        board2 = self.write('board-second', 'dock flow',
                            dict(kind='EXIT_AIRCRAFT', count=1))
        self.write('drive-fault', 'dock fault', dict(reason='DRIVE'))
        refused = self.write('board-frozen', 'dock flow',
                             dict(kind='EXIT_AIRCRAFT', count=1), expect_ok=False)
        self.assertEqual(refused['reasons'], ['NOT_COUPLED'])
        evac = self.write('evacuate', 'dock evacuate')
        state = self.ledger.show(self.scene)['state']
        self.assertEqual([state[k] for k in ('entered', 'aircraft', 'returned', 'people')],
                         [3, 2, 1, 0])
        return dict(coupling_seq=coupling_seq, enter1=enter1['seq'], enter2=enter2['seq'],
                    board1=board1['seq'], board2=board2['seq'], evac=evac['seq'],
                    refused_id='board-frozen')

    def roster_payload(self, drill):
        return dict(coupling_seq=drill['coupling_seq'], entries=[
            dict(batch_seq=drill['enter1'], teams=[dict(team='甲', count=1)]),
            dict(batch_seq=drill['enter2'],
                 teams=[dict(team='乙', count=1), dict(team='丙', count=1)])])

    def test_full_drill_settlement_supplements_and_reopen(self):
        drill = self.build_drill()
        roster = self.roster_payload(drill)

        # 空桥时提交清册与结算
        self.write('roster', 'reconcile roster', roster)
        voucher_reply = self.write('settle', 'reconcile settle',
                                   dict(coupling_seq=drill['coupling_seq']))
        voucher = voucher_reply['detail']

        # 整场两登机、一回楼当即生效
        self.assertEqual(voucher['scene_seats'], {BOARDING: 2, RETURN: 1})
        self.assertEqual(voucher['style'], 'team_first')
        # 已证实的甲组一席直接落班组账；乙丙共用席位仍待落户
        self.assertEqual(voucher['settled'],
                         [dict(exit_seq=drill['board1'], team='甲', count=1, kind=BOARDING)])
        pending_exits = {(p['exit_seq'], p['kind'], p['count']) for p in voucher['pending']}
        self.assertEqual(pending_exits,
                         {(drill['board2'], BOARDING, 1), (drill['evac'], RETURN, 1)})
        for pending in voucher['pending']:
            self.assertEqual(pending['candidate_teams'], ['丙', '乙'])

        account = self.account(drill['coupling_seq'])
        # 用同一份清册验证：甲组此时可独立销账，乙丙尚不能
        self.assertTrue(account['team_accounts']['甲']['can_write_off_independently'])
        self.assertFalse(account['team_accounts']['乙']['can_write_off_independently'])
        self.assertFalse(account['team_accounts']['丙']['can_write_off_independently'])
        self.assertEqual(account['team_accounts']['甲']['settled'], {BOARDING: 1, RETURN: 0})
        self.assertEqual(account['pending_seat_total'], {BOARDING: 1, RETURN: 1})
        self.assertEqual(len(account['settled_shares']), 1)
        self.assertEqual(len(account['pending_shares']), 2)

        # 遭拒登机请求当作出口补单：退件，查账不变
        rejected = self.write(
            'supplement-refused', 'reconcile supplement',
            dict(coupling_seq=drill['coupling_seq'], team='丙', count=1,
                 request_id=drill['refused_id']), expect_ok=False)
        self.assertEqual(rejected['reasons'], ['EXIT_NOT_BOOKED'])
        account_after_reject = self.account(drill['coupling_seq'])
        self.assertEqual(account_after_reject['scene_seats'], account['scene_seats'])
        self.assertEqual(account_after_reject['pending_seat_total'], account['pending_seat_total'])

        # 补第二笔登机的人属于丙组：丙落户，回楼一席只能归乙组，一并落定
        supplement = self.write(
            'supplement-bing', 'reconcile supplement',
            dict(coupling_seq=drill['coupling_seq'], team='丙', count=1,
                 batch_seq=drill['board2']))
        carved = {(c['exit_seq'], c['team'], c['kind'], c['origin'])
                  for c in supplement['detail']['carved']}
        self.assertIn((drill['board2'], '丙', BOARDING, 'pending'), carved)
        self.assertIn((drill['evac'], '乙', RETURN, 'pending'), carved)

        settled_account = self.account(drill['coupling_seq'])
        self.assertEqual(settled_account['pending_seat_total'], {BOARDING: 0, RETURN: 0})
        self.assertEqual(settled_account['team_accounts']['丙']['settled'],
                         {BOARDING: 1, RETURN: 0})
        self.assertEqual(settled_account['team_accounts']['乙']['settled'],
                         {BOARDING: 0, RETURN: 1})
        # 整场不会因补单变成三席
        self.assertEqual(settled_account['scene_seats'], {BOARDING: 2, RETURN: 1})
        self.assertEqual(settled_account['effective_scene_seats'], {BOARDING: 2, RETURN: 1})

        # 原签单按原样可查，划出的名额能追到原份额
        original = settled_account['voucher']
        self.assertEqual(original['seq'], voucher['seq'])
        self.assertEqual(original['settled'], voucher['settled'])
        supplement_rows = settled_account['supplements']
        self.assertEqual(supplement_rows[0]['carved'][0]['voucher_seq'], voucher['seq'])
        self.assertTrue(all(share['voucher_seq'] == voucher['seq']
                            for share in settled_account['settled_shares']))

        # 再报同次应急撤回也是丙组：单看说得通，联立无解，整单拒绝
        conflict = self.write(
            'supplement-evac-bing', 'reconcile supplement',
            dict(coupling_seq=drill['coupling_seq'], team='丙', count=1,
                 batch_seq=drill['evac']), expect_ok=False)
        self.assertEqual(conflict['reasons'], ['ATTRIBUTION_CONFLICT'])
        # 同号重送取回原回执
        resent = self.ledger.write('reconcile supplement', request(
            self.scene, 'supplement-evac-bing', self.version,
            dict(coupling_seq=drill['coupling_seq'], team='丙', count=1,
                 batch_seq=drill['evac'])))
        self.assertEqual(resent, conflict)

        final = self.account(drill['coupling_seq'])
        self.assertEqual(final['team_accounts']['丙']['settled'], {BOARDING: 1, RETURN: 0})
        self.assertEqual(final['team_accounts']['乙']['settled'], {BOARDING: 0, RETURN: 1})
        self.assertEqual(final['scene_seats'], {BOARDING: 2, RETURN: 1})
        # 已落户与待落户份额不重复：所有份额之和恰为整场席位数
        settled_seats = {BOARDING: 0, RETURN: 0}
        for share in final['settled_shares']:
            settled_seats[share['kind']] += share['count']
        for share in final['pending_shares']:
            settled_seats[share['kind']] += share['count']
        self.assertEqual(settled_seats, {BOARDING: 2, RETURN: 1})

        # 签单前实绩与签单后补录都能由审计入口重放
        self.assertTrue(audit(self.ledger, self.scene)['ok'])

        # 关库重开后仍能查到原签单和当前归属
        self.ledger.close()
        self.ledger = Ledger(self.path)
        reopened = self.ledger.reconcile_account(self.scene, drill['coupling_seq'])
        self.assertEqual(reopened['voucher']['seq'], voucher['seq'])
        self.assertEqual(reopened['voucher']['scene_seats'], {BOARDING: 2, RETURN: 1})
        self.assertEqual(reopened['team_accounts'], final['team_accounts'])
        self.assertTrue(audit(self.ledger, self.scene)['ok'])

    def test_settlement_requires_empty_bridge_roster_and_joint_mode(self):
        # 单独搭一个桥上有人的接靠（独立场景），结算必须等空桥
        occupied = 'occupied'
        seed_req = request(occupied, 'seed2', 0, joint())
        seed_reply = self.ledger.write('load-seed', seed_req)
        self.assertTrue(seed_reply['ok'])
        ver = seed_reply['version']
        for rid, command, payload in [
                ('approach2', 'geometry move', TARGET),
                ('couple2', 'dock couple', {}),
                ('enter2', 'dock flow', dict(kind='ENTER_TERMINAL', count=1))]:
            reply = self.ledger.write(command, request(occupied, rid, ver, payload))
            self.assertTrue(reply['ok'])
            ver = reply['version']
        blocked = self.ledger.write(
            'reconcile settle', request(occupied, 'settle-early', ver,
                                        dict(coupling_seq=2)))
        self.assertEqual(blocked['reasons'], ['BRIDGE_OCCUPIED'])

        # 主演练：缺清册不能结算
        drill = self.build_drill()
        missing = self.write('settle-no-roster', 'reconcile settle',
                             dict(coupling_seq=drill['coupling_seq']), expect_ok=False)
        self.assertEqual(missing['reasons'], ['ROSTER_MISSING'])
        # 清册班组人数与入桥批次不符（第二批实到两人，却报三人）
        bad_roster = dict(coupling_seq=drill['coupling_seq'], entries=[
            dict(batch_seq=drill['enter1'], teams=[dict(team='甲', count=1)]),
            dict(batch_seq=drill['enter2'],
                 teams=[dict(team='乙', count=2), dict(team='丙', count=1)])])
        mismatch = self.write('roster-bad', 'reconcile roster', bad_roster, expect_ok=False)
        self.assertEqual(mismatch['reasons'], ['ROSTER_COUNT_MISMATCH'])

    def test_roster_validation_unknown_and_incomplete_batches(self):
        drill = self.build_drill()
        unknown = dict(coupling_seq=drill['coupling_seq'], entries=[
            dict(batch_seq=999, teams=[dict(team='甲', count=1)])])
        self.assertEqual(self.write('roster-unknown', 'reconcile roster', unknown,
                                    expect_ok=False)['reasons'], ['ROSTER_BATCH_UNKNOWN'])
        incomplete = dict(coupling_seq=drill['coupling_seq'], entries=[
            dict(batch_seq=drill['enter1'], teams=[dict(team='甲', count=1)])])
        self.assertEqual(self.write('roster-incomplete', 'reconcile roster', incomplete,
                                    expect_ok=False)['reasons'], ['ROSTER_INCOMPLETE'])

    def test_roster_idempotent_duplicate_and_supplement_guards(self):
        drill = self.build_drill()
        roster = self.roster_payload(drill)
        prior_version = self.version
        first = self.write('roster', 'reconcile roster', roster)
        # 同号原样重送（含办理时的 expected_version）取回原回执
        resend = self.ledger.write('reconcile roster', request(
            self.scene, 'roster', prior_version, roster))
        self.assertEqual(resend, first)
        changed = json.loads(json.dumps(roster))
        changed['entries'][1]['teams'] = [dict(team='乙', count=1),
                                          dict(team='丁', count=1)]
        self.assertEqual(self.write('roster-conflict', 'reconcile roster', changed,
                                    expect_ok=False)['reasons'], ['ROSTER_DUPLICATE'])
        self.write('settle', 'reconcile settle', dict(coupling_seq=drill['coupling_seq']))
        # 未知班组
        self.assertEqual(self.write('sup-unknown-team', 'reconcile supplement',
                                    dict(coupling_seq=drill['coupling_seq'], team='丁',
                                         count=1, batch_seq=drill['board2']),
                                    expect_ok=False)['reasons'], ['UNKNOWN_TEAM'])
        # 未入账出口
        self.assertEqual(self.write('sup-unknown-exit', 'reconcile supplement',
                                    dict(coupling_seq=drill['coupling_seq'], team='丙',
                                         count=1, batch_seq=999),
                                    expect_ok=False)['reasons'], ['EXIT_NOT_BOOKED'])
        # 未知请求号
        self.assertEqual(self.write('sup-unknown-request', 'reconcile supplement',
                                    dict(coupling_seq=drill['coupling_seq'], team='丙',
                                         count=1, request_id='never-sent'),
                                    expect_ok=False)['reasons'], ['REQUEST_NOT_FOUND'])

    def test_existing_headcount_drills_need_no_roster(self):
        # 既有按人数办理的演练不受清册约束，结算表是可选附加
        self.write('seed', 'load-seed', joint())
        self.write('approach', 'geometry move', TARGET)
        self.write('couple', 'dock couple')
        self.write('enter', 'dock flow', dict(kind='ENTER_TERMINAL', count=2))
        self.write('exit', 'dock flow', dict(kind='EXIT_AIRCRAFT', count=2))
        view = self.ledger.show(self.scene)
        self.assertEqual(view['state']['aircraft'], 2)
        self.assertTrue(audit(self.ledger, self.scene)['ok'])

    def test_reconcile_blocked_outside_joint_mode(self):
        # dock 模式场景不能办班组结算（结构合法的清册在模式校验处即被拒）
        self.ledger.write('load-seed', request(self.scene, 'seed', 0, dict(joint(), mode='dock')))
        self.version = 1
        valid_shape = dict(coupling_seq=1, entries=[
            dict(batch_seq=1, teams=[dict(team='甲', count=1)])])
        reply = self.write('roster-other-mode', 'reconcile roster', valid_shape,
                           expect_ok=False)
        self.assertEqual(reply['reasons'], ['MODE'])

    def test_supplement_payload_requires_exactly_one_exit_reference(self):
        for bad in [dict(coupling_seq=1, team='丙', count=1),
                    dict(coupling_seq=1, team='丙', count=1, batch_seq=2, request_id='x')]:
            with self.assertRaises(Invalid):
                self.ledger.write('reconcile supplement',
                                  request(self.scene, 'bad', self.version, bad))

    def test_reconcile_tables_listed_in_grouped_history(self):
        drill = self.build_drill()
        self.write('roster', 'reconcile roster', self.roster_payload(drill))
        self.write('settle', 'reconcile settle', dict(coupling_seq=drill['coupling_seq']))
        view = self.ledger.show(self.scene, group='reconcile')
        self.assertEqual(len(view['history']['team_rosters']), 1)
        self.assertEqual(len(view['history']['settlement_vouchers']), 1)
        self.assertEqual(view['history']['settlement_supplements'], [])


if __name__ == '__main__':
    unittest.main()
