import json
import re
from fractions import Fraction as F


class Invalid(ValueError):
    pass


def require(ok, message):
    if not ok:
        raise Invalid(message)


def fields(obj, required, optional=()):
    require(type(obj) is dict and set(required) <= obj.keys() <= set(required)|set(optional),
            f'fields expected {required}, optional {optional}')


def integer(value, lo=0, hi=2**63-1):
    require(type(value) is int and lo <= value <= hi, 'integer out of range')
    return value


def quantity(value, lo, hi, grid=1):
    require(isinstance(value, str) and len(value) <= 40 and
            re.fullmatch(r'[+-]?[0-9]+(?:\.[0-9]+|/[0-9]+)?', value), 'invalid quantity')
    try:
        number = F(value)
    except (ValueError, ZeroDivisionError) as exc:
        raise Invalid('invalid quantity') from exc
    if '/' in value:
        n, d = map(int, value.split('/'))
    elif '.' in value:
        whole, decimal = value.split('.')
        n, d = int(whole+decimal), 10**len(decimal)
    else:
        n, d = int(value), 1
    require(abs(n) <= 1000000 and 0 < d <= 1000000 and lo <= number <= hi and
            (grid == 1 or (number*grid).denominator == 1), 'quantity out of range or off grid')
    return str(number)


def text(value):
    require(type(value) is str and 0 < len(value) <= 128 and value.strip() == value and
            all(c.isprintable() for c in value), 'invalid identifier or label')
    return value


def boolean(value):
    require(type(value) is bool, 'expected boolean')
    return value


def vector(value, functions):
    require(type(value) is list and len(value) == len(functions), 'invalid vector')
    return [fn(x) for fn, x in zip(functions, value)]


def normalize(obj, spec, optional=()):
    fields(obj, spec.keys()-set(optional), optional)
    return {k: spec[k](v) for k, v in obj.items()}


def pose(obj):
    return normalize(obj, dict(a=lambda x: quantity(x, 2, 4, 2), b=lambda x: quantity(x, 2, 4, 2),
                               z1=lambda x: quantity(x, 0, 2, 20), z2=lambda x: quantity(x, 0, 2, 20),
                               direction=lambda x: integer(x, 0, 3)))


def coord(x):
    return quantity(x, -20, 20)


def survey(obj):
    fields(obj, ('observation', 'rectangles'))
    require(type(obj['rectangles']) is list, 'rectangles must be a list')
    rects = []
    ids = set()
    for rectangle in obj['rectangles']:
        fields(rectangle, ('id', 'bounds'))
        name = text(rectangle['id'])
        bounds = vector(rectangle['bounds'], [coord]*4)
        require(name not in ids and all(F(bounds[i]) < F(bounds[i+1]) for i in (0, 2)), 'invalid rectangle')
        rects.append(dict(id=name, bounds=bounds))
        ids.add(name)
    return dict(observation=integer(obj['observation'], 1), rectangles=rects)


def sample(obj):
    return normalize(obj, dict(observation=lambda x: integer(x, 1), direction=lambda x: integer(x, 0, 3),
                               A=lambda x: quantity(x, 3, 7, 2), t=lambda x: quantity(x, -2, 2),
                               plus_contact=boolean, minus_contact=boolean))


def door(obj):
    return normalize(obj, dict(observation=lambda x: integer(x, 1), model=text,
                               P=lambda x: vector(x, [coord]*2), q=lambda x: vector(x, [coord]*2),
                               H=lambda x: quantity(x, 0, 2), direction=lambda x: integer(x, 0, 3), open=boolean))


def samples(value):
    require(type(value) is list, 'samples must be a list')
    result = [sample(x) for x in value]
    require(len({(s['direction'], s['A']) for s in result}) == len(result), 'duplicate wheel position')
    return result


def side(value):
    require(value in ('+', '-'), 'side must be + or -')
    return value


LANE_ACTIONS = ('ENTER_TERMINAL', 'SWITCH_SIDE', 'EXIT_TERMINAL')
LANE_POLICIES = ('PREFER', 'FALLBACK')


