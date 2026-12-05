from . import geometry as geo, support, dock
from .input import content_key


class Refusal(Exception):
    def __init__(self, reasons, **evidence):
        self.detail = dict(reasons=list(dict.fromkeys(reasons)), **evidence)


def check(reasons, **evidence):
    if reasons:
        raise Refusal(reasons, **evidence)


def require(condition, code, **evidence):
    check([] if condition else [code], **evidence)


def initial(mode):
    return dict(mode=mode, status='FREE', people=0, entered=0, aircraft=0, returned=0,
                pose=None, survey=None, door=None, samples={}, coupling=None, fault=None,
                repair=None, permit=None, coupling_generation=0, fault_generation=0)


class Operations:
    def __init__(self, state, seq, read):
        self.s = state
        self.seq = seq
        self.read = read
        self.rows = {}

    def put(self, table, data, item=''):
        record = dict(data, seq=self.seq)
        self.rows[table, item] = record
        return self.seq

    def get(self, table, seq, item=''):
        if seq is None:
            return None
        if seq == self.seq and (table, item) in self.rows:
            return self.rows[table, item]
        return self.read(table, seq, item)

    def pose(self):
        return self.get('bridge_poses', self.s['pose'])

    def survey(self):
        return self.get('obstacle_surveys', self.s['survey'])

    def door(self):
        return self.get('door_observations', self.s['door'])

    @staticmethod
    def wheel_item(key):
        direction, axle = key
        return f'{direction}:{axle}'

    def wheel(self, pose, people):
        item = self.wheel_item(support.key(pose))
        sample = self.get('ground_samples', self.s['samples'].get(item), item)
        return support.assess(pose, people, sample)

    def current_sample(self):
        pose = self.pose()
        item = self.wheel_item(support.key(pose))
        return self.get('ground_samples', self.s['samples'].get(item), item)

    def static(self, people, emergency=False):
        pose = self.pose()
        return dict(grade=geo.slope(pose, emergency), clearance=geo.clearance(pose, self.survey()),
                    support=self.wheel(pose, people))

    @staticmethod
    def reasons(evidence):
        return [r for entry in evidence.values() for r in entry['reasons']]

    def record_support(self, evidence):
        for item, entry in evidence.items():
            if 'sample_seq' in entry:
                self.put('support_checks', entry, item)

    def references(self):
        pose = self.pose()
        return dict(pose_seq=self.s['pose'], survey_seq=self.s['survey'],
                    sample_seq=self.s['samples'].get(self.wheel_item(support.key(pose))))

    def seed(self, data):
        if 'survey' in data:
            self.s['survey'] = self.put('obstacle_surveys', data['survey'])
        if 'pose' in data:
            self.s['pose'] = self.put('bridge_poses', data['pose'])
        for sample in data.get('samples', []):
            self.save_sample(sample)
        if 'door' in data:
            self.s['door'] = self.put('door_observations', data['door'])
        if self.s['mode'] == 'joint':
            evidence = self.static(0)
            check(self.reasons(evidence), evidence=evidence)
            self.record_support(evidence)
        return dict(mode=self.s['mode'])

    def motion(self, target):
        start = self.pose()
        evidence = geo.assess(start, target, self.survey())
        reasons = evidence['reasons'][:]
        if self.s['mode'] == 'joint':
            wheels = dict(start_support=self.wheel(start, 0), target_support=self.wheel(target, 0))
            evidence.update(wheels)
            reasons += self.reasons(wheels)
        state_reason = ('OCCUPIED' if self.s['people'] else 'HOLD' if self.s['status'] == 'HOLD'
                        else 'RELEASE_REQUIRED' if self.s['status'] == 'COUPLED' else None)
        evidence['reasons'] = ([state_reason] if state_reason else [])+reasons
        evidence['start_pose_seq'] = self.s['pose']
        return evidence

    def move(self, target):
        evidence = self.motion(target)
        check(evidence['reasons'], evidence=evidence)
        self.s['pose'] = self.put('bridge_poses', target)
        self.put('motion_steps', dict(evidence, target_pose_seq=self.seq))
        self.record_support({k: evidence[k] for k in ('start_support', 'target_support') if k in evidence})
        return evidence

    def fresh(self, old, data):
        require(old is None or data['observation'] > old['observation'], 'LATE_OBSERVATION', current=old)

    def freeze(self, reason):
        old = self.get('fault_cases', self.s['fault'])
        first = old['first'] if old else dict(reason=reason, pose_seq=self.s['pose'],
                                               coupling_seq=self.s['coupling'], people=self.s['people'], seq=self.seq)
        self.s['fault_generation'] += 1
        self.s['status'] = 'HOLD'
        record = dict(first=first, reason=reason, generation=self.s['fault_generation'],
                      previous=self.s['fault'], references=self.references())
        self.s['fault'] = self.put('fault_cases', record)
        return record

    def active_permit(self):
        permit = self.get('reset_permits', self.s['permit']) if self.s['permit'] is not None else None
        if permit is not None and permit['generation'] == self.s['fault_generation']:
            return permit
        return None

    def permit_covers(self, kind, data):
        permit = self.active_permit()
        if permit is None:
            return False
        key = content_key(data)
        return key in (permit['maps'] if kind == 'survey' else permit['samples'])

    def changed(self, reason, affects_free=False, candidate=None, kind=None):
        if self.s['mode'] not in ('joint', 'dock'):
            return {}
        evidence = self.static(self.s['people'])
        self.record_support(evidence)
        invalid = evidence['clearance']['reasons'] or evidence['support']['reasons']
        if self.s['status'] == 'HOLD' and candidate is not None and self.permit_covers(kind, candidate):
            return dict(evidence=evidence, permit_effective=True)
        if self.s['status'] in ('COUPLED', 'HOLD') or (affects_free and invalid):
            return dict(evidence=evidence, fault=self.freeze(reason))
        return dict(evidence=evidence)

    def register_survey(self, data):
        self.fresh(self.survey(), data)
        self.s['survey'] = self.put('obstacle_surveys', data)
        return dict(survey=data, **self.changed('MAP_CHANGED', True, data, 'survey'))

    def save_sample(self, data):
        item = self.wheel_item((data['direction'], data['A']))
        self.fresh(self.get('ground_samples', self.s['samples'].get(item), item), data)
        self.s['samples'][item] = self.put('ground_samples', data, item)

    def register_sample(self, data):
        if 'ground' in data:
            require(self.s['mode'] == 'support', 'BENCH_ONLY')
            sample = data['ground']
            require((sample['direction'], sample['A']) == support.key(data['pose']), 'SAMPLE_POSITION')
            self.save_sample(sample)
            result = self.wheel(data['pose'], data['people'])
            self.record_support({'bench': result})
            return dict(sample=sample, support=result)
        self.save_sample(data)
        pose = self.pose()
        current = pose and (data['direction'], data['A']) == support.key(pose)
        if not current:
            return dict(sample=data)
        return dict(sample=data, **self.changed('SUPPORT_CHANGED', True, data, 'sample'))

    def observe(self, data):
        old = self.door()
        self.fresh(old, data)
        require(old is None or (old['model'], old['q']) == (data['model'], data['q']), 'AIRCRAFT_CONFIG')
        self.s['door'] = self.put('door_observations', data)
        return dict(alignment=dock.alignment(self.pose(), self.door()), **self.changed('DOOR_CHANGED'))

    def bench_pose(self, data):
        self.s['pose'] = self.put('bridge_poses', data)
        return dict(pose=geo.describe(data), **self.changed('BENCH_POSE_CHANGED'))

    def coupling_evidence(self, people):
        return dict(self.static(people), alignment=dock.alignment(self.pose(), self.door()))

    def couple(self, _):
        require(self.s['status'] == 'FREE' and not self.s['people'], 'NOT_FREE')
        evidence = self.coupling_evidence(0)
        check(self.reasons(evidence), evidence=evidence)
        self.s['coupling_generation'] += 1
        record = dict(evidence=evidence, references=self.references(), door_seq=self.s['door'],
                      generation=self.s['coupling_generation'])
        self.s['coupling'] = self.put('couplings', record)
        self.record_support(evidence)
        self.s['status'] = 'COUPLED'
        return record

    def close_coupling(self):
        if self.s['coupling'] is not None:
            self.put('couplings', dict(open_seq=self.s['coupling']), 'close')
            self.s['coupling'] = None

    def release(self, _):
        require(not self.s['people'], 'OCCUPIED')
        require(self.s['status'] == 'COUPLED', 'NOT_COUPLED')
        self.close_coupling()
        self.s['status'] = 'FREE'
        return {}

    def flow(self, data):
        require(self.s['status'] == 'COUPLED', 'NOT_COUPLED')
        coupling = self.get('couplings', self.s['coupling'])
        require(coupling['references'] == self.references() and coupling['door_seq'] == self.s['door'],
                'STALE_COUPLING')
        kind, count = data['kind'], data['count']
        before = self.s['people']
        after = before+count if kind == 'ENTER_TERMINAL' else before-count
        require(after >= 0, 'INVENTORY')
        require(after <= 4, 'CAPACITY')
        evidence = self.coupling_evidence(before)
        evidence['candidate_support'] = self.wheel(self.pose(), after)
        check(self.reasons(evidence), evidence=evidence)
        field = {'ENTER_TERMINAL': 'entered', 'EXIT_AIRCRAFT': 'aircraft', 'EXIT_TERMINAL': 'returned'}[kind]
        self.s[field] += count
        self.s['people'] = after
        record = dict(data, before=before, after=after, coupling_seq=self.s['coupling'],
                      generation=coupling['generation'], evidence=evidence)
        self.put('passenger_batches', record)
        self.record_support(evidence)
        return record

    def evacuate(self, _):
        require(self.s['status'] == 'HOLD', 'NOT_HOLD')
        before = self.s['people']
        require(before >= 1, 'INVENTORY')
        evidence = self.static(before, True)
        evidence['candidate_support'] = self.wheel(self.pose(), before-1)
        check(self.reasons(evidence), evidence=evidence)
        record = dict(before=before, after=before-1, destination='TERMINAL', fault_seq=self.s['fault'],
                      generation=self.s['fault_generation'], evidence=evidence)
        self.put('evacuation_batches', record)
        self.record_support(evidence)
        self.s['people'] -= 1
        self.s['returned'] += 1
        return record

    def combination_check(self, pose, survey, sample):
        grade = geo.slope(pose)
        clearance = geo.clearance(pose, survey)
        wheel = support.assess(pose, 0, sample) if sample is not None else None
        reasons = grade['reasons']+clearance['reasons']
        if wheel is None:
            wheel = dict(reasons=['SUPPORT_MISSING'], sample_seq=None)
        reasons += wheel['reasons']
        return dict(grade=grade, clearance=clearance, support=wheel, reasons=reasons)

    def scoped_inspect(self, data):
        require(self.s['mode'] == 'joint', 'MODE')
        require(self.s['status'] == 'HOLD', 'NOT_HOLD')
        require(data['generation'] == self.s['fault_generation'], 'STALE_GENERATION')
        require(data['pose_seq'] == self.s['pose'], 'STALE_EVIDENCE', current=self.references())
        require(data['drive'] and data['terminal'], 'NEGATIVE_WITNESS')
        pose = self.pose()
        maps = {content_key(m): m for m in data['maps']}
        samples = {content_key(s): s for s in data['samples']}
        current_map, current_sample = content_key(self.survey()), content_key(self.current_sample())
        require(current_map in maps and current_sample in samples, 'STALE_EVIDENCE',
                current=self.references())
        witnesses = {(content_key(w['survey']), content_key(w['sample'])) for w in data['witnesses']}
        require((current_map, current_sample) in witnesses, 'NEGATIVE_WITNESS')
        eligibility, exclusions, unwitnessed = set(), [], []
        wheel_position = support.key(pose)
        for mk, survey in maps.items():
            for sk, sample in samples.items():
                require((sample['direction'], sample['A']) == wheel_position, 'SAMPLE_POSITION')
                verdict = self.combination_check(pose, dict(survey, seq=None), dict(sample, seq=None))
                if verdict['reasons']:
                    exclusions.append(dict(map=mk, sample=sk, reasons=verdict['reasons']))
                elif (mk, sk) in witnesses:
                    eligibility.add((mk, sk))
                else:
                    unwitnessed.append(dict(map=mk, sample=sk))
        require((current_map, current_sample) in eligibility, 'REPAIR_REQUIRED')
        map_keys, sample_keys = sorted(maps), sorted(samples)
        choice = None
        for mask in range(1, 1 << len(map_keys)):
            chosen_maps = [map_keys[i] for i in range(len(map_keys)) if mask >> i & 1]
            if current_map not in chosen_maps:
                continue
            common = [sk for sk in sample_keys
                      if all((mk, sk) in eligibility for mk in chosen_maps)]
            if current_sample not in common:
                continue
            candidate = (len(chosen_maps)*len(common), len(chosen_maps), chosen_maps, common)
            if choice is None or candidate[:3] > choice[:3]:
                choice = candidate
        pair_count, _, chosen_maps, chosen_samples = choice
        record = dict(generation=data['generation'], pose_seq=data['pose_seq'],
                      drive=data['drive'], terminal=data['terminal'],
                      maps=chosen_maps, samples=chosen_samples,
                      map_contents={mk: maps[mk] for mk in chosen_maps},
                      sample_contents={sk: samples[sk] for sk in chosen_samples},
                      policy='MAX_PAIRS_PREFER_MAPS', pairs=pair_count,
                      exclusions=exclusions, unwitnessed=unwitnessed)
        self.s['repair'] = None
        self.s['permit'] = self.put('reset_permits', record)
        return record

    def inspect(self, data):
        if 'maps' in data:
            return self.scoped_inspect(data)
        require(self.s['status'] == 'HOLD', 'NOT_HOLD')
        require(data['generation'] == self.s['fault_generation'], 'STALE_GENERATION')
        require(all(data[k] == v for k, v in self.references().items()), 'STALE_EVIDENCE', current=self.references())
        require(data['drive'] and data['terminal'], 'NEGATIVE_WITNESS')
        self.s['permit'] = None
        self.s['repair'] = self.put('repair_checks', data)
        return data

    def reset(self, _):
        require(self.s['status'] == 'HOLD', 'NOT_HOLD')
        require(self.s['people'] == 0, 'OCCUPIED')
        permit = self.active_permit()
        if permit is not None:
            require(content_key(self.survey()) in permit['maps']
                    and content_key(self.current_sample()) in permit['samples'],
                    'REPAIR_REQUIRED', permit_generation=permit['generation'])
        else:
            repair = self.get('repair_checks', self.s['repair'])
            require(repair and repair['generation'] == self.s['fault_generation'] and
                    all(repair[k] == v for k, v in self.references().items()), 'REPAIR_REQUIRED')
        evidence = self.static(0)
        check(self.reasons(evidence), evidence=evidence)
        self.record_support(evidence)
        if permit is not None:
            self.put('fault_cases', dict(open_seq=self.s['fault'], permit_seq=self.s['permit'],
                                         evidence=evidence), 'close')
        else:
            self.put('fault_cases', dict(open_seq=self.s['fault'], repair_seq=self.s['repair'],
                                         evidence=evidence), 'close')
        self.close_coupling()
        self.s.update(status='FREE', fault=None, repair=None, permit=None)
        return evidence

    def dispatch(self, command, data):
        group, _ = command.split()
        mode = self.s['mode']
        if command.startswith('dock bench-'):
            require(mode == 'dock', 'BENCH_ONLY')
        elif command == 'geometry survey':
            require(mode in ('joint', 'geometry', 'dock'), 'MODE')
        else:
            require(mode in ('joint', group), 'MODE')
        handlers = {'geometry move': self.move, 'geometry survey': self.register_survey,
                    'support sample': self.register_sample, 'dock observe': self.observe,
                    'dock bench-support': self.register_sample, 'dock bench-pose': self.bench_pose,
                    'dock couple': self.couple, 'dock release': self.release, 'dock flow': self.flow,
                    'dock fault': lambda d: self.freeze(d['reason']), 'dock evacuate': self.evacuate,
                    'dock inspect': self.inspect, 'dock reset': self.reset}
        return handlers[command](data)
