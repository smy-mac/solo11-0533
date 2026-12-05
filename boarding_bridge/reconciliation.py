"""班组结算：把一次接靠的已办实绩销账到合成班组。

结算只引用已经入账的实绩（普通离桥批次与冻结后的应急撤离），不改变客流台账，
只追加只读的清册、签单和补单行。班组归属由一个穷举求解器推断：枚举所有与
实绩相容的归属，只有在 *每一种* 相容归属中都成立的班组名额才允许正式销账，
其余名额只在整场层面生效、保留待落户份额。
"""

import json

from .operations import Refusal, require

ROSTER_TABLE = 'team_rosters'
VOUCHER_TABLE = 'settlement_vouchers'
SUPPLEMENT_TABLE = 'settlement_supplements'

BOARDING = 'BOARDING'      # 入机名额（仅 EXIT_AIRCRAFT 实绩）
RETURN = 'RETURN'          # 回楼名额（普通 EXIT_TERMINAL 或应急撤离）
SOLUTION_CAP = 200_000


def fail(reason, **evidence):
    raise Refusal([reason], **evidence)


def apply(ledger, scene, state, command, data, seq):
    require(state['mode'] == 'joint', 'MODE')
    ops = ledger.operation(scene, state, seq)
    if command == 'reconcile roster':
        detail = register_roster(ledger, scene, state, ops, data)
    elif command == 'reconcile settle':
        detail = settle(ledger, scene, state, ops, data)
    else:
        detail = supplement(ledger, scene, state, ops, data)
    return detail, ops


def rows(ledger, scene, table):
    return [(row[0], json.loads(row[1])) for row in ledger.db.execute(
        f'SELECT item,data FROM {table} WHERE scene=? ORDER BY seq,item', (scene,))]


def coupling_facts(ledger, scene, coupling_seq):
    """读取一次接靠的完整实绩：入桥批次、可销账出口、故障与撤离的关联。"""
    coupling = ledger.read(scene, 'couplings', coupling_seq, '')
    require('open_seq' not in coupling, 'COUPLING_CLOSED', coupling_seq=coupling_seq)
    passengers = [json.loads(row[0]) for row in ledger.db.execute(
        'SELECT data FROM passenger_batches WHERE scene=? ORDER BY seq,item', (scene,))]
    entries = [p for p in passengers if p['kind'] == 'ENTER_TERMINAL'
               and p['coupling_seq'] == coupling_seq]
    require(entries, 'COUPLING_NO_ENTRY', coupling_seq=coupling_seq)
    fault_coupling = set()
    for _, record in rows(ledger, scene, 'fault_cases'):
        if 'first' in record and record['first'].get('coupling_seq') == coupling_seq:
            fault_coupling.add(record['first']['seq'])
    exits = []
    for batch in passengers:
        if batch['kind'] == 'ENTER_TERMINAL' or batch['coupling_seq'] != coupling_seq:
            continue
        kind = BOARDING if batch['kind'] == 'EXIT_AIRCRAFT' else RETURN
        exits.append(dict(seq=batch['seq'], kind=kind, count=batch['count'],
                          source='passenger_batches', ref_seq=batch['seq']))
    for _, evac in rows(ledger, scene, 'evacuation_batches'):
        if evac['fault_seq'] in fault_coupling:
            exits.append(dict(seq=evac['seq'], kind=RETURN, count=1,
                              source='evacuation_batches', ref_seq=evac['fault_seq']))
    exits.sort(key=lambda item: item['seq'])
    return dict(coupling=coupling, coupling_seq=coupling_seq, entries=entries, exits=exits)


def load_roster(ledger, scene, coupling_seq):
    for _, record in rows(ledger, scene, ROSTER_TABLE):
        if record['coupling_seq'] == coupling_seq:
            return record
    return None


def load_voucher(ledger, scene, coupling_seq):
    for _, record in rows(ledger, scene, VOUCHER_TABLE):
        if record['coupling_seq'] == coupling_seq:
            return record
    return None


