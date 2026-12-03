import json
from .input import require
from .ledger import Ledger, TABLES, encode


def audit(source, scene):
    def compare():
        version, state = source.scene(scene)
        require(state is not None, 'SCENE_MISSING')
        replay = Ledger(':memory:')
        try:
            replay.initialize()
            events = list(source.db.execute('SELECT seq,command,request FROM events WHERE scene=? ORDER BY seq', (scene,)))
            for index, (seq, command, raw) in enumerate(events, 1):
                if seq != index:
                    return dict(ok=False, entity='events', seq=index)
                try:
                    result = replay.write(command, json.loads(raw))
                    if not result['ok'] or result['seq'] != seq:
                        return dict(ok=False, entity='events', seq=seq, replay=result)
                except (ValueError, KeyError) as exc:
                    return dict(ok=False, entity='events', seq=seq, error=str(exc))
                for table in TABLES:
                    sql = f'SELECT item,data FROM {table} WHERE scene=? AND seq=? ORDER BY item'
                    left, right = (list(ledger.db.execute(sql, (scene, seq))) for ledger in (source, replay))
                    if left != right:
                        return dict(ok=False, entity=table, seq=seq, stored=left, rebuilt=right)
            rebuilt_version, rebuilt = replay.scene(scene)
            if version != rebuilt_version or encode(state) != encode(rebuilt):
                return dict(ok=False, entity='scenes', seq=version)
            return dict(ok=True, scene_id=scene, through=version, events=len(events), entities=list(TABLES))
        finally:
            replay.close()
    return source.transaction(compare)
