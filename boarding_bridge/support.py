from fractions import Fraction as F
from .geometry import describe


def key(pose):
    return pose['direction'], str(describe(pose)['A'])


def assess(pose, people, sample, balance=None):
    a, b = F(pose['a']), F(pose['b'])
    length = a+b
    weight = 12+people
    mx = 6*(a/2)+6*(a+b/2)+people*length
    base = dict(key=key(pose), people=people, W=F(weight), Mx=mx)
    if sample is None:
        return dict(base, R0=None, R_plus=None, R_minus=None, total=None, My=None,
                    sample_seq=None, reasons=['SUPPORT_MISSING'])
    axle = mx/(length-1)
    # 重量与纵向力矩始终按桥上总人数计算；横向力矩的旅客项在具名站位启用时
    # 按正侧人数减负侧人数（balance）计算，未提供 balance 时沿用总人数旧口径。
    passenger_lateral = people if balance is None else balance
    my = weight*F(sample['t'])+passenger_lateral
    terminal, plus, minus = weight-axle, (axle+my)/2, (axle-my)/2
    reasons = []
    if not (sample['plus_contact'] and sample['minus_contact']):
        reasons.append('CONTACT')
    if min(plus, minus) <= 0 or terminal < 0:
        reasons.append('INSTABILITY')
    if max(plus, minus) > 7 or terminal > 16:
        reasons.append('OVERLOAD')
    return dict(base, R0=terminal, R_plus=plus, R_minus=minus, total=terminal+plus+minus,
                My=my, sample_seq=sample['seq'], reasons=reasons)
