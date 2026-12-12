"""
Save the trade-plans bot login (run it yourself on the server; never paste these in any chat).

  sudo -u bees python3 /home/bees/BinanceData/bin/plans_setup.py

Before running it:
  1. Supabase, SQL editor: run supabase/migrations/20261212000000_trade_plans.sql.
  2. Supabase, Authentication, Users, Add user: a new email (e.g. a plus-address of yours) and a long random password,
     "Auto confirm" on. This is the bot's own login, not yours.
  3. SQL editor: insert into public.plan_roles (user_id, role) values ('<your user id>', 'owner'), ('<bot user id>', 'bot');

This asks for the bot's email and password (hidden) and your user id, signs in as the bot to check that it is
registered as 'bot', and only then saves them to ~/BinanceData/.plans_bot (mode 600).
"""
import getpass
import json
import os
import re
import sys
import urllib.error

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import plans as P


def main():
    print(__doc__)
    email = input("Bot email: ").strip()
    pw = getpass.getpass("Bot password (hidden): ")
    owner = input("Your own user id (Authentication > Users, the uuid): ").strip().lower()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email) or len(pw) < 12 or not re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", owner):
        print("Email, password (12+ characters) or user id doesn't look right. Nothing was saved.")
        return 1
    url, key = P.auth_config()
    db = P.Supa(url, key, email, pw)
    try:
        db.login()
        role = P._post(f"{url}/rest/v1/rpc/plan_role", {}, {"apikey": key, "Authorization": f"Bearer {db.token}"})
    except urllib.error.HTTPError as e:
        print(f"Supabase refused ({e.code}). Check the email/password and that the migration ran. Nothing was saved.")
        return 1
    if role != "bot":
        print(f"This login is registered as {role!r}, not 'bot' (step 3 above). Nothing was saved.")
        return 1
    if owner == db.uid:
        print("That user id is the bot's own. Give your own user id. Nothing was saved.")
        return 1
    if os.path.islink(P.CRED):
        print("Refusing: the credentials path is a link.")
        return 1
    old = os.umask(0o077)
    try:
        fd = os.open(P.CRED, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump({"email": email, "password": pw, "owner": owner}, f)
        os.chmod(P.CRED, 0o600)
    finally:
        os.umask(old)
    print("Saved privately. The plans engine picks it up within a minute. Paper only.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
