import hashlib
import json
import sqlite3
from fractions import Fraction
from pathlib import Path

from . import geometry, support, dock
from .input import Invalid, integer, pose, request, require, normalize
from .operations import Operations, Refusal, initial, require as domain_require

TABLES = ('bridge_poses', 'obstacle_surveys', 'motion_steps', 'ground_samples', 'support_checks',
          'door_observations', 'couplings', 'passenger_batches', 'fault_cases', 'evacuation_batches',
          'repair_checks', 'team_rosters', 'settlement_vouchers', 'settlement_supplements', 'state_history')

RECONCILE_COMMANDS = ('reconcile roster', 'reconcile settle', 'reconcile supplement')


def encode(value):
    def fraction(obj):
        if isinstance(obj, Fraction):
            return str(obj)
        raise TypeError(type(obj))
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), default=fraction)


class Ledger:
    def __init__(self, path, hook=None):
        self.db = sqlite3.connect(path, isolation_level=None, timeout=15)
        self.db.execute('PRAGMA foreign_keys=ON')
        self.hook = hook

    def close(self):
        self.db.close()

    def initialize(self):
        self.db.execute('BEGIN IMMEDIATE')
        try:
            version = self.db.execute('PRAGMA user_version').fetchone()[0]
            if version == 0:
                require(not self.db.execute('SELECT 1 FROM sqlite_master LIMIT 1').fetchone(), 'UNKNOWN_SCHEMA')
                for statement in Path(__file__).with_name('schema.sql').read_text().split(';'):
                    if statement.strip():
                        self.db.execute(statement)
                self.db.execute('PRAGMA user_version=2')
            else:
                require(1 <= version <= 2, 'UNKNOWN_SCHEMA')
                if version == 1:
                    for statement in Path(__file__).with_name('migration_v2.sql').read_text().split(';'):
                        if statement.strip():
                            self.db.execute(statement)
                    self.db.execute('PRAGMA user_version=2')
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def ready(self):
        version = self.db.execute('PRAGMA user_version').fetchone()[0]
        require(1 <= version <= 2, 'UNINITIALIZED' if version == 0 else 'UNKNOWN_SCHEMA')

    def transaction(self, work, immediate=False):
        self.db.execute('BEGIN IMMEDIATE' if immediate else 'BEGIN')
        try:
            self.ready()
            result = work()
            self.db.commit()
            return result
        except BaseException:
            self.db.rollback()
            raise

    def scene(self, scene):
        row = self.db.execute('SELECT version,projection FROM scenes WHERE id=?', (scene,)).fetchone()
        return (row[0], json.loads(row[1])) if row else (0, None)

    def read(self, scene, table, seq, item):
        row = self.db.execute(f'SELECT data FROM {table} WHERE scene=? AND seq=? AND item=?',
                              (scene, seq, item)).fetchone()
        if row is None:
            raise RuntimeError(f'missing {table} {seq} {item}')
        return json.loads(row[0])

    def operation(self, scene, state, seq):
        return Operations(state, seq, lambda table, n, item: self.read(scene, table, n, item))

    def write(self, command, raw):
        req = request(command, raw)
        return self.transaction(lambda: self.apply(command, req), True)

    def apply(self, command, req):
        scene, rid, expected, data = (req[k] for k in ('scene_id', 'request_id', 'expected_version', 'payload'))
        raw = encode(req)
        digest = hashlib.sha256(encode([command, req]).encode()).hexdigest()
        prior = self.db.execute('SELECT fingerprint,result FROM receipts WHERE scene=? AND request_id=?',
                                (scene, rid)).fetchone()
        if prior:
            return json.loads(prior[1]) if prior[0] == digest else dict(ok=False, reasons=['REQUEST_ID_CONFLICT'])
        version, state = self.scene(scene)
        seq = version+1
        result = dict(scene_id=scene, request_id=rid, version=version, ok=False)
        try:
            domain_require(expected == version, 'VERSION_CONFLICT')
            domain_require((command == 'load-seed') == (state is None), 'SCENE_EXISTS' if state else 'SCENE_MISSING')
            if state is None:
                state = initial(data['mode'])
            if command in RECONCILE_COMMANDS:
                from . import reconciliation
                detail, ops = reconciliation.apply(self, scene, state, command, data, seq)
            else:
                ops = self.operation(scene, state, seq)
                detail = ops.seed(data) if command == 'load-seed' else ops.dispatch(command, data)
        except Refusal as exc:
            result.update(exc.detail)
            committed = None
        else:
            if state['entered'] != state['people']+state['aircraft']+state['returned']:
                raise RuntimeError('passenger conservation')
            if version == 0:
                self.db.execute('INSERT INTO scenes VALUES (?,?,?,?)', (scene, state['mode'], seq, encode(state)))
            self.db.execute('INSERT INTO events VALUES (?,?,?,?)', (scene, seq, command, raw))
            for (table, item), value in ops.rows.items():
                self.db.execute(f'INSERT INTO {table} VALUES (?,?,?,?)', (scene, seq, item, encode(value)))
                if self.hook:
                    self.hook(table)
            self.db.execute('INSERT INTO state_history VALUES (?,?,?,?)', (scene, seq, '', encode(state)))
            self.db.execute('UPDATE scenes SET version=?,projection=? WHERE id=?', (seq, encode(state), scene))
            committed = seq
            result.update(ok=True, seq=seq, version=seq, status=state['status'], detail=detail)
        self.db.execute('INSERT INTO receipts VALUES (?,?,?,?,?)', (scene, rid, digest, encode(result), committed))
        return json.loads(encode(result))

    def assess(self, command, scene, data):
        def work():
            version, state = self.scene(scene)
            require(state is not None, 'SCENE_MISSING')
            ops = self.operation(scene, state, version+1)
            if command == 'geometry':
                require(state['mode'] in ('geometry', 'joint'), 'MODE')
                detail = ops.motion(pose(data))
            elif state['mode'] == 'support':
                query = normalize(data, dict(pose=pose, people=lambda x: integer(x, 0, 4)))
                detail = ops.wheel(query['pose'], query['people'])
            else:
                require(state['mode'] == 'joint', 'MODE')
                normalize(data, {})
                detail = ops.wheel(ops.pose(), state['people'])
            return dict(ok=not detail['reasons'], version=version, detail=detail, reasons=detail['reasons'])
        return self.transaction(work)

    def reconcile_account(self, scene, coupling_seq):
        from . import reconciliation
        def work():
            version, state = self.scene(scene)
            require(state is not None, 'SCENE_MISSING')
            return reconciliation.account(self, scene, state, coupling_seq)
        return self.transaction(work)

    def history(self, scene, table, seq):
        return [json.loads(row[0]) for row in self.db.execute(
            f'SELECT data FROM {table} WHERE scene=? AND seq<=? ORDER BY seq,item', (scene, seq))]

    def show(self, scene, seq=None, group=None):
        def work():
            version, state = self.scene(scene)
            require(state is not None, 'SCENE_MISSING')
            if seq is not None:
                integer(seq, 1, version)
                version, state = seq, self.read(scene, 'state_history', seq, '')
            ops = self.operation(scene, state, version+1)
            p = ops.pose()
            view = dict(ok=True, scene_id=scene, version=version, state=state,
                        pose=geometry.describe(p) if p else None, survey=ops.survey(), door=ops.door(),
                        support=ops.wheel(p, state['people']) if p and state['mode'] != 'geometry' else None,
                        alignment=dock.alignment(p, ops.door()) if p and state['mode'] in ('joint', 'dock') else None,
                        coupling=ops.get('couplings', state['coupling']), fault=ops.get('fault_cases', state['fault']),
                        repair=ops.get('repair_checks', state['repair']))
            if state['mode'] == 'support':
                checks = self.history(scene, 'support_checks', version)
                if checks:
                    last = checks[-1]
                    view['support'] = last
                    view['support_is_current'] = (state['samples'].get(ops.wheel_item(last['key']))
                                                  == last['sample_seq'])
            missing = {'pose': 'POSE_MISSING', 'survey': 'MAP_MISSING', 'door': 'DOOR_MISSING',
                       'support': ('SUPPORT_NOT_APPLICABLE' if state['mode'] == 'geometry' else 'SUPPORT_NOT_MEASURED'),
                       'alignment': 'ALIGNMENT_NOT_APPLICABLE', 'coupling': 'NO_ACTIVE_COUPLING',
                       'fault': 'NO_ACTIVE_FAULT', 'repair': 'NO_ACTIVE_REPAIR'}
            view['unavailable'] = {k: reason for k, reason in missing.items() if view[k] is None}
            groups = {'geometry': TABLES[:3], 'support': TABLES[3:5], 'dock': TABLES[5:-1],
                      'reconcile': TABLES[11:14]}
            view['history'] = {t: self.history(scene, t, version) for t in groups.get(group, TABLES[:-1])}
            if seq is None:
                view['refusals'] = [json.loads(r[0]) for r in self.db.execute(
                    'SELECT result FROM receipts WHERE scene=? AND seq IS NULL ORDER BY rowid', (scene,))]
            return json.loads(encode(view))
        return self.transaction(work)
