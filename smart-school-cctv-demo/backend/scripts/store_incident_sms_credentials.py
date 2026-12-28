"""Initialise, check, rotate or remove the protected Hormuud credential store. RUN BY THE DEPLOYMENT TEAM, AS THE WINDOWS ACCOUNT THAT WILL RUN THE SERVER.

    python scripts/store_incident_sms_credentials.py init   --expect-account "DOMAIN\\service-account"
    python scripts/store_incident_sms_credentials.py status
    python scripts/store_incident_sms_credentials.py rotate --expect-account "DOMAIN\\service-account"
    python scripts/store_incident_sms_credentials.py remove --expect-account "DOMAIN\\service-account"

Windows DPAPI binds the stored secret to the account that runs this script: the server must later run as that same account. Nothing is ever taken from the command line or from
environment variables (those leak into shell history and process lists): values are typed at prompts without echo. Nothing is printed except presence and masked confirmations.
No value is sent anywhere; this script never contacts Hormuud. See docs/HORMUUD_CREDENTIAL_STORE.md.
"""
import argparse
import getpass
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def _ask_hidden(prompt):
    return getpass.getpass(prompt)


def _ask(prompt):
    return input(prompt)


def _real_console() -> bool:
    """True only for a genuine interactive console. (On Windows isatty() is also true for the NUL device, which would let a script feed the prompts.)"""
    try:
        if not sys.stdin.isatty():
            return False
        if sys.platform == "win32":
            import ctypes
            from ctypes import wintypes
            k = ctypes.WinDLL("kernel32", use_last_error=True)
            k.GetStdHandle.restype = wintypes.HANDLE
            mode = wintypes.DWORD()
            return bool(k.GetConsoleMode(k.GetStdHandle(-10), ctypes.byref(mode)))
        return True
    except Exception:
        return False


def main(argv=None, out=None, hidden=None, visible=None, is_tty=None) -> int:
    from app import smscredentials as sc
    from app import smsprovider as sp
    out = out or sys.stdout
    hidden, visible = hidden or _ask_hidden, visible or _ask
    p = argparse.ArgumentParser(prog="store_incident_sms_credentials", description="Protected Hormuud credential store (Windows DPAPI)")
    p.add_argument("command", choices=("init", "status", "rotate", "remove"))
    p.add_argument("--dir", help="a non-synchronised folder for the store (default: the running account's own local application-data folder)")
    p.add_argument("--expect-account", help="refuse to continue unless this is the Windows account running the script (use the final service account)")
    a = p.parse_args(argv)

    def say(text=""):
        print(text, file=out)

    me = sc.account_name()
    d = sc.store_dir(a.dir)
    say(f"Windows account running this script : {me}")
    say(f"Credential folder                   : {d}")
    if a.command == "status":
        st = sc.status(a.dir)
        say(f"Store present: {st.present}   ready for use by this account: {st.ok}")
        if st.present:
            say(f"Created {st.created_at or '-'} by {st.created_by or '-'}; fields present: {', '.join(st.fields) or 'none'}")
        for problem in st.problems:
            say(f"  problem: {problem}")
        return 0 if st.ok else 1
    tty = _real_console() if is_tty is None else is_tty
    if not tty:
        say("Refused: this script needs an interactive terminal (values are typed at hidden prompts, never piped or passed as arguments).")
        return 2
    if not a.expect_account:
        say("Refused: give --expect-account with the Windows account that will RUN THE SERVER. The secret can only be read by that account, so this must be it.")
        return 2
    if a.expect_account.strip().lower() != me.lower():
        say(f"Refused: this script is running as '{me}', not as '{a.expect_account}'. Start it as the service account (for example: runas /user:{a.expect_account} powershell).")
        return 2
    problems = sc.location_problems(d)
    if problems:
        say("Refused: " + problems[0] + ". Choose a folder on a local, non-synchronised drive.")
        return 2
    if a.command == "remove":
        if visible("Type REMOVE to overwrite and delete the stored credentials: ").strip() != "REMOVE":
            say("Cancelled.")
            return 1
        say("Removed." if sc.remove(a.dir) else "There was nothing to remove.")
        say("Now rotate the API password in the Hormuud portal, so that whatever was stored no longer works.")
        return 0
    rotate = a.command == "rotate"
    if rotate:
        if visible("Type ROTATE to replace the stored credentials with new ones: ").strip() != "ROTATE":
            say("Cancelled.")
            return 1
    elif sc.store_file(a.dir).exists():
        say("A store already exists here. Use 'rotate' to replace it, or 'remove' first.")
        return 1
    say("Type the values at the prompts. Secrets are not shown while you type. Nothing is sent anywhere.")
    auth = visible("Authentication method your Hormuud account uses (bearer or basic): ").strip().lower()
    username = hidden("API username (hidden): ")
    password = hidden("API password (hidden): ")
    if hidden("Type the API password again (hidden): ") != password:
        say("The two passwords differ. Nothing was stored.")
        return 1
    sender = visible("Approved sender ID (as approved in the Hormuud portal): ").strip()
    number = hidden("Approved TEST phone number for the controlled live test, international form, or leave empty (hidden): ").strip()
    values = {"INCIDENT_SMS_HORMUUD_AUTH": auth, "INCIDENT_SMS_HORMUUD_USERNAME": username, "INCIDENT_SMS_HORMUUD_PASSWORD": password, "INCIDENT_SMS_HORMUUD_SENDER_ID": sender}
    if number:
        values["INCIDENT_SMS_TEST_NUMBER"] = number
    problems = sc.validate_values(values)
    if problems:
        say("Nothing was stored:")
        for pr in problems:
            say(f"  - {pr}")
        return 1
    if number:
        say(f"Test number accepted as {sp.mask_number(number)}.")
    try:
        st = sc.save(values, a.dir, rotate=rotate)
    except sc.CredentialError as e:
        say(f"Nothing was changed: {e}")
        return 1
    finally:
        values.clear()
        username = password = number = ""
    say(("Rotated." if rotate else "Stored.") + f" Ready for use by {me}: {st.ok}. Fields present: {', '.join(st.fields)}.")
    for pr in st.problems:
        say(f"  problem: {pr}")
    say("Check it with:  python scripts/check_incident_sms.py     (it prints presence only, never a value)")
    return 0 if st.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
