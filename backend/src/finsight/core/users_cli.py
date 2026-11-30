"""Manage FinSight user accounts (run on the server; passwords are typed, never passed as arguments).

    finsight-users create you@example.com --role admin     # prompts for the password twice
    finsight-users list
    finsight-users set-password you@example.com
    finsight-users disable someone@example.com             # also ends their sessions
    finsight-users enable someone@example.com
"""

from __future__ import annotations

import argparse
import getpass
import sys

from sqlalchemy import delete, select


def _ask_password() -> str:
    from finsight.core.security import check_password_policy

    pw = getpass.getpass("New password (min 12 characters): ")
    check_password_policy(pw)
    if getpass.getpass("Repeat password: ") != pw:
        raise ValueError("passwords do not match")
    return pw


def main(argv: list[str] | None = None) -> int:
    from finsight.core.security import hash_password
    from finsight.db.models import User, UserSession
    from finsight.db.session import make_engine, make_session_factory

    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create")
    c.add_argument("email")
    c.add_argument("--role", choices=["admin", "viewer"], default="viewer")
    sub.add_parser("list")
    for name in ("set-password", "disable", "enable"):
        sub.add_parser(name).add_argument("email")
    args = p.parse_args(argv)
    factory = make_session_factory(make_engine())
    try:
        with factory.begin() as s:
            if args.cmd == "list":
                for u in s.scalars(select(User).order_by(User.id)).all():
                    print(f"{u.email:<40} {u.role:<7} {'active' if u.is_active else 'disabled':<9} "
                          f"last sign-in {u.last_login_at or 'never'}")
                return 0
            email = args.email.strip().lower()
            user = s.scalar(select(User).where(User.email == email))
            if args.cmd == "create":
                if user:
                    raise ValueError(f"{email} already exists")
                s.add(User(email=email, password_hash=hash_password(_ask_password()), role=args.role, is_active=True))
                print(f"created {args.role} {email}")
            elif user is None:
                raise ValueError(f"no user {email}")
            elif args.cmd == "set-password":
                user.password_hash = hash_password(_ask_password())
                s.execute(delete(UserSession).where(UserSession.user_id == user.id))
                print(f"password changed for {email}; existing sessions ended")
            else:
                user.is_active = args.cmd == "enable"
                user.approved = True  # enabling also approves a waiting account; disabling refuses it
                if not user.is_active:
                    s.execute(delete(UserSession).where(UserSession.user_id == user.id))
                print(f"{args.cmd}d {email}")
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
