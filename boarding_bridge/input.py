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


def team_entry(obj):
    return normalize(obj, dict(batch_seq=lambda x: integer(x, 1),
                               teams=lambda value: roster_teams(value)))


def roster_teams(value):
    require(type(value) is list and 0 < len(value) <= 4, 'teams must be a non-empty list')
    result = [normalize(item, dict(team=text, count=lambda x: integer(x, 1, 4))) for item in value]
    require(len({item['team'] for item in result}) == len(result), 'duplicate team in roster entry')
    return result


def roster_payload(obj):
    data = normalize(obj, dict(coupling_seq=lambda x: integer(x, 1),
                               entries=lambda value: roster_entries(value)))
    require(len({entry['batch_seq'] for entry in data['entries']}) == len(data['entries']),
            'duplicate entry batch in roster')
    return data


def roster_entries(value):
    require(type(value) is list and 0 < len(value) <= 4, 'entries must be a non-empty list')
    return [team_entry(item) for item in value]


def settle_payload(obj):
    return normalize(obj, dict(coupling_seq=lambda x: integer(x, 1)))


def supplement_payload(obj):
    has_batch = 'batch_seq' in obj
    has_request = 'request_id' in obj
    require(has_batch != has_request, 'provide exactly one of batch_seq or request_id')
    if has_batch:
        return normalize(obj, dict(coupling_seq=lambda x: integer(x, 1), team=text,
                                   count=lambda x: integer(x, 1, 4),
                                   batch_seq=lambda x: integer(x, 1)))
    return normalize(obj, dict(coupling_seq=lambda x: integer(x, 1), team=text,
                               count=lambda x: integer(x, 1, 4), request_id=text))


SPECS = {
    'load-seed': seed, 'geometry move': pose, 'geometry survey': survey,
    'support sample': lambda obj: normalize(obj, dict(ground=sample, pose=pose,
                                                                        people=lambda x: integer(x, 0, 4)))
    if isinstance(obj, dict) and 'ground' in obj else sample(obj), 'dock observe': door, 'dock bench-pose': pose,
    'dock bench-support': sample,
    'dock fault': lambda obj: normalize(obj, dict(reason=text)),
    'dock flow': lambda obj: normalize(obj, dict(kind=text, count=lambda x: integer(x, 1, 4))),
    'dock inspect': lambda obj: normalize(obj, dict(generation=integer, pose_seq=integer, survey_seq=integer,
                                                   sample_seq=integer, drive=boolean, terminal=boolean)),
    'reconcile roster': roster_payload, 'reconcile settle': settle_payload,
    'reconcile supplement': supplement_payload,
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
