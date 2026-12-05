from . import geometry as geo, support, dock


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
                repair=None, coupling_generation=0, fault_generation=0, lane=None)


class Operations:
    def __init__(self, state, seq, read, rid=None):
        self.s = state
        self.seq = seq
        self.read = read
        self.rid = rid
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

    def wheel(self, pose, people, balance=None):
        item = self.wheel_item(support.key(pose))
        sample = self.get('ground_samples', self.s['samples'].get(item), item)
        return support.assess(pose, people, sample, balance)

    def static(self, people, emergency=False, balance=None):
        pose = self.pose()
        return dict(grade=geo.slope(pose, emergency), clearance=geo.clearance(pose, self.survey()),
                    support=self.wheel(pose, people, balance))

    @staticmethod
    def reasons(evidence):
        return [r for entry in evidence.values() if isinstance(entry, dict)
                for r in entry.get('reasons', [])]

    def record_support(self, evidence):
        for item, entry in evidence.items():
            if 'sample_seq' in entry:
                self.put('support_checks', entry, item)

    def references(self):
        pose = self.pose()
        return dict(pose_seq=self.s['pose'], survey_seq=self.s['survey'],
                    sample_seq=self.s['samples'].get(self.wheel_item(support.key(pose))))

    # ------------------------------------------------------------------
    # 具名站位放行：同一接靠内入桥 / 换边 / 离桥均按旅客与 + / - 站位办理
    # ------------------------------------------------------------------

    LANE_SIDES = ('+', '-')
    LANE_ACTIONS = ('ENTER_TERMINAL', 'SWITCH_SIDE', 'EXIT_TERMINAL')

    def active_lane(self):
        """当前接靠对应的具名台账；换了接靠或尚未启用时返回 None。"""
        lane = self.s.get('lane')
        if lane is None or lane.get('coupling_seq') != self.s['coupling']:
            return None
        return lane

    def ensure_lane(self, coupling):
        lane = self.s.get('lane')
        if lane is None or lane.get('coupling_seq') != self.s['coupling']:
            lane = dict(coupling_seq=self.s['coupling'], generation=coupling['generation'],
                        enabled_seq=self.seq, passengers={}, slips={}, requests={})
            self.s['lane'] = lane
        return lane

    @staticmethod
    def lane_counts(lane):
        plus = minus = 0
        for person in lane['passengers'].values():
            if person.get('active'):
                if person['side'] == '+':
                    plus += 1
                else:
                    minus += 1
        return plus, minus, plus + minus

    def lane_balance(self, lane=None):
        lane = lane if lane is not None else self.active_lane()
        if lane is None:
            return None
        plus, minus, people = self.lane_counts(lane)
        return plus - minus if people or plus or minus else None

    def lane_wheel(self, people, balance):
        return self.wheel(self.pose(), people, balance)

    @staticmethod
    def slip_brief(slip):
        return dict(id=slip['id'], passenger=slip['passenger'], action=slip['action'],
                    side=slip.get('side'), from_side=slip.get('from_side'),
                    allowed_sides=slip.get('allowed_sides'), status=slip['status'],
                    outcome=slip.get('outcome'), issued_seq=slip.get('issued_seq'),
                    report_seq=slip.get('report_seq'), request_uid=slip.get('request_uid'),
                    ref=slip.get('ref'))

    def lane_view(self, lane=None):
        lane = lane if lane is not None else self.s.get('lane')
        if lane is None:
            return None
        plus, minus, people = self.lane_counts(lane)
        slips = list(lane['slips'].values())
        return dict(enabled=True, coupling_seq=lane['coupling_seq'], generation=lane['generation'],
                    enabled_seq=lane['enabled_seq'], bound=(lane['coupling_seq'] == self.s['coupling']),
                    plus=plus, minus=minus, people=people, balance=plus - minus,
                    positions=[dict(passenger=pid, side=p['side'], on_bridge=bool(p.get('active')),
                                   enter_slip=p.get('enter_slip'), exit_slip=p.get('exit_slip'),
                                   confirmed_seq=p.get('confirmed_seq'), exit_seq=p.get('exit_seq'))
                              for pid, p in sorted(lane['passengers'].items())],
                    open_slips=[self.slip_brief(s) for s in slips if s['status'] == 'OPEN'],
                    slips=[self.slip_brief(s) for s in sorted(slips, key=lambda x: x['issued_seq'])],
                    requests=[dict(uid=r['uid'], ref=r.get('ref'), passenger=r['passenger'],
                                  action=r['action'], allowed_sides=r.get('allowed_sides'),
                                  policy=r.get('policy'), status=r['status'], slip=r.get('slip'),
                                  side=r.get('side'), reasons=r.get('reasons', []), seq=r['seq'])
                              for r in sorted(lane['requests'].values(), key=lambda x: x['seq'])])

    def lane_states(self, slips):
        """枚举给定单集合任意子集先完成后的所有可达站位状态并核验轮载。

        每张单至多对应一名旅客的一个动作，且同一旅客不会同时持有两张未结单，
        因此各单效果相互独立，子集枚举即覆盖“已发未报动作可能做了也可能没做”
        的全部物理状态。
        """
        lane = self.active_lane()
        base_plus, base_minus, _ = self.lane_counts(lane)
        states = []
        for mask in range(1 << len(slips)):
            plus, minus = base_plus, base_minus
            for i, slip in enumerate(slips):
                if not (mask >> i) & 1:
                    continue
                action, side = slip['action'], slip.get('side')
                if action == 'ENTER_TERMINAL':
                    if side == '+':
                        plus += 1
                    else:
                        minus += 1
                elif action == 'SWITCH_SIDE':
                    if slip.get('from_side') == '+':
                        plus -= 1
                    else:
                        minus -= 1
                    if side == '+':
                        plus += 1
                    else:
                        minus += 1
                elif action == 'EXIT_TERMINAL':
                    if slip.get('from_side') == '+':
                        plus -= 1
                    else:
                        minus -= 1
            people = plus + minus
            reasons = []
            if people > 4:
                reasons.append('CAPACITY')
            if people < 0:
                reasons.append('INVENTORY')
            support = self.lane_wheel(people, plus - minus) if people >= 0 else None
            if support is not None:
                reasons += support['reasons']
            states.append(dict(mask=mask, plus=plus, minus=minus, people=people,
                              support=support, reasons=list(dict.fromkeys(reasons))))
        return states

    @staticmethod
    def state_brief(state):
        support = state['support']
        return dict(mask=state['mask'], plus=state['plus'], minus=state['minus'],
                    people=state['people'], reasons=state['reasons'],
                    R0=None if support is None or support['R0'] is None else str(support['R0']),
                    R_plus=None if support is None or support['R_plus'] is None else str(support['R_plus']),
                    R_minus=None if support is None or support['R_minus'] is None else str(support['R_minus']))

    def lane_dispatch(self, data):
        require(self.s['status'] == 'COUPLED',
                'HOLD' if self.s['status'] == 'HOLD' else 'NOT_COUPLED')
        coupling = self.get('couplings', self.s['coupling'])
        require(coupling['references'] == self.references() and coupling['door_seq'] == self.s['door'],
                'STALE_COUPLING')
        # 普通通行仍须校验当前接靠证据、普通坡度与净空。
        evidence = self.coupling_evidence(self.s['people'])
        guard = evidence['grade']['reasons'] + evidence['clearance']['reasons'] + evidence['alignment']['reasons']
        check(guard, evidence=evidence)
        self.record_support(evidence)

        lane = self.ensure_lane(coupling)
        open_slips = [s for s in lane['slips'].values() if s['status'] == 'OPEN']
        open_pids = {s['passenger'] for s in open_slips}
        candidate = list(open_slips)
        issued, outcomes, signed_new = [], [], []

        for index, item in enumerate(data['items']):
            uid = f'R{self.seq}-{index + 1}'
            pid, action, allowed = item['passenger'], item['action'], item['sides']
            ref, policy = item.get('ref'), data.get('policy', 'PREFER')
            person = lane['passengers'].get(pid)
            active = bool(person and person.get('active'))
            pre_reasons = []
            if pid in open_pids:
                pre_reasons.append('PASSENGER_OPEN_SLIP')
            if action == 'ENTER_TERMINAL':
                if active:
                    pre_reasons.append('PASSENGER_ON_BRIDGE')
            elif action == 'SWITCH_SIDE':
                if not active:
                    pre_reasons.append('PASSENGER_NOT_ON_BRIDGE')
                elif allowed[0] == person['side']:
                    pre_reasons.append('LANE_SAME_SIDE')
            else:  # EXIT_TERMINAL
                if not active:
                    pre_reasons.append('PASSENGER_NOT_ON_BRIDGE')
            if pre_reasons:
                record = dict(uid=uid, ref=ref, passenger=pid, action=action, allowed_sides=allowed,
                              policy=policy, status='REJECTED', reasons=list(dict.fromkeys(pre_reasons)), seq=self.seq)
                self.put('lane_requests', record, uid)
                lane['requests'][uid] = record
                outcomes.append(dict(uid=uid, ref=ref, passenger=pid, action=action, status='REJECTED',
                                     reasons=record['reasons']))
                continue

            from_side = person['side'] if active else None
            choices = allowed if action != 'EXIT_TERMINAL' else [None]
            # 默认 PREFER 口径只采用报送中最优先的允许站位；该站位在任意子集下
            # 不合格时整项留下等回报，不擅自降级到可接受的另一侧。FALLBACK 口径
            # 才按优先顺序尝试全部允许站位，首次可行即签。
            trial_sides = choices if policy == 'FALLBACK' else choices[:1]
            chosen = None
            chosen_states = None
            preferred_block = None
            for side in trial_sides:
                slip_id = f'L{self.seq}-{len(signed_new) + 1}'
                slip = dict(id=slip_id, request_uid=uid, ref=ref, seq=self.seq, issued_seq=self.seq,
                            request_id=self.rid, passenger=pid, action=action, side=side, from_side=from_side,
                            allowed_sides=allowed, policy=policy, status='OPEN', outcome=None,
                            report_seq=None, coupling_seq=self.s['coupling'],
                            generation=coupling['generation'])
                states = self.lane_states(candidate + [slip])
                bad = [st for st in states if st['reasons']]
                if not bad:
                    chosen, chosen_states = slip, states
                    break
                if preferred_block is None:
                    preferred_block = [self.state_brief(st) for st in bad]

            if chosen is None:
                # 所有允许站位在现有未结单+本单的任意子集下都不合格：留下未获准请求。
                reasons = list(dict.fromkeys(r for st in (preferred_block or []) for r in st['reasons']))
                status = 'PENDING'
                record = dict(uid=uid, ref=ref, passenger=pid, action=action, allowed_sides=allowed,
                              policy=policy, status=status, reasons=reasons, blocking=preferred_block, seq=self.seq)
                self.put('lane_requests', record, uid)
                lane['requests'][uid] = record
                outcomes.append(dict(uid=uid, ref=ref, passenger=pid, action=action, status=status,
                                     reasons=reasons, blocking=preferred_block))
                continue

            slip['safety'] = [self.state_brief(st) for st in chosen_states]
            self.put('lane_slips', chosen, chosen['id'])
            lane['slips'][chosen['id']] = chosen
            record = dict(uid=uid, ref=ref, passenger=pid, action=action, allowed_sides=allowed,
                          policy=policy, status='ISSUED', slip=chosen['id'], side=chosen['side'],
                          reasons=[], seq=self.seq)
            self.put('lane_requests', record, uid)
            lane['requests'][uid] = record
            brief = self.slip_brief(chosen)
            brief['safety'] = slip['safety']
            issued.append(brief)
            outcomes.append(dict(uid=uid, ref=ref, passenger=pid, action=action, status='ISSUED',
                                 slip=chosen['id'], side=chosen['side']))
            candidate.append(chosen)
            signed_new.append(chosen)
            open_pids.add(pid)

        if not issued:
            raise Refusal(['LANE_NO_SLIP_ISSUED'], items=outcomes, lane=self.lane_view(lane))
        return dict(policy=data.get('policy', 'PREFER'), issued=issued, requests=outcomes,
                    lane=self.lane_view(lane))

    def resolve_lane_slip(self, lane, data):
        sid = data.get('slip')
        if sid:
            slip = lane['slips'].get(sid)
            require(slip is not None, 'LANE_SLIP_NOT_FOUND', slip=sid)
            return slip
        ref = data.get('request')
        require(ref is not None, 'LANE_NO_IDENTIFIER')
        req = lane['requests'].get(ref)
        if req is None:
            matches = [r for r in lane['requests'].values() if r.get('ref') == ref]
            req = matches[-1] if matches else None
        require(req is not None, 'LANE_REQUEST_NOT_FOUND', request=ref)
        if not req.get('slip'):
            raise Refusal(['LANE_NO_SLIP'], request=dict(uid=req['uid'], ref=req.get('ref'),
                                                          passenger=req['passenger'], action=req['action'],
                                                          status=req['status'], reasons=req.get('reasons', [])))
        slip = lane['slips'].get(req['slip'])
        require(slip is not None, 'LANE_SLIP_NOT_FOUND', slip=req['slip'])
        return slip

    def lane_report(self, data):
        lane = self.active_lane()
        require(lane is not None, 'LANE_NOT_ENABLED')
        require(self.s['status'] in ('COUPLED', 'HOLD'),
                'HOLD' if self.s['status'] == 'HOLD' else 'NOT_COUPLED')
        slip = self.resolve_lane_slip(lane, data)
        result = data['result']

        # 已结单的重复/矛盾确认先做幂等与一致性判定：换请求号重发同一确认
        # 只入账一次；相互矛盾的确认拒收。该判定不改任何站位与客流实绩，
        # 冻结中重发旧确认同样适用（不能借此把已返楼的人放回桥上）。
        if slip['status'] != 'OPEN':
            if slip.get('outcome') == result:
                report = dict(slip_id=slip['id'], result=result, duplicate=True, booked=False,
                              passenger=slip['passenger'], action=slip['action'], side=slip.get('side'),
                              existing_status=slip['status'], existing_report_seq=slip.get('report_seq'),
                              witness=bool(data.get('witness')), seq=self.seq)
                self.put('lane_reports', report, slip['id'])
                return dict(duplicate=True, booked=False, report=report, slip=self.slip_brief(slip),
                            lane=self.lane_view(lane))
            raise Refusal(['CONFLICTING_REPORT'], slip=self.slip_brief(slip),
                          existing_outcome=slip.get('outcome'), incoming=result)

        if self.s['status'] == 'HOLD':
            # 冻结后只能补交现场见证来结算冻结前已发出的未结旧单，不能新放行。
            require(data.get('witness') is True, 'LANE_WITNESS_REQUIRED',
                    generation=self.s['fault_generation'])

        bp, bm, before_people = self.lane_counts(lane)
        before_support = self.lane_wheel(before_people, bp - bm)
        booked = False
        if result == 'NOT_EXECUTED':
            slip['status'] = 'CLOSED'
            slip['outcome'] = 'NOT_EXECUTED'
            slip['report_seq'] = self.seq
            after_support = before_support
        else:
            pid, action, side = slip['passenger'], slip['action'], slip.get('side')
            person = lane['passengers'].get(pid)
            if action == 'ENTER_TERMINAL':
                lane['passengers'][pid] = dict(passenger=pid, side=side, active=True,
                                               enter_slip=slip['id'], enter_seq=slip['issued_seq'],
                                               confirmed_seq=self.seq)
                self.s['people'] += 1
                self.s['entered'] += 1
            elif action == 'SWITCH_SIDE':
                require(person is not None and person.get('active'), 'LANE_PERSON_ABSENT', passenger=pid)
                person['side'] = side
                person.setdefault('side_history', []).append(
                    dict(side=side, slip=slip['id'], seq=self.seq))
            else:
                require(person is not None and person.get('active'), 'LANE_PERSON_ABSENT', passenger=pid)
                person['active'] = False
                person['exit_slip'] = slip['id']
                person['exit_seq'] = self.seq
                self.s['people'] -= 1
                self.s['returned'] += 1
            slip['status'] = 'DONE'
            slip['outcome'] = 'EXECUTED'
            slip['report_seq'] = self.seq
            booked = True
            ap, am, after_people = self.lane_counts(lane)
            after_support = self.lane_wheel(after_people, ap - am)

        report = dict(slip_id=slip['id'], result=result, duplicate=False, booked=booked,
                      passenger=slip['passenger'], action=slip['action'], side=slip.get('side'),
                      witness=bool(data.get('witness')),
                      before=dict(plus=bp, minus=bm, people=before_people, support=before_support),
                      after=dict(plus=self.lane_counts(lane)[0], minus=self.lane_counts(lane)[1],
                                 people=self.s['people'], support=after_support),
                      seq=self.seq)
        self.put('lane_reports', report, slip['id'])
        self.record_support({'lane_before_support': before_support, 'lane_after_support': after_support})
        return dict(duplicate=False, booked=booked, report=report, slip=self.slip_brief(slip),
                    support=after_support, lane=self.lane_view(lane))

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

    def changed(self, reason, affects_free=False):
        if self.s['mode'] not in ('joint', 'dock'):
            return {}
        evidence = self.static(self.s['people'])
        self.record_support(evidence)
        invalid = evidence['clearance']['reasons'] or evidence['support']['reasons']
        if self.s['status'] in ('COUPLED', 'HOLD') or (affects_free and invalid):
            return dict(evidence=evidence, fault=self.freeze(reason))
        return dict(evidence=evidence)

    def register_survey(self, data):
        self.fresh(self.survey(), data)
        self.s['survey'] = self.put('obstacle_surveys', data)
        return dict(survey=data, **self.changed('MAP_CHANGED', True))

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
        return dict(sample=data, **(self.changed('SUPPORT_CHANGED', True) if current else {}))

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
        # 具名站位已启用的接靠里，人数批次入口不得再增减具名库存。
        lane = self.active_lane()
        require(lane is None, 'LANE_NAMED_ONLY', lane=self.lane_view(lane))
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

    def evacuate(self, data):
        require(self.s['status'] == 'HOLD', 'NOT_HOLD')
        lane = self.active_lane()
        if lane is not None:
            # 存在已发未结动作时，不能把旧单当成肯定没执行，也不能在不清账时撤离。
            open_slips = [s for s in lane['slips'].values() if s['status'] == 'OPEN']
            require(not open_slips, 'LANE_OPEN_ACTIONS',
                    open_actions=[self.slip_brief(s) for s in open_slips], lane=self.lane_view(lane))
            pid = data.get('passenger')
            require(pid is not None, 'LANE_PASSENGER_REQUIRED', lane=self.lane_view(lane))
            person = lane['passengers'].get(pid)
            require(person is not None and person.get('active'), 'LANE_PERSON_ABSENT', passenger=pid)
            before = self.s['people']
            bp, bm, counted = self.lane_counts(lane)
            require(counted == before, 'INVENTORY', counted=counted, people=before)
            pose = self.pose()
            grade = geo.slope(pose, True)  # 应急仍用原有应急坡度工况
            clearance = geo.clearance(pose, self.survey())
            before_support = self.lane_wheel(before, bp - bm)
            ap = bp - (1 if person['side'] == '+' else 0)
            am = bm - (1 if person['side'] == '-' else 0)
            after_support = self.lane_wheel(before - 1, ap - am)
            evidence = dict(grade=grade, clearance=clearance, support=before_support,
                           candidate_support=after_support,
                           lane=dict(passenger=pid, side=person['side'], plus_before=bp, minus_before=bm,
                                     plus_after=ap, minus_after=am))
            check(self.reasons(evidence), evidence=evidence)
            record = dict(before=before, after=before - 1, destination='TERMINAL', fault_seq=self.s['fault'],
                          generation=self.s['fault_generation'], named=True, passenger=pid,
                          side=person['side'], evidence=evidence)
            self.put('evacuation_batches', record)
            self.record_support(evidence)
            person['active'] = False
            person['exit_seq'] = self.seq
            person['exit_reason'] = 'EMERGENCY_EVACUATION'
            self.s['people'] -= 1
            self.s['returned'] += 1
            return record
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

    def inspect(self, data):
        require(self.s['status'] == 'HOLD', 'NOT_HOLD')
        require(data['generation'] == self.s['fault_generation'], 'STALE_GENERATION')
        require(all(data[k] == v for k, v in self.references().items()), 'STALE_EVIDENCE', current=self.references())
        require(data['drive'] and data['terminal'], 'NEGATIVE_WITNESS')
        self.s['repair'] = self.put('repair_checks', data)
        return data

    def reset(self, _):
        require(self.s['status'] == 'HOLD', 'NOT_HOLD')
        require(self.s['people'] == 0, 'OCCUPIED')
        repair = self.get('repair_checks', self.s['repair'])
        require(repair and repair['generation'] == self.s['fault_generation'] and
                all(repair[k] == v for k, v in self.references().items()), 'REPAIR_REQUIRED')
        evidence = self.static(0)
        check(self.reasons(evidence), evidence=evidence)
        self.record_support(evidence)
        self.put('fault_cases', dict(open_seq=self.s['fault'], repair_seq=self.s['repair'], evidence=evidence), 'close')
        self.close_coupling()
        self.s.update(status='FREE', fault=None, repair=None)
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
                    'dock inspect': self.inspect, 'dock reset': self.reset,
                    'dock lane-dispatch': self.lane_dispatch, 'dock lane-submit': self.lane_dispatch,
                    'dock lane-issue': self.lane_dispatch, 'dock lane': self.lane_dispatch,
                    'dock lane-report': self.lane_report, 'dock lane-confirm': self.lane_report,
                    'dock lane-reply': self.lane_report, 'dock report': self.lane_report,
                    'dock confirm': self.lane_report}
        return handlers[command](data)
