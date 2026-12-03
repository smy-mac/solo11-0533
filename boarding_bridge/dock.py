from fractions import Fraction as F
from .geometry import describe, axes


def alignment(pose, door):
    if door is None:
        return dict(D=None, g=None, d=None, h=None, c=None, door_seq=None, reasons=['DOOR_MISSING'])
    u, v = axes(pose)
    point = [F(p)+F(q) for p, q in zip(door['P'], door['q'])]
    delta = [d-e for d, e in zip(point, describe(pose)['E'])]
    g, d = (sum(x*y for x, y in zip(delta, axis)) for axis in (u, v))
    h = F(door['H'])-F(pose['z2'])
    c = 1-g
    checks = [(door['open'], 'DOOR_CLOSED'), (door['direction'] == pose['direction'], 'DIRECTION'),
              (abs(d) <= F(1, 4), 'LATERAL'), (abs(h) <= F(1, 10), 'HEIGHT'),
              (c >= F(1, 4), 'GAP'), (c <= F(3, 4), 'COMPRESSION')]
    return dict(D=point, g=g, d=d, h=h, c=c, door_seq=door['seq'],
                reasons=[reason for ok, reason in checks if not ok])