def supplements_for(ledger, scene, coupling_seq):
    return [record for _, record in rows(ledger, scene, SUPPLEMENT_TABLE)
            if record['coupling_seq'] == coupling_seq]


def roster_maps(roster):
    teams = set()
    batch_teams = {}
    for entry in roster['entries']:
        members = {line['team']: line['count'] for line in entry['teams']}
        batch_teams[entry['batch_seq']] = members
        teams.update(members)
    return teams, batch_teams


def validate_roster_against_facts(roster, facts):
    entry_seqs = {batch['seq'] for batch in facts['entries']}
    seen = set()
    for entry in roster['entries']:
        batch_seq = entry['batch_seq']
        require(batch_seq in entry_seqs, 'ROSTER_BATCH_UNKNOWN', batch_seq=batch_seq)
        require(batch_seq not in seen, 'ROSTER_BATCH_DUPLICATE', batch_seq=batch_seq)
        seen.add(batch_seq)
        actual = next(batch['count'] for batch in facts['entries'] if batch['seq'] == batch_seq)
        total = sum(line['count'] for line in entry['teams'])
        require(total == actual, 'ROSTER_COUNT_MISMATCH', batch_seq=batch_seq,
                roster_total=total, actual=actual)
    require(seen == entry_seqs, 'ROSTER_INCOMPLETE',
            roster_batches=sorted(seen), entry_batches=sorted(entry_seqs))


def register_roster(ledger, scene, state, ops, data):
    coupling_seq = data['coupling_seq']
    facts = coupling_facts(ledger, scene, coupling_seq)
    existing = load_roster(ledger, scene, coupling_seq)
    if existing is not None:
        require(existing['request'] == data, 'ROSTER_DUPLICATE', coupling_seq=coupling_seq)
        return existing
    validate_roster_against_facts(data, facts)
    record = dict(coupling_seq=coupling_seq, entries=data['entries'], request=data,
                  teams=sorted({line['team'] for entry in data['entries']
                                for line in entry['teams']}))
    ops.put(ROSTER_TABLE, record, str(coupling_seq))
    return record


def compositions(total, slots):
    """total 拆成 slots 个非负整数的全部组合。"""
    if slots == 1:
        yield (total,)
        return
    for head in range(total + 1):
        for tail in compositions(total - head, slots - 1):
            yield (head,) + tail


