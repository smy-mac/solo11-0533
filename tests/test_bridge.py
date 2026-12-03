import concurrent.futures
import json
from pathlib import Path
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import patch
import sys
import tempfile
import threading
import unittest

import boarding_bridge
from boarding_bridge.__main__ import main
from boarding_bridge.audit import audit
from boarding_bridge.demo import DOOR, POSE, demo, ground, joint, survey
from boarding_bridge.input import Invalid
from boarding_bridge.ledger import Ledger, encode

ROOT = Path(__file__).resolve().parents[1]
TARGET = dict(POSE, b='3')


def req(scene, rid, version, payload=None):
    return dict(scene_id=scene, request_id=rid, expected_version=version, payload=payload or {})


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'ledger.sqlite'
        self.ledger = Ledger(self.path)
        self.addCleanup(lambda: self.ledger.close())
        self.ledger.initialize()

    def write(self, command, version, payload=None, scene='s', rid=None):
        return self.ledger.write(command, req(scene, rid or command+str(version), version, payload))

    def enter(self):
        self.write('load-seed', 0, joint())
        self.write('geometry move', 1, TARGET)
        self.write('dock couple', 2)
        result = self.write('dock flow', 3, dict(kind='ENTER_TERMINAL', count=2))
        self.assertTrue(result['ok'])
        return result['detail']['evidence']['candidate_support']

    def test_public_cases_and_historical_projection(self):
        cases = demo(self.ledger)['cases']
        self.assertEqual(demo(self.ledger)['cases'], cases)
        obstacle = cases['obstacle']
        swept = obstacle['blocked']['evidence']['swept']
        self.assertEqual(swept, dict(conflicts=['edge'], envelope=['0', '6', '-1/4', '1/4'],
                                     reasons=['OBSTACLE'], survey_seq=1))
        self.assertEqual(obstacle['gap']['evidence']['alignment']['c'], '-1/2')
        self.assertEqual(obstacle['gap']['evidence']['alignment']['g'], '3/2')
        history = self.ledger.show('demo-obstacle', 1)
        self.assertEqual((history['pose']['E'], history['state']['status']), (['5', '0'], 'FREE'))
        current = self.ledger.show('demo-obstacle')
        self.assertEqual(current['refusals'][0], obstacle['blocked'])
        self.assertEqual(current['pose']['slopes'], ['1/10', '1/10'])
        self.assertEqual(current['alignment']['g'], '1/2')
        self.assertEqual(current['alignment']['c'], '1/2')
        self.assertEqual([current['support'][k] for k in ('R0','R_plus','R_minus')], ['24/5','18/5','18/5'])
        wheel = cases['support']
        bad = wheel['blocked']['evidence']['target_support']
        self.assertEqual((bad['R_plus'], bad['R_minus']), ('48/5', '-12/5'))
        self.assertCountEqual(bad['reasons'], ['INSTABILITY', 'OVERLOAD'])
        before = self.ledger.show('demo-support', 1)
        self.assertEqual((before['pose']['A'], before['state']['people'], before['coupling']), ('4', 0, None))
        good = wheel['approach']['detail']['target_support']
        self.assertEqual((good['R_plus'], good['R_minus']), ('21/5','3'))
        batch = wheel['enter']['detail']['evidence']['candidate_support']
        self.assertEqual((batch['R_plus'], batch['R_minus']), ('13/2','31/10'))
        self.assertEqual(wheel['overload']['evidence']['candidate_support']['R_plus'], '153/20')
        self.assertEqual(self.ledger.show('demo-support')['state']['people'], 2)
        normal = self.ledger.show('demo-normal')
        self.assertEqual((normal['state']['aircraft'], normal['pose']['b'], normal['coupling']), (2,'2',None))
        for name in cases:
            self.assertTrue(audit(self.ledger, 'demo-'+name)['ok'])

    def test_freeze_reopen_new_coupling_and_evacuation(self):
        cases = demo(self.ledger)['cases']['freeze']
        self.assertEqual(cases['door']['detail']['alignment']['h'], '3/10')
        self.assertEqual(cases['height']['evidence']['alignment']['h'], '3/10')
        self.assertEqual(cases['level']['detail']['grade']['slopes'], ['1/10','1/5'])
        self.assertEqual(cases['level']['detail']['target_support']['R_plus'], '18/5')
        self.ledger.close()
        self.ledger = Ledger(self.path)
        view = self.ledger.show('demo-freeze')
        self.assertEqual(view['alignment']['h'], '0')
        self.assertEqual(view['alignment']['g'], '1/2')
        self.assertEqual(view['coupling']['generation'], 2)
        self.assertEqual([view['state'][k] for k in ('entered','aircraft','returned','people')], [2,0,2,0])
        faults = view['history']['fault_cases']
        self.assertEqual([r['first']['people'] for r in faults if 'first' in r], [2,2])
        self.assertEqual([(r['before'],r['after']) for r in view['history']['evacuation_batches']], [(2,1),(1,0)])
        self.assertEqual(len(view['history']['couplings']), 3)
        self.assertEqual(len(view['history']['repair_checks']), 1)

    def test_interrupted_evacuation_rolls_back_every_row(self):
        wheels = self.enter()
        self.assertEqual((wheels['R_plus'], wheels['R_minus'], wheels['total']), ('29/5','19/5','14'))
        self.write('dock fault', 4, dict(reason='DRIVE'))
        request = req('s', 'evac', 5)
        def fail(table):
            if table == 'evacuation_batches':
                self.assertEqual(self.ledger.db.execute('SELECT count(*) FROM evacuation_batches').fetchone()[0], 1)
                self.assertEqual(self.ledger.scene('s')[1]['people'], 2)
                raise RuntimeError('interrupted')
        self.ledger.hook = fail
        with self.assertRaisesRegex(RuntimeError, 'interrupted'):
            self.ledger.write('dock evacuate', request)
        self.ledger.close()
        self.ledger = Ledger(self.path)
        view = self.ledger.show('s')
        self.assertEqual(view['state']['people'], 2)
        self.assertEqual(view['history']['evacuation_batches'], [])
        self.assertEqual(view['version'], 5)
        result = self.ledger.write('dock evacuate', request)
        self.assertTrue(result['ok'])
        self.assertEqual(self.ledger.write('dock evacuate', request), result)
        self.assertEqual(self.ledger.show('s')['state']['people'], 1)
        self.assertTrue(audit(self.ledger, 's')['ok'])

    def test_concurrent_versions_and_idempotency(self):
        self.write('load-seed', 0, joint())
        barrier = threading.Barrier(2)
        def compete(i):
            ledger = Ledger(self.path)
            try:
                barrier.wait(timeout=5)
                return ledger.write('geometry move', req('s', f'move-{i}', 1,
                                      dict(TARGET, z2='3/5' if i else '1/2')))
            finally:
                ledger.close()
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            results = list(pool.map(compete, range(2)))
        self.assertEqual(sum(r['ok'] for r in results), 1)
        self.assertEqual(next(r['reasons'] for r in results if not r['ok']), ['VERSION_CONFLICT'])
        self.assertEqual(len(self.ledger.show('s')['history']['motion_steps']), 1)
        first = self.write('geometry survey', 2, survey(2), rid='map')
        self.assertEqual(self.write('geometry survey', 2, survey(2), rid='map'), first)
        self.assertEqual(self.write('geometry survey', 3, survey(3), rid='map')['reasons'], ['REQUEST_ID_CONFLICT'])
        late = self.write('geometry survey', 3, survey(2), rid='late')
        self.assertEqual(late['reasons'], ['LATE_OBSERVATION'])
        self.assertEqual(self.ledger.show('s')['version'], 3)

    def test_audit_identifies_first_tampered_entity(self):
        self.enter()
        self.assertTrue(audit(self.ledger, 's')['ok'])
        view = self.ledger.show('s')
        record = view['history']['support_checks'][0]
        record['R0'] = '999'
        self.ledger.db.execute('UPDATE support_checks SET data=? WHERE scene=? AND seq=?', (encode(record), 's', 1))
        result = audit(self.ledger, 's')
        self.assertEqual((result['ok'], result['entity'], result['seq']), (False,'support_checks',1))

    def test_free_freeze_and_blocked_emergency_then_restore(self):
        self.enter()
        hit = survey(2, [dict(id='bridge', bounds=['1','2','0','1'])])
        self.assertEqual(self.write('geometry survey', 4, hit)['status'], 'HOLD')
        reply = self.write('dock evacuate', 5)
        self.assertEqual(reply['reasons'], ['OBSTACLE'])
        self.assertEqual(self.ledger.show('s')['state']['people'], 2)
        self.assertTrue(self.write('geometry survey', 5, survey(3))['ok'])
        self.assertTrue(self.write('dock evacuate', 6)['ok'])
        self.assertEqual(self.ledger.show('s')['fault']['first']['people'], 2)
        self.write('load-seed', 0, joint(), scene='empty')
        self.assertEqual(self.write('support sample', 1, ground('4','1',2), scene='empty')['status'], 'HOLD')
        self.assertEqual(self.write('support sample', 2, ground('5','1',2), scene='empty')['status'], 'HOLD')
        self.assertEqual(self.ledger.show('empty')['fault']['generation'], 1)
        self.assertTrue(self.write('support sample', 3, ground('4','0',3), scene='empty')['ok'])
        repair = dict(generation=2, pose_seq=1, survey_seq=1, sample_seq=3, drive=True, terminal=True)
        self.assertEqual(self.write('dock inspect', 4, repair, scene='empty')['reasons'], ['STALE_EVIDENCE'])
        self.assertTrue(self.write('dock inspect', 4, dict(repair, sample_seq=4), scene='empty', rid='current')['ok'])
        self.assertEqual(self.write('dock reset', 5, scene='empty')['status'], 'FREE')

    def test_validation_schema_and_mode(self):
        for payload in [dict(joint(), extra=True), dict(joint(), pose=dict(POSE, direction=True)),
                        dict(joint(), pose=dict(POSE, a='2000000/1000000')),
                        dict(joint(), pose=dict(POSE, z1='3/0')), dict(joint(), pose=dict(POSE, a='2.1'))]:
            with self.assertRaises(Invalid):
                self.write('load-seed', 0, payload)
        self.write('load-seed', 0, joint())
        self.assertEqual(self.write('dock bench-pose', 1, TARGET)['reasons'], ['BENCH_ONLY'])
        self.assertEqual(self.write('dock release', 1)['reasons'], ['NOT_COUPLED'])
        first = self.write('geometry move', 1, TARGET)
        self.assertEqual(self.write('geometry move', 1, dict(TARGET, b='3.0')), first)
        self.ledger.initialize()
        self.assertEqual(self.ledger.show('s')['version'], 2)
        self.ledger.db.execute('PRAGMA user_version=99')
        with self.assertRaisesRegex(Invalid, 'UNKNOWN_SCHEMA'):
            self.ledger.initialize()

    def cli(self, *args, status=0):
        output = StringIO()
        with patch.object(sys, 'argv', ['bridge', '--db', str(self.path), *args]), redirect_stdout(output):
            actual = main()
        self.assertEqual(actual, status, output.getvalue())
        return json.loads(output.getvalue())

    def fixture(self, *args, name, status=0):
        return self.cli(*args, '--input', str(ROOT/'fixtures'/f'{name}.json'), status=status)

    def test_cli_independent_geometry_grade_and_turn(self):
        self.fixture('load-seed', name='geometry-ok')
        view = self.cli('geometry','show','--scene','geometry-ok')
        self.assertEqual(view['pose']['slopes'], ['0','3/10'])
        path = Path(self.tmp.name)/'pose.json'
        path.write_text(encode(dict(TARGET, z1='0', z2='17/20')))
        result = self.cli('geometry','assess','--scene','geometry-ok','--input',str(path),status=1)
        self.assertEqual(result['detail']['grade']['segments'], [2])
        rejected = self.fixture('geometry','move',name='geometry-grade-blocked',status=1)
        self.assertEqual(rejected['reasons'], ['SLOPE'])
        self.assertEqual(self.ledger.show('geometry-ok')['pose']['z2'], '9/10')
        self.assertTrue(self.fixture('geometry','move',name='geometry-level')['ok'])
        self.fixture('load-seed', name='geometry-turn-blocked')
        failure = self.fixture('geometry','move',name='geometry-turn',status=1)
        self.assertEqual(failure['evidence']['swept']['envelope'], ['-21/4','21/4','-21/4','21/4'])
        self.assertEqual(failure['evidence']['swept']['conflicts'], ['turn-only'])
        self.write('geometry survey',1,survey(2),scene='geometry-turn-blocked')
        turn = self.write('geometry move',2,dict(POSE,direction=1),scene='geometry-turn-blocked')
        self.assertEqual(turn['detail']['target']['E'], ['0','5'])
        seed = joint()
        seed['samples'].append(ground('4', direction=1))
        self.write('load-seed',0,seed)
        self.assertTrue(self.write('geometry move',1,dict(POSE,direction=1))['ok'])

    def test_cli_independent_support_and_dock_boundaries(self):
        for name, status, plus, minus in [('support-ok',0,'7','1/5'),('support-zero',1,'36/5','0')]:
            self.fixture('load-seed',name=name)
            result = self.fixture('support','assess','--scene',name,name='support-target',status=status)
            self.assertEqual((result['detail']['R_plus'],result['detail']['R_minus']), (plus,minus))
        self.fixture('support','sample',name='support-measure')
        self.assertEqual(self.cli('support','show','--scene','support-ok')['history']['support_checks'][0]['R_plus'],'7')
        for key, label, status, expected in [('min','min',0,'1/4'),('max','max',0,'3/4'),
                                              ('over','over',1,'4/5'),('no-evidence','missing',1,None)]:
            self.fixture('load-seed', name='dock-'+key)
            result = self.fixture('dock','couple',name='dock-'+label+'-couple',status=status)
            if status:
                self.assertIn('DOOR_MISSING' if expected is None else 'COMPRESSION', result['reasons'])
                if expected is None:
                    self.assertIn('SUPPORT_MISSING', result['reasons'])
                alignment = result['evidence']['alignment']
            else:
                alignment = result['detail']['evidence']['alignment']
            self.assertEqual(alignment['c'], expected)
        self.assertEqual(self.write('dock bench-pose',2,TARGET,scene='dock-min')['status'],'HOLD')
        self.assertEqual(self.write('dock bench-support',3,ground('5',observation=2),scene='dock-min')['status'],'HOLD')
        self.assertEqual(self.cli('dock','show','--scene','dock-min')['fault']['generation'],2)

    def test_emergency_uses_own_slope_limit_and_current_repair(self):
        seed = dict(joint(), mode='dock', pose=TARGET)
        self.write('load-seed', 0, seed)
        self.assertTrue(self.write('dock couple', 1)['ok'])
        self.assertTrue(self.write('dock flow', 2, dict(kind='ENTER_TERMINAL', count=1))['ok'])
        self.assertEqual(self.write('dock bench-pose', 3, dict(TARGET,z2='11/10'))['status'], 'HOLD')
        failure = self.write('dock evacuate', 4)
        self.assertEqual(failure['evidence']['grade']['slopes'], ['1/10', '4/15'])
        self.assertEqual(failure['reasons'], ['SLOPE'])
        self.assertTrue(self.write('dock bench-pose', 4, dict(TARGET,z2='21/20'))['ok'])
        witness = dict(generation=2,pose_seq=5,survey_seq=1,sample_seq=1,drive=True,terminal=True)
        self.assertTrue(self.write('dock inspect', 5, witness)['ok'])
        result = self.write('dock evacuate', 6)
        self.assertEqual(result['detail']['evidence']['grade']['slopes'], ['1/10','1/4'])
        self.assertEqual(self.write('dock reset', 7)['reasons'], ['SLOPE'])
        self.assertTrue(self.write('dock bench-pose', 7, TARGET)['ok'])
        self.assertEqual(self.write('dock reset', 8)['reasons'], ['REPAIR_REQUIRED'])
        self.assertTrue(self.write('dock inspect', 8, dict(witness,generation=3,pose_seq=8))['ok'])
        self.assertEqual(self.write('dock reset', 9)['status'], 'FREE')
        self.assertTrue(audit(self.ledger, 's')['ok'])

    def test_package_import_location(self):
        print('imported package:', boarding_bridge.__file__)
        self.assertEqual(Path(boarding_bridge.__file__).resolve().parent, ROOT/'boarding_bridge')
