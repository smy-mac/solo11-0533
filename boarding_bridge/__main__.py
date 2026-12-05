import argparse
import sqlite3

from .audit import audit
from .demo import demo
from .input import Invalid, integer, read, text
from .ledger import Ledger, encode

GROUPS = {'geometry': ('show', 'assess', 'move', 'survey'),
          'support': ('show', 'assess', 'sample'),
          'dock': ('show', 'observe', 'couple', 'release', 'flow', 'fault', 'evacuate',
                   'inspect', 'reset', 'bench-pose', 'bench-support'),
          'reconcile': ('show', 'account', 'roster', 'settle', 'supplement')}


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, encode(dict(ok=False, reasons=['ARGUMENT'], error=message))+'\n')


def parser():
    root = Parser(description='桥口对位簿', allow_abbrev=False)
    root.add_argument('--db', required=True)
    commands = root.add_subparsers(dest='command', required=True)
    for command in ('init', 'demo', 'load-seed', 'show', 'audit', *GROUPS):
        sub = commands.add_parser(command, allow_abbrev=False)
        if command in GROUPS:
            actions = sub.add_subparsers(dest='action', required=True)
            for action in GROUPS[command]:
                args = actions.add_parser(action, allow_abbrev=False)
                if action in ('show', 'assess', 'account'):
                    args.add_argument('--scene', required=True)
                if action == 'show':
                    args.add_argument('--at', type=int)
                elif action == 'assess':
                    args.add_argument('--input', required=command == 'geometry')
                elif action == 'account':
                    args.add_argument('--input', required=True)
                else:
                    args.add_argument('--input', required=True)
        elif command == 'load-seed':
            sub.add_argument('--input', required=True)
        elif command in ('show', 'audit'):
            sub.add_argument('--scene', required=True)
            if command == 'show':
                sub.add_argument('--at', type=int)
    return root


def main():
    args = parser().parse_args()
    command = args.command
    action = getattr(args, 'action', None)
    ledger = None
    try:
        ledger = Ledger(args.db)
        if command == 'init':
            ledger.initialize()
            output = dict(ok=True, schema=2)
        elif command == 'demo':
            ledger.initialize()
            output = demo(ledger)
        elif command == 'audit':
            output = audit(ledger, text(args.scene))
        elif command == 'show' or action == 'show':
            output = ledger.show(text(args.scene), args.at, command)
        elif action == 'assess':
            output = ledger.assess(command, text(args.scene), read(args.input) if args.input else {})
        elif action == 'account':
            query = read(args.input)
            output = ledger.reconcile_account(text(args.scene), integer(query['coupling_seq'], 1))
        else:
            output = ledger.write(' '.join((command, action)) if action else command, read(args.input))
        print(encode(output))
        return 0 if output['ok'] else 1
    except (ValueError, UnicodeError) as exc:
        code = str(exc) if isinstance(exc, Invalid) and str(exc).isupper() else 'INVALID_INPUT'
        print(encode(dict(ok=False, reasons=[code], error=str(exc))))
        return 2
    except (OSError, sqlite3.Error, RuntimeError) as exc:
        print(encode(dict(ok=False, reasons=['EXECUTION_ERROR'], error=str(exc))))
        return 3
    finally:
        if ledger is not None:
            ledger.close()


if __name__ == '__main__':
    raise SystemExit(main())