def solve(facts, roster, constraints):
    """枚举所有与实绩、清册、已收补单相容的班组归属。

    一个归属把每个出口的名额先按入桥批次拆分（在桥人数守恒），再在每个批次
    内派给该批次的班组。班组从其入桥批次累计走出的人数不得超过入桥人数，
    出口也只能取该时刻已经入桥且尚未离桥的人。约束来自已接受补单。
    """
    teams, batch_teams = roster_maps(roster)
    entries = [dict(seq=batch['seq'], count=batch['count'],
                    teams=batch_teams[batch['seq']]) for batch in facts['entries']]
    exits = facts['exits']
    remaining = {entry['seq']: entry['count'] for entry in entries}
    team_used = {entry['seq']: {team: 0 for team in entry['teams']} for entry in entries}
    assignments = {}
    memo = set()
    solutions = []

    def enumerate_teams(exit_record, chosen, position, current):
        if position == len(chosen):
            total = {team: sum(split.get(team, 0) for split in current.values())
                     for team in teams}
            constraint = constraints.get(exit_record['seq'], {})
            if all(total.get(team, 0) >= amount for team, amount in constraint.items()):
                yield dict(total), {seq: dict(split) for seq, split in current.items()}
            return
        entry, take = chosen[position]
        team_names = list(entry['teams'])
        for comp in compositions(take, len(team_names)):
            split = {team: amount for team, amount in zip(team_names, comp) if amount}
            # 班组容量：本批次该班组累计离桥（含本出口）不超过入桥人数
            if any(team_used[entry['seq']][team] + amount > entry['teams'][team]
                   for team, amount in split.items()):
                continue
            current[entry['seq']] = split
            yield from enumerate_teams(exit_record, chosen, position + 1, current)
            del current[entry['seq']]

    def enumerate_exit(index):
        if len(solutions) >= SOLUTION_CAP:
            fail('ATTRIBUTION_TOO_MANY', solutions=SOLUTION_CAP)
        if index == len(exits):
            if any(remaining[entry['seq']] for entry in entries):
                return
            key = tuple((seq, tuple(sorted(split.items())))
                        for seq, split in sorted(assignments.items()))
            if key not in memo:
                memo.add(key)
                solutions.append({seq: dict(split) for seq, split in assignments.items()})
            return
        exit_record = exits[index]
        n = exit_record['count']
        # 出口只能从该时刻已经入桥、且仍在桥上的批次取人
        eligible = [entry for entry in entries
                    if entry['seq'] < exit_record['seq'] and remaining[entry['seq']] > 0]
        for comp in compositions(n, len(eligible)):
            chosen = [(entry, take) for entry, take in zip(eligible, comp)
                      if take and take <= remaining[entry['seq']]]
            if sum(take for _, take in chosen) != n:
                continue
            for team_total, batch_split in enumerate_teams(exit_record, chosen, 0, {}):
                for entry, take in chosen:
                    remaining[entry['seq']] -= take
                    for team, amount in batch_split[entry['seq']].items():
                        team_used[entry['seq']][team] += amount
                assignments[exit_record['seq']] = team_total
                enumerate_exit(index + 1)
                del assignments[exit_record['seq']]
                for entry, take in chosen:
                    remaining[entry['seq']] += take
                    for team, amount in batch_split[entry['seq']].items():
                        team_used[entry['seq']][team] -= amount

    enumerate_exit(0)
    return build_outcome(teams, exits, solutions)


def build_outcome(teams, exits, solutions):
    team_totals = {BOARDING: {team: [None, None] for team in teams},
                   RETURN: {team: [None, None] for team in teams}}
    per_exit = {exit_record['seq']: {team: [None, None] for team in teams}
                for exit_record in exits}

    def observe(bucket, value):
        lo, hi = bucket
        bucket[0] = value if lo is None else min(lo, value)
        bucket[1] = value if hi is None else max(hi, value)

    for solution in solutions:
        for exit_record in exits:
            seq = exit_record['seq']
            for team in teams:
                amount = solution[seq].get(team, 0)
                observe(team_totals[exit_record['kind']][team], amount)
                observe(per_exit[seq][team], amount)
    forced_keys = set()
    for kind in (BOARDING, RETURN):
        for team, (lo, hi) in team_totals[kind].items():
            if lo == hi and lo:
                forced_keys.add((kind, team, lo))
    forced_per_exit = []
    for exit_record in exits:
        seq = exit_record['seq']
        for team, (lo, hi) in per_exit[seq].items():
            if lo == hi and lo:
                forced_per_exit.append(dict(exit_seq=seq, team=team, count=lo,
                                            kind=exit_record['kind']))
    return dict(feasible=bool(solutions), solutions=len(solutions),
                forced_team_totals=sorted(
                    (dict(kind=kind, team=team, count=count)
                     for kind, team, count in forced_keys),
                    key=lambda item: (item['kind'], item['team'])),
                forced_per_exit=forced_per_exit, per_exit=per_exit)


def scene_seats(facts):
    seats = {BOARDING: 0, RETURN: 0}
    for exit_record in facts['exits']:
        seats[exit_record['kind']] += exit_record['count']
    return seats


