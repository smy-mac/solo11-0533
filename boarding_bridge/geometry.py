from fractions import Fraction as F

DIRECTIONS = ((1, 0), (0, 1), (-1, 0), (0, -1))


def axes(pose):
    x, y = DIRECTIONS[pose['direction']]
    return (x, y), (-y, x)


def describe(pose):
    a, b, z1, z2 = (F(pose[k]) for k in ('a', 'b', 'z1', 'z2'))
    u, _ = axes(pose)
    return dict(pose, L=a+b, A=a+b-1, J=[a*i for i in u],
                E=[(a+b)*i for i in u], slopes=[z1/a, (z2-z1)/b])


def slope(pose, emergency=False):
    values = describe(pose)['slopes']
    limit = F(1, 4 if emergency else 5)
    bad = [i for i, value in enumerate(values, 1) if abs(value) > limit]
    return dict(slopes=values, limit=limit, segments=bad, reasons=['SLOPE'] if bad else [])


def footprint(pose):
    _, v = axes(pose)
    return [value for end, w in zip(describe(pose)['E'], v)
            for value in (min(0, end)-F(abs(w), 4), max(0, end)+F(abs(w), 4))]


def clearance(pose, survey, start=None):
    box = footprint(pose)
    if start and start['direction'] != pose['direction']:
        side = max(describe(p)['L'] for p in (start, pose))+F(1, 4)
        box = [-side, side, -side, side]
    elif start:
        old = footprint(start)
        box = [op(a, b) for op, a, b in zip((min, max, min, max), old, box)]
    hits = [] if survey is None else [r['id'] for r in survey['rectangles']
            if all(box[i] <= F(r['bounds'][i+1]) and F(r['bounds'][i]) <= box[i+1] for i in (0, 2))]
    return dict(envelope=box, conflicts=hits, survey_seq=None if survey is None else survey['seq'],
                reasons=['MAP_MISSING'] if survey is None else ['OBSTACLE'] if hits else [])


def assess(start, target, survey):
    changes = [abs(F(start[k])-F(target[k])) for k in ('a', 'b', 'z1', 'z2')]
    turn = (target['direction']-start['direction']) % 4
    reasons = []
    if turn and (turn == 2 or any(changes)):
        reasons.append('TURN_STEP')
    if not turn:
        if not any(changes):
            reasons.append('NO_MOTION')
        if any(x > m for x, m in zip(changes, (1, 1, F(3, 10), F(3, 10)))):
            reasons.append('TRAVEL')
    grade, swept = slope(target), clearance(target, survey, start)
    return dict(target=describe(target), grade=grade, swept=swept,
                reasons=reasons+grade['reasons']+swept['reasons'])
