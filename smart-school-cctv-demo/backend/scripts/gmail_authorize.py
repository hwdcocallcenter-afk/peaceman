"""One-time: allow this app to SEND alert emails through the Gmail API (HTTPS), instead of SMTP.

Run from the backend folder with the app's Python:
    python scripts/gmail_authorize.py

Before running: put GMAIL_OAUTH_CLIENT_ID and GMAIL_OAUTH_CLIENT_SECRET (a Google Cloud "Desktop app" OAuth client) and
GMAIL_ADDRESS in the project .env. The script opens Google's own sign-in page in your browser; you sign in there (this script
never sees your Google password) and approve "Send email on your behalf". Google then hands a one-time code back to this
computer only (127.0.0.1), which is exchanged for a refresh token. The token is saved ENCRYPTED with the app's key in
backend/secrets/gmail_token.enc. Nothing secret is printed. No email is sent. Restart the app afterwards.
"""
import base64
import hashlib
import http.server
import secrets
import sys
import threading
import urllib.parse
import webbrowser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import gmail_api  # noqa: E402
from app.config import settings  # noqa: E402
from app.notify import mask_email  # noqa: E402


def main() -> int:
    if not gmail_api.client_configured():
        print("GMAIL_OAUTH_CLIENT_ID and GMAIL_OAUTH_CLIENT_SECRET are not set in .env. See the setup steps at the top of this file.")
        return 1
    state = secrets.token_urlsafe(24)
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    got: dict = {}
    done = threading.Event()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if "code" not in q and "error" not in q:
                self.send_response(404); self.end_headers(); return
            got.update({k: v[0] for k, v in q.items()})
            ok = "code" in got and got.get("state") == state
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(("<h2>Done - you can close this tab.</h2>" if ok else "<h2>Not authorised. Return to the terminal.</h2>").encode())
            done.set()

        def log_message(self, *a):  # the request line contains the one-time code: never print it
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    redirect = f"http://127.0.0.1:{server.server_address[1]}"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = gmail_api.authorise_url(redirect, state, challenge, settings.gmail_address or None)
    print("Opening Google's sign-in page in your browser. If it does not open, copy this address into the browser:\n")
    print(url, "\n")
    webbrowser.open(url)
    print("Waiting for you to approve (5 minutes)...")
    finished = done.wait(300)
    server.shutdown()
    if not finished:
        print("Timed out. Nothing was saved. Run the script again.")
        return 1
    if got.get("state") != state:
        print("The answer did not match this request (state mismatch). Nothing was saved.")
        return 1
    if "error" in got:
        print(f"Google reported: {got['error']}. Nothing was saved.")
        return 1
    try:
        refresh, account = gmail_api.exchange_code(got["code"], redirect, verifier)
    except gmail_api.ApiAuthError as e:
        print(f"Google did not grant sending permission ({e}). Nothing was saved.")
        return 1
    gmail_api.save_authorisation(refresh, account)
    print(f"Saved (encrypted) to {settings.gmail_token_file}. Authorised account: {mask_email(account) or 'unknown'}.")
    if account and settings.gmail_address and account.lower() != settings.gmail_address.lower():
        print(f"NOTE: GMAIL_ADDRESS in .env is {mask_email(settings.gmail_address)}, but you approved {mask_email(account)}. "
              "Gmail sends from the approved account. Set GMAIL_ADDRESS to that account, or run this again with the right one.")
    try:
        gmail_api.probe()
        print("Check: Google accepted the saved authorisation. No email was sent. Restart the app to use it.")
    except Exception as e:  # noqa: BLE001
        print(f"Saved, but the check failed ({type(e).__name__}: {e}). Restart the app and look at Notifications > Email.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