def build_voucher(seq, facts, roster, outcome, request):
    """默认签法 team_first：能在所有相容归属中成立的班组名额直接落到班组账，
    其余整场名额签为共用待落户份额。整场席位当即全部生效。"""
    settled = list(outcome['forced_per_exit'])
    pending = []
    for exit_record in facts['exits']:
        confirmed = sum(item['count'] for item in settled if item['exit_seq'] == exit_record['seq'])
        remaining_count = exit_record['count'] - confirmed
        if remaining_count:
            candidates = sorted(team for team, (_, hi) in
                                outcome['per_exit'][exit_record['seq']].items() if hi)
            pending.append(dict(exit_seq=exit_record['seq'], kind=exit_record['kind'],
                                count=remaining_count, candidate_teams=candidates))
    return dict(seq=seq, coupling_seq=facts['coupling_seq'], request=request,
                style='team_first', scene_seats=scene_seats(facts),
                settled=settled, pending=pending,
                roster_teams=sorted({line['team'] for entry in roster['entries']
                                     for line in entry['teams']}),
                solutions=outcome['solutions'])


def settle(ledger, scene, state, ops, data):
    coupling_seq = data['coupling_seq']
    require(state['people'] == 0, 'BRIDGE_OCCUPIED', people=state['people'])
    facts = coupling_facts(ledger, scene, coupling_seq)
    roster = load_roster(ledger, scene, coupling_seq)
    require(roster is not None, 'ROSTER_MISSING', coupling_seq=coupling_seq)
    require(load_voucher(ledger, scene, coupling_seq) is None, 'SETTLEMENT_DUPLICATE',
            coupling_seq=coupling_seq)
    outcome = solve(facts, roster, {})
    require(outcome['feasible'], 'ATTRIBUTION_CONFLICT')
    voucher = build_voucher(seq=ops.seq, facts=facts, roster=roster,
                            outcome=outcome, request=data)
    ops.put(VOUCHER_TABLE, voucher, str(coupling_seq))
    return voucher


def exit_index(facts):
    return {item['seq']: item for item in facts['exits']}


def supplement(ledger, scene, state, ops, data):
    coupling_seq = data['coupling_seq']
    facts = coupling_facts(ledger, scene, coupling_seq)
    roster = load_roster(ledger, scene, coupling_seq)
    require(roster is not None, 'ROSTER_MISSING', coupling_seq=coupling_seq)
    voucher = load_voucher(ledger, scene, coupling_seq)
    require(voucher is not None, 'SETTLEMENT_MISSING', coupling_seq=coupling_seq)
    teams, _ = roster_maps(roster)
    require(data['team'] in teams, 'UNKNOWN_TEAM', team=data['team'])

    if 'request_id' in data:
        exit_record = resolve_refusal(ledger, scene, facts, data['request_id'])
    else:
        exit_record = exit_index(facts).get(data['batch_seq'])
        require(exit_record is not None, 'EXIT_NOT_BOOKED', batch_seq=data['batch_seq'])
    require(data['count'] <= exit_record['count'], 'SUPPLEMENT_EXCEEDS_EXIT',
            count=data['count'], exit_count=exit_record['count'])

    constraints = {}
    for record in supplements_for(ledger, scene, coupling_seq):
        constraints.setdefault(record['exit_seq'], {})
        constraints[record['exit_seq']].setdefault(record['team'], 0)
        constraints[record['exit_seq']][record['team']] += record['count']
    constraints.setdefault(exit_record['seq'], {})
    constraints[exit_record['seq']].setdefault(data['team'], 0)
    constraints[exit_record['seq']][data['team']] += data['count']

    outcome = solve(facts, roster, constraints)
    if not outcome['feasible']:
        fail('ATTRIBUTION_CONFLICT', coupling_seq=coupling_seq, constraints=constraints)

    # 补单后对全部出口重算：凡在所有剩余相容归属中都确定的班组名额即落户，
    # 其中原本挂在待落户份额上的席位记录为从原签单划出。
    carved = []
    for item in outcome['forced_per_exit']:
        already = any(share['exit_seq'] == item['exit_seq'] and share['team'] == item['team']
                      for share in voucher['settled'])
        if already:
            continue
        origin_pending = any(pending['exit_seq'] == item['exit_seq']
                             for pending in voucher['pending'])
        carved.append(dict(exit_seq=item['exit_seq'], team=item['team'], count=item['count'],
                           kind=item['kind'], voucher_seq=voucher['seq'],
                           origin='pending' if origin_pending else 'settled'))
    record = dict(coupling_seq=coupling_seq, request=data,
                  exit_seq=exit_record['seq'], team=data['team'], count=data['count'],
                  kind=exit_record['kind'], source=exit_record['source'],
                  ref_seq=exit_record['ref_seq'], carved=carved,
                  solutions=outcome['solutions'], seq=ops.seq)
    ops.put(SUPPLEMENT_TABLE, record, '')
    return record


