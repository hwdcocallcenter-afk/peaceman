"""Check the incident-SMS configuration WITHOUT sending anything and without touching the network.

    python scripts/check_incident_sms.py

Prints the requested mode, the mode that is actually in effect (live_test / live fall back to dry_run unless every requirement is met), and what is missing. It names
variables, never values, and shows an approved test number only masked. It does not open the database, read any credential value, or send a message.
"""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main(environ=None, out=None) -> int:
    from app import smsprovider as sp
    from app.config import settings
    out = out or sys.stdout
    rep = sp.evaluate(settings, environ if environ is not None else os.environ)
    print("Incident SMS configuration (checked offline; nothing is sent)", file=out)
    print(f"  requested mode : {rep.requested}", file=out)
    print(f"  effective mode : {rep.effective}", file=out)
    print(f"  provider       : {rep.provider or '(none)'}", file=out)
    if rep.test_number:
        print(f"  test number    : {rep.test_number}", file=out)
    print(f"  real sending   : {'possible (still held back by the runtime switch, which starts paused, and by officer consent)' if rep.can_send_real else 'NOT possible'}", file=out)
    if rep.credentials is not None:
        c = rep.credentials
        print(f"  credentials    : {'stored and readable by this account' if c.get('ok') else 'NOT ready'} (fields present: {', '.join(c.get('fields') or []) or 'none'}; created {c.get('created_at') or '-'} by {c.get('created_by') or '-'})", file=out)
        print(f"  credential dir : {c.get('folder')}", file=out)
    for p in rep.problems:
        print(f"  problem        : {p}", file=out)
    for u in rep.unverified:
        print(f"  UNVERIFIED     : {u}", file=out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
