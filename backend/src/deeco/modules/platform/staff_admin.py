"""Manage the staff allowed list until the admin page (US-17) exists (#19).

Runs against DATABASE_URL and the staff tenant (AUTH_STAFF_TENANT_ID, or --tenant). In
staging the database is reachable only inside the VNet, so run it in the worker container:

    az containerapp exec -g rg-office-space-mng-myw-stg -n ca-wrk-office-space-mng-myw-stg \
      --command "python -m deeco.modules.platform.staff_admin add an@dee-co.example 'An Nguyen'"

Commands: add EMAIL NAME [--role ROLE], deactivate EMAIL, activate EMAIL, list.
Output shows ids and emails only of the rows asked for.
"""

import argparse
import sys
import uuid

from sqlalchemy.orm import Session

from deeco.core.config import Settings
from deeco.core.database import build_engine
from deeco.core.exceptions import ConflictError, NotFoundError
from deeco.core.tenancy import set_tenant
from deeco.modules.platform import service


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m deeco.modules.platform.staff_admin")
    parser.add_argument("--tenant", type=uuid.UUID, help="Tenant id (default: the staff tenant)")
    commands = parser.add_subparsers(dest="command", required=True)
    add = commands.add_parser("add", help="Allow a staff user to sign in")
    add.add_argument("email")
    add.add_argument("name")
    add.add_argument("--role", default="staff")
    for name in ("deactivate", "activate"):
        commands.add_parser(name).add_argument("email")
    commands.add_parser("list")
    args = parser.parse_args(argv)

    settings = Settings()
    tenant_id = args.tenant or settings.auth_staff_tenant_id
    if tenant_id is None:
        print("No tenant: set AUTH_STAFF_TENANT_ID or pass --tenant.", file=sys.stderr)
        return 2

    engine = build_engine(settings.database_url)
    try:
        with Session(engine) as session:
            set_tenant(session, tenant_id)
            if args.command == "add":
                user = service.add_staff_user(
                    session, tenant_id, args.email, args.name, args.role, created_by="staff_admin"
                )
                print(f"added {user.id} {user.email} ({user.role})")
            elif args.command in ("deactivate", "activate"):
                active = args.command == "activate"
                service.set_staff_user_active(session, tenant_id, args.email, active)
                print(f"{args.command}d {args.email.strip().lower()}")
            else:
                for user, active in service.list_staff_users(session, tenant_id):
                    state = "active" if active else "inactive"
                    print(f"{user.id} {user.email} {user.role} {state}")
    except (ConflictError, NotFoundError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    finally:
        engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