def resolve_refusal(ledger, scene, facts, request_id):
    """把遭拒登机请求（只有回执、未推进场景）解析为待补出口。"""
    row = ledger.db.execute(
        'SELECT result FROM receipts WHERE scene=? AND request_id=?',
        (scene, request_id)).fetchone()
    require(row is not None, 'REQUEST_NOT_FOUND', request_id=request_id)
    receipt = json.loads(row[0])
    booked = exit_index(facts)
    require(receipt.get('seq') is None or receipt['seq'] not in booked,
            'REQUEST_ALREADY_BOOKED', request_id=request_id)
    fail('EXIT_NOT_BOOKED', request_id=request_id)


def account(ledger, scene, state, coupling_seq):
    facts = coupling_facts(ledger, scene, coupling_seq)
    roster = load_roster(ledger, scene, coupling_seq)
    voucher = load_voucher(ledger, scene, coupling_seq)
    supplements = supplements_for(ledger, scene, coupling_seq)
    view = dict(ok=True, scene_id=scene, coupling_seq=coupling_seq,
                scene_seats=scene_seats(facts),
                exits=facts['exits'], roster=roster, voucher=voucher,
                supplements=supplements, settled_shares=[], pending_shares=[],
                teams=[], team_accounts={})
    if roster is not None:
        view['teams'] = sorted({line['team'] for entry in roster['entries']
                                for line in entry['teams']})
    if voucher is None:
        return view
    for item in voucher['settled']:
        view['settled_shares'].append(dict(item, origin='voucher', voucher_seq=voucher['seq']))
    for pending in voucher['pending']:
        view['pending_shares'].append(dict(pending, voucher_seq=voucher['seq']))
    # 按出口汇总历次补单从待落户份额划出的席位，逐席核减而非整笔移除
    carved_by_exit = {}
    for record in supplements:
        for item in record['carved']:
            if item['origin'] != 'pending':
                continue
            view['settled_shares'].append(dict(
                exit_seq=item['exit_seq'], team=item['team'], count=item['count'],
                kind=item['kind'], origin='supplement', supplement_seq=record['seq'],
                voucher_seq=item['voucher_seq']))
            carved_by_exit[item['exit_seq']] = carved_by_exit.get(item['exit_seq'], 0) + item['count']
    remaining_pending = []
    for share in view['pending_shares']:
        left = share['count'] - carved_by_exit.get(share['exit_seq'], 0)
        if left > 0:
            reduced = dict(share)
            reduced['count'] = left
            remaining_pending.append(reduced)
    view['pending_shares'] = remaining_pending
    settled_total = {team: {BOARDING: 0, RETURN: 0} for team in view['teams']}
    for share in view['settled_shares']:
        settled_total[share['team']][share['kind']] += share['count']
    view['team_accounts'] = {
        team: dict(settled=settled_total[team],
                   can_write_off_independently=any(settled_total[team].values()))
        for team in view['teams']}
    view['effective_scene_seats'] = dict(voucher['scene_seats'])
    view['pending_seat_total'] = {
        BOARDING: sum(share['count'] for share in view['pending_shares']
                      if share['kind'] == BOARDING),
        RETURN: sum(share['count'] for share in view['pending_shares']
                    if share['kind'] == RETURN)}
    return view
