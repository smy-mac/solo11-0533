import json
import re
from fractions import Fraction as F


def content_key(obj):
    """规范化观测内容：忽略 observation 序号与存储层 seq，按键排序生成稳定标识。"""
    return json.dumps({k: v for k, v in obj.items() if k not in ('observation', 'seq')},
                      ensure_ascii=False, sort_keys=True, separators=(',', ':'))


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


def candidate_list(value, item_spec, limit):
    require(type(value) is list and 1 <= len(value) <= limit, f'expected list of 1..{limit} candidates')
    items = [item_spec(x) for x in value]
    require(len({content_key(x) for x in items}) == len(items), 'duplicate candidate content')
    return items


def witness_pairs(value):
    require(type(value) is list, 'witnesses must be a list')
    pairs = []
    seen = set()
    for entry in value:
        fields(entry, ('survey', 'sample'))
        pair = (survey(entry['survey']), sample(entry['sample']))
        key = tuple(content_key(x) for x in pair)
        require(key not in seen, 'duplicate witnessed pair')
        seen.add(key)
        pairs.append(dict(survey=pair[0], sample=pair[1]))
    return pairs


def inspect_payload(obj):
    scoped = {'maps', 'samples', 'witnesses'}
    legacy = {'survey_seq', 'sample_seq'}
    require(type(obj) is dict and not (scoped & obj.keys() and legacy & obj.keys()),
            'mixed inspect payload')
    if scoped & obj.keys():
        fields(obj, ('generation', 'pose_seq', 'maps', 'samples', 'witnesses', 'drive', 'terminal'))
        maps = candidate_list(obj['maps'], survey, 8)
        samples = candidate_list(obj['samples'], sample, 8)
        witnesses = witness_pairs(obj['witnesses'])
        require(witnesses, 'witnesses must not be empty')
        map_keys = {content_key(x) for x in maps}
        sample_keys = {content_key(x) for x in samples}
        for entry in witnesses:
            require(content_key(entry['survey']) in map_keys
                    and content_key(entry['sample']) in sample_keys, 'witness outside candidates')
        return dict(generation=integer(obj['generation']), pose_seq=integer(obj['pose_seq']),
                    maps=maps, samples=samples, witnesses=witnesses,
                    drive=boolean(obj['drive']), terminal=boolean(obj['terminal']))
    return normalize(obj, dict(generation=integer, pose_seq=integer, survey_seq=integer,
                               sample_seq=integer, drive=boolean, terminal=boolean))


SPECS = {
    'load-seed': seed, 'geometry move': pose, 'geometry survey': survey,
    'support sample': lambda obj: normalize(obj, dict(ground=sample, pose=pose,
                                                                        people=lambda x: integer(x, 0, 4)))
    if isinstance(obj, dict) and 'ground' in obj else sample(obj), 'dock observe': door, 'dock bench-pose': pose,
    'dock bench-support': sample,
    'dock fault': lambda obj: normalize(obj, dict(reason=text)),
    'dock flow': lambda obj: normalize(obj, dict(kind=text, count=lambda x: integer(x, 1, 4))),
    'dock inspect': inspect_payload,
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