def lane_item(obj):
    fields(obj, ('passenger', 'action'), ('ref', 'sides'))
    passenger = text(obj['passenger'])
    action = text(obj['action'])
    require(action in LANE_ACTIONS, 'invalid lane action')
    ref = text(obj['ref']) if 'ref' in obj else None
    raw_sides = obj.get('sides', [])
    require(type(raw_sides) is list and len(raw_sides) <= 2, 'sides must be a list of at most two sides')
    sides = [side(x) for x in raw_sides]
    require(len(set(sides)) == len(sides), 'duplicate side')
    if action in ('ENTER_TERMINAL', 'SWITCH_SIDE'):
        require(len(sides) >= 1, 'entry and switch require allowed sides')
    if action == 'SWITCH_SIDE':
        require(len(sides) == 1, 'switch targets exactly one side')
    return dict(ref=ref, passenger=passenger, action=action, sides=sides)


def lane_dispatch(obj):
    fields(obj, ('items',), ('policy',))
    require(type(obj['items']) is list and 1 <= len(obj['items']) <= 8, 'items must be a non-empty list')
    items = [lane_item(x) for x in obj['items']]
    policy = obj.get('policy', 'PREFER')
    require(type(policy) is str and policy in LANE_POLICIES, 'invalid lane policy')
    return dict(items=items, policy=policy)


def lane_report(obj):
    def outcome(value):
        require(type(value) is str and value in ('EXECUTED', 'NOT_EXECUTED'), 'invalid report outcome')
        return value
    return normalize(obj, dict(slip=text, request=text, result=outcome, witness=boolean, note=text),
                     optional=('slip', 'request', 'witness', 'note'))


def evacuate_payload(obj):
    return normalize(obj, dict(passenger=text, witness=boolean, note=text),
                     optional=('passenger', 'witness', 'note'))


def seed(value):
    modes = {'joint': ('pose', 'survey', 'samples', 'door'), 'geometry': ('pose', 'survey'),
             'support': ('samples',), 'dock': ('pose', 'survey', 'samples', 'door')}
    require(type(value) is dict and type(value.get('mode')) is str and value['mode'] in modes, 'invalid mode')
    mode = value['mode']
    required = {'joint': ('pose', 'survey', 'samples', 'door'), 'geometry': ('pose', 'survey'),
                'support': (), 'dock': ('pose', 'survey')}[mode]
    fields(value, ('mode', *required), set(modes[mode])-set(required))
    return {key: {'mode': text, 'pose': pose, 'survey': survey, 'samples': samples, 'door': door}[key](val)
            for key, val in value.items()}


SPECS = {
    'load-seed': seed, 'geometry move': pose, 'geometry survey': survey,
    'support sample': lambda obj: normalize(obj, dict(ground=sample, pose=pose,
                                                                        people=lambda x: integer(x, 0, 4)))
    if isinstance(obj, dict) and 'ground' in obj else sample(obj), 'dock observe': door, 'dock bench-pose': pose,
    'dock bench-support': sample,
    'dock fault': lambda obj: normalize(obj, dict(reason=text)),
    'dock flow': lambda obj: normalize(obj, dict(kind=text, count=lambda x: integer(x, 1, 4))),
    'dock evacuate': evacuate_payload,
    'dock lane-dispatch': lane_dispatch,
    'dock lane-submit': lane_dispatch,
    'dock lane-issue': lane_dispatch,
    'dock lane': lane_dispatch,
    'dock lane-report': lane_report,
    'dock lane-confirm': lane_report,
    'dock lane-reply': lane_report,
    'dock report': lane_report,
    'dock confirm': lane_report,
    'dock inspect': lambda obj: normalize(obj, dict(generation=integer, pose_seq=integer, survey_seq=integer,
                                                   sample_seq=integer, drive=boolean, terminal=boolean)),
}


def request(command, obj):
    result = normalize(obj, dict(scene_id=text, request_id=text, expected_version=integer,
                                 payload=SPECS.get(command, lambda x: normalize(x, {}))))
    if command == 'dock flow':
        require(result['payload']['kind'] in ('ENTER_TERMINAL', 'EXIT_AIRCRAFT', 'EXIT_TERMINAL'), 'invalid batch kind')
    return result


def read(path):
    def pairs(items):
        result = dict(items)
        require(len(result) == len(items), 'duplicate JSON key')
        return result
    with open(path, encoding='utf-8') as stream:
        return json.load(stream, object_pairs_hook=pairs)
