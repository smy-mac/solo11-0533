from copy import deepcopy

POSE = dict(a='3', b='2', z1='3/10', z2='3/5', direction=0)
DOOR = dict(observation=1, model='棱雀 Q6', P=['6', '0'], q=['1/2', '0'], H='3/5', direction=0, open=True)


def ground(axle, t='0', observation=1, direction=0):
    return dict(A=axle, t=t, observation=observation, direction=direction, plus_contact=True, minus_contact=True)


def survey(observation=1, rectangles=None):
    return dict(observation=observation, rectangles=rectangles or [])


def joint():
    return deepcopy(dict(mode='joint', pose=POSE, door=DOOR, survey=survey(), samples=[ground('4'), ground('5')]))


def demo(ledger):
    histories = {}
    target = dict(POSE, b='3')

    def start(name, seed):
        scene = 'demo-'+name
        results = histories[name] = {}
        version = 0

        def run(label, command, data=None, reason=None):
            nonlocal version
            req = dict(scene_id=scene, request_id=label, expected_version=version, payload={} if data is None else data)
            result = ledger.write(command, req)
            if reason is None:
                if not result['ok']:
                    raise RuntimeError(f'{scene}/{label}: {result}')
                version = result['version']
            elif result['ok'] or reason not in result['reasons']:
                raise RuntimeError(f'{scene}/{label}: expected {reason}, got {result}')
            results[label] = result
            return req, result
        run('seed', 'load-seed', seed)
        return run

    seed = joint()
    seed['survey'] = survey(rectangles=[dict(id='edge', bounds=['11/2', '23/4', '1/4', '1/2'])])
    run = start('obstacle', seed)
    run('blocked', 'geometry move', target, 'OBSTACLE')
    run('gap', 'dock couple', reason='GAP')
    run('resurvey', 'geometry survey', survey(2))
    run('approach', 'geometry move', target)
    run('couple', 'dock couple')

    seed = joint()
    seed['samples'][1] = ground('5', '1')
    run = start('support', seed)
    run('blocked', 'geometry move', target, 'INSTABILITY')
    run('late', 'support sample', ground('5'), 'LATE_OBSERVATION')
    run('resample', 'support sample', ground('5', '1/10', 2))
    run('approach', 'geometry move', target)
    run('couple', 'dock couple')
    run('enter', 'dock flow', dict(kind='ENTER_TERMINAL', count=2))
    run('overload', 'dock flow', dict(kind='ENTER_TERMINAL', count=1), 'OVERLOAD')

    run = start('normal', joint())
    run('approach', 'geometry move', target)
    run('couple', 'dock couple')
    run('enter', 'dock flow', dict(kind='ENTER_TERMINAL', count=2))
    run('occupied', 'geometry move', POSE, 'OCCUPIED')
    run('exit', 'dock flow', dict(kind='EXIT_AIRCRAFT', count=2))
    run('release', 'dock release')
    run('retreat', 'geometry move', POSE)

    run = start('freeze', joint())
    _, approach = run('approach', 'geometry move', target)
    run('couple', 'dock couple')
    run('enter', 'dock flow', dict(kind='ENTER_TERMINAL', count=2))
    run('door', 'dock observe', dict(DOOR, H='9/10', observation=2))
    run('fault', 'dock fault', dict(reason='DRIVE'))
    run('ordinary', 'dock flow', dict(kind='EXIT_AIRCRAFT', count=1), 'NOT_COUPLED')
    run('occupied-reset', 'dock reset', reason='OCCUPIED')
    run('occupied-move', 'geometry move', POSE, 'OCCUPIED')
    repair = dict(generation=2, pose_seq=approach['seq'], survey_seq=1, sample_seq=1, drive=True, terminal=True)
    run('stale', 'dock inspect', dict(repair, generation=1), 'STALE_GENERATION')
    req, receipt = run('evac-1', 'dock evacuate')
    if ledger.write('dock evacuate', req) != receipt:
        raise RuntimeError('evacuation replay mismatch')
    run('evac-2', 'dock evacuate')
    run('unverified', 'dock reset', reason='REPAIR_REQUIRED')
    run('repair', 'dock inspect', repair)
    run('reset', 'dock reset')
    run('height', 'dock couple', reason='HEIGHT')
    run('level', 'geometry move', dict(target, z2='9/10'))
    run('recouple', 'dock couple')
    return dict(ok=True, cases=histories)
