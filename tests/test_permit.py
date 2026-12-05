import json
import tempfile
import unittest
from pathlib import Path

from boarding_bridge.audit import audit
from boarding_bridge.input import content_key
from boarding_bridge.ledger import Ledger

TARGET = dict(a='3', b='3', z1='3/10', z2='3/5', direction=0)


def req(scene, rid, version, payload):
    return dict(scene_id=scene, request_id=rid, expected_version=version, payload=payload)


def survey(obs, rectangles=None):
    return dict(observation=obs, rectangles=rectangles or [])


def sample(obs, t):
    return dict(observation=obs, direction=0, A='5', t=t, plus_contact=True, minus_contact=True)


M0 = lambda obs: survey(obs)
M1 = lambda obs: survey(obs, [dict(id='M1', bounds=['7', '8', '0', '1'])])
M2 = lambda obs: survey(obs, [dict(id='tangent', bounds=['5', '6', '1/4', '1/2'])])
S0 = lambda obs: sample(obs, '0')
S1 = lambda obs: sample(obs, '1/10')
S2 = lambda obs: sample(obs, '-1/10')
S3 = lambda obs: sample(obs, '3/5')

WITNESSES = [
    (M0, S0), (M0, S1), (M0, S2),
    (M1, S0), (M1, S1),
    (M2, S0), (M2, S1), (M2, S2),
]


def inspect_payload(version, maps, samples, witnesses, drive=True, terminal=True):
    return dict(generation=1, pose_seq=2,
                maps=[m(1) for m in maps], samples=[s(1) for s in samples],
                witnesses=[dict(survey=m(1), sample=s(1)) for m, s in witnesses],
                drive=drive, terminal=terminal)


class PermitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'ledger.sqlite'
        self.ledger = Ledger(self.path)
        self.addCleanup(lambda: self.ledger.close())
        self.ledger.initialize()

    def write(self, scene, rid, version, command, payload):
        return self.ledger.write(command, req(scene, rid, version, payload))

    def open_fault(self, scene):
        seed = json.loads(Path(__file__).resolve().parents[1].joinpath('fixtures/joint.json').read_text())
        seed['scene_id'] = scene
        self.assertEqual(self.ledger.write('load-seed', seed)['ok'], True)
        moved = self.write(scene, 'extend', 1, 'geometry move', TARGET)
        self.assertEqual(moved['status'], 'FREE')
        fault = self.write(scene, 'fault', 2, 'dock fault', dict(reason='DRIVE'))
        self.assertEqual((fault['ok'], fault['status']), (True, 'HOLD'))
        self.assertEqual(self.ledger.show(scene)['state']['fault_generation'], 1)

    def full_payload(self):
        return inspect_payload(2, [M0, M1, M2], [S0, S1, S2, S3], WITNESSES + [(M0, S3), (M1, S3)])

    def test_scoped_permit_default_policy_and_in_list_renewal_chain(self):
        scene = 'chain-a'
        self.open_fault(scene)
        result = self.write(scene, 'permit', 3, 'dock inspect', self.full_payload())
        self.assertTrue(result['ok'], result)
        detail = result['detail']
        self.assertEqual(detail['policy'], 'MAX_PAIRS_PREFER_MAPS')
        self.assertEqual(detail['pairs'], 4)
        self.assertEqual(detail['maps'], sorted(content_key(m(1)) for m in (M0, M1)))
        self.assertEqual(detail['samples'], sorted(content_key(s(1)) for s in (S0, S1)))
        expected_excluded = set()
        for m in (M0, M1, M2):
            for s in (S0, S1, S2, S3):
                reasons = ()
                if m is M2:
                    reasons += ('OBSTACLE',)
                if s is S3:
                    reasons += ('INSTABILITY', 'OVERLOAD')
                if reasons:
                    expected_excluded.add((content_key(m(1)), reasons))
        self.assertEqual({(e['map'], tuple(e['reasons'])) for e in detail['exclusions']},
                         expected_excluded)
        self.assertEqual(detail['unwitnessed'], [dict(map=content_key(M1(1)), sample=content_key(S2(1)))])
        view = self.ledger.show(scene)
        self.assertEqual(view['permit']['maps'], detail['maps'])
        self.assertEqual(view['permit']['samples'], detail['samples'])
        self.assertEqual(view['unavailable'].get('repair'), 'NO_ACTIVE_REPAIR')
        # 候选排列顺序不决定签法：打乱后另起一本账，签下的两张清单完全一致
        order_scene = 'chain-order'
        self.open_fault(order_scene)
        shuffled = inspect_payload(2, [M2, M0, M1], [S3, S2, S1, S0],
                                   list(reversed(WITNESSES)) + [(M1, S3), (M0, S3)])
        reordered = self.write(order_scene, 'permit-shuffled', 3, 'dock inspect', shuffled)
        self.assertTrue(reordered['ok'], reordered)
        self.assertEqual((reordered['detail']['maps'], reordered['detail']['samples']),
                         (detail['maps'], detail['samples']))
        self.assertEqual(reordered['detail']['pairs'], 4)
        # 清单内换图：实际登记观测，保持 HOLD 与原故障代次，许可仍有效
        update = self.write(scene, 'map-to-m1', 4, 'geometry survey', M1(2))
        self.assertTrue(update['ok'], update)
        self.assertEqual(update['status'], 'HOLD')
        self.assertTrue(update['detail']['permit_effective'])
        self.assertEqual(self.ledger.show(scene)['state']['fault_generation'], 1)
        reset = self.write(scene, 'reset-on-m1', 5, 'dock reset', {})
        self.assertTrue(reset['ok'], reset)
        self.assertEqual(reset['status'], 'FREE')
        self.assertIsNone(self.ledger.show(scene)['state']['fault'])
        self.assertIsNone(self.ledger.show(scene)['permit'])
        self.assertEqual(self.ledger.show(scene)['unavailable']['permit'], 'NO_ACTIVE_PERMIT')

        # 第二本账：只补报 S2（默认清单之外）必须重新签认
        scene2 = 'chain-a2'
        self.open_fault(scene2)
        self.write(scene2, 'permit', 3, 'dock inspect', self.full_payload())
        s2 = self.write(scene2, 'sample-s2', 4, 'support sample', S2(2))
        self.assertTrue(s2['ok'])
        self.assertEqual(s2['status'], 'HOLD')
        self.assertNotIn('permit_effective', s2['detail'])
        self.assertEqual(self.ledger.show(scene2)['state']['fault_generation'], 2)
        refused = self.write(scene2, 'reset-stale', 5, 'dock reset', {})
        self.assertEqual(refused['reasons'], ['REPAIR_REQUIRED'])

        # 历史查询能还原当时签下的范围；重开账簿后旧回执取原值
        self.ledger.close()
        self.ledger = Ledger(self.path)
        historical = self.ledger.show('chain-a', 5)
        self.assertEqual(historical['state']['fault_generation'], 1)
        self.assertEqual((historical['permit']['maps'], historical['permit']['samples']),
                         (detail['maps'], detail['samples']))
        self.assertEqual(historical['state']['survey'], 5)
        replay_receipt = self.ledger.write('dock inspect', req('chain-a', 'permit', 3, self.full_payload()))
        self.assertEqual(replay_receipt, result)
        self.assertTrue(audit(self.ledger, 'chain-a')['ok'])
        self.assertTrue(audit(self.ledger, 'chain-a2')['ok'])

    def test_permit_invalidation_on_cross_side_update_and_re_signing(self):
        scene = 'chain-b'
        self.open_fault(scene)
        self.write(scene, 'permit', 3, 'dock inspect', self.full_payload())
        # 先换到默认签法允许的备用观测（M1），再报另一侧更新使当前组合成为 M1+S2
        self.write(scene, 'map-to-m1', 4, 'geometry survey', M1(2))
        cross = self.write(scene, 'sample-s2', 5, 'support sample', S2(2))
        self.assertTrue(cross['ok'], cross)
        self.assertEqual(cross['status'], 'HOLD')
        self.assertEqual(self.ledger.show(scene)['state']['fault_generation'], 2)
        self.assertIsNone(self.ledger.show(scene)['permit'])
        refused = self.write(scene, 'reset-refused', 6, 'dock reset', {})
        self.assertEqual(refused['reasons'], ['REPAIR_REQUIRED'])
        # 两侧都用更高序号报回最初内容：许可已失效，清单外更新按既语义继续推进代次
        self.write(scene, 'map-back', 6, 'geometry survey', M0(3))
        self.assertEqual(self.ledger.show(scene)['state']['fault_generation'], 3)
        self.write(scene, 'sample-back', 7, 'support sample', S0(3))
        self.assertEqual(self.ledger.show(scene)['state']['fault_generation'], 4)
        # 重送原签认请求：当前代次已不匹配，新请求遭 STALE_GENERATION；
        # 同标识原请求只取回旧回执（幂等原值），但旧许可已失效，复位仍拒绝
        resign = self.write(scene, 'permit-again', 8, 'dock inspect', self.full_payload())
        self.assertFalse(resign['ok'])
        self.assertEqual(resign['reasons'], ['STALE_GENERATION'])
        replay = self.ledger.write('dock inspect', req(scene, 'permit', 3, self.full_payload()))
        self.assertEqual(replay['ok'], True)
        self.assertEqual(replay['seq'], 4)
        self.assertEqual(self.write(scene, 'reset-old', 8, 'dock reset', {})['reasons'], ['REPAIR_REQUIRED'])
        # 门测更新同样推进代次并撤销许可（另起一本已签认账）
        door_scene = 'chain-door'
        self.open_fault(door_scene)
        self.write(door_scene, 'permit', 3, 'dock inspect', self.full_payload())
        door = dict(observation=2, model='棱雀 Q6', P=['6', '0'], q=['1/2', '0'],
                    H='3/5', direction=0, open=True)
        observed = self.write(door_scene, 'door', 4, 'dock observe', door)
        self.assertEqual(observed['status'], 'HOLD')
        self.assertEqual(self.ledger.show(door_scene)['state']['fault_generation'], 2)
        self.assertIsNone(self.ledger.show(door_scene)['permit'])
        self.assertEqual(self.write(door_scene, 'reset-door', 5, 'dock reset', {})['reasons'],
                         ['REPAIR_REQUIRED'])
        self.assertTrue(audit(self.ledger, scene)['ok'])
        self.assertTrue(audit(self.ledger, door_scene)['ok'])

    def test_scoped_inspect_validation_and_witness_rules(self):
        scene = 'guard'
        self.open_fault(scene)
        payload = self.full_payload()
        # 内容重复的候选明确拒绝（输入层）
        dup = json.loads(json.dumps(payload))
        dup['maps'].append(M0(9))
        with self.assertRaises(ValueError):
            self.write(scene, 'dup-map', 3, 'dock inspect', dup)
        dup_s = json.loads(json.dumps(payload))
        dup_s['samples'].append(S1(9))
        with self.assertRaises(ValueError):
            self.write(scene, 'dup-sample', 3, 'dock inspect', dup_s)
        # 候选必须包含当前地图和样本
        no_current = json.loads(json.dumps(payload))
        no_current['maps'] = [m(1) for m in (M1, M2)]
        no_current['witnesses'] = [w for w in no_current['witnesses']
                                   if content_key(w['survey']) != content_key(M0(1))]
        self.assertEqual(self.write(scene, 'no-map', 3, 'dock inspect', no_current)['reasons'],
                         ['STALE_EVIDENCE'])
        no_sample = json.loads(json.dumps(payload))
        no_sample['samples'] = [s(1) for s in (S1, S2, S3)]
        no_sample['witnesses'] = [w for w in no_sample['witnesses']
                                  if content_key(w['sample']) != content_key(S0(1))]
        self.assertEqual(self.write(scene, 'no-sample', 3, 'dock inspect', no_sample)['reasons'],
                         ['STALE_EVIDENCE'])
        # 当前组合缺共同见证
        no_witness = json.loads(json.dumps(payload))
        no_witness['witnesses'] = [w for w in no_witness['witnesses']
                                   if not (content_key(w['survey']) == content_key(M0(1))
                                           and content_key(w['sample']) == content_key(S0(1)))]
        self.assertEqual(self.write(scene, 'no-witness', 3, 'dock inspect', no_witness)['reasons'],
                         ['NEGATIVE_WITNESS'])
        # 见证引用了候选之外的内容，输入层拒绝
        outside = json.loads(json.dumps(payload))
        outside['witnesses'].append(dict(survey=survey(1, [dict(id='x', bounds=['9', '10', '0', '1'])]),
                                         sample=S0(1)))
        with self.assertRaises(ValueError):
            self.write(scene, 'outside', 3, 'dock inspect', outside)
        # 预先送验的候选不能更新实际观测
        self.assertEqual(self.ledger.show(scene)['state']['survey'], 1)
        self.assertEqual(self.ledger.show(scene)['state']['samples']['0:5'], 1)
        # 旧式点验请求照原语义办理
        legacy = dict(generation=1, pose_seq=2, survey_seq=1, sample_seq=1, drive=True, terminal=True)
        ok = self.write(scene, 'legacy', 3, 'dock inspect', legacy)
        self.assertTrue(ok['ok'], ok)
        self.assertEqual(self.ledger.show(scene)['repair']['generation'], 1)
        self.assertIsNone(self.ledger.show(scene)['permit'])
        reset = self.write(scene, 'legacy-reset', 4, 'dock reset', {})
        self.assertEqual(reset['status'], 'FREE')
        # 见证不肯定
        neg_scene = 'guard-neg'
        self.open_fault(neg_scene)
        neg = json.loads(json.dumps(self.full_payload()))
        neg['drive'] = False
        self.assertEqual(self.write(neg_scene, 'neg', 3, 'dock inspect', neg)['reasons'],
                         ['NEGATIVE_WITNESS'])
        # 全收合格项会暗中授权未见证的 M1+S2：签认单两清单的笛卡尔积必须全部在边内
        scene2 = 'guard-biclique'
        self.open_fault(scene2)
        signed = self.write(scene2, 'permit', 3, 'dock inspect', self.full_payload())
        for mk in signed['detail']['maps']:
            for sk in signed['detail']['samples']:
                self.assertNotEqual((mk, sk), (content_key(M1(1)), content_key(S2(1))))
        self.assertTrue(audit(self.ledger, scene)['ok'])
        self.assertTrue(audit(self.ledger, scene2)['ok'])
        self.assertTrue(audit(self.ledger, neg_scene)['ok'])


if __name__ == '__main__':
    unittest.main()
