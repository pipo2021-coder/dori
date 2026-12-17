"""CLI de administración. Corre dentro del contenedor:
docker compose exec portal python -m dori_portal create-admin correo@ejemplo.com
"""

from __future__ import annotations

import argparse
import getpass
import sqlite3
import sys
import time

from dori_portal import audit, db, passwords, users
from dori_portal.config import ConfigError, load_settings


def _create_admin(conn, settings, email: str, ask, now: int) -> str:
    # La contraseña se tipea: nunca viaja por argumentos ni por el entorno.
    first = ask("Contraseña: ")
    if first != ask("Repetir contraseña: "):
        raise users.RuleError("Las contraseñas no coinciden.")
    error = passwords.policy_error(first, users.normalize_email(email), settings.password_min)
    if error:
        raise users.RuleError(error)
    users.create_user(conn, email, "admin", now=now, password=first, must_change=False)
    return "Administrador creado. Al ingresar va a tener que activar su 2FA."


def _existing(conn, email: str):
    user = users.get_by_email(conn, email)
    if user is None:
        raise users.RuleError("Ese usuario no existe.")
    return user


def main(argv, *, ask=getpass.getpass, out=sys.stdout, clock=time.time, env=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m dori_portal")
    parser.add_argument("command", choices=["create-admin", "reset-password", "reset-2fa"])
    parser.add_argument("email")
    args = parser.parse_args(argv)
    try:
        settings = load_settings(env)
    except ConfigError as error:
        out.write(f"Configuración inválida: {error}\n")
        return 1
    # C1: la CLI también hashea contraseñas (create-admin, reset-password) y necesita
    # el límite configurado antes de llamar a passwords.hash_password.
    passwords.configure_concurrency(settings.hash_concurrency)

    conn = None
    try:
        conn = db.connect(settings.db_path)
        db.migrate(conn)
        now = int(clock())
        if args.command == "create-admin":
            message = _create_admin(conn, settings, args.email, ask, now)
        elif args.command == "reset-password":
            user = _existing(conn, args.email)
            temp = users.reset_password(conn, actor_id=None, user_id=user["id"])
            message = f"Clave temporal (no se vuelve a mostrar): {temp}"
        else:
            user = _existing(conn, args.email)
            users.reset_totp(conn, actor_id=None, user_id=user["id"])
            message = "2FA reseteado. Va a tener que activarlo de nuevo al ingresar."
        audit.record(
            conn,
            now=now,
            action=f"cli_{args.command}",
            actor_email="cli",
            target_email=users.normalize_email(args.email),
        )
    except users.RuleError as error:
        out.write(f"{error}\n")
        return 1
    except (sqlite3.Error, OSError):
        # Nunca el traceback ni el detalle de la excepción: podría llevar la ruta de
        # la base o algo del entorno que no hace falta mostrar en una consola.
        out.write("No se pudo acceder a la base de datos.\n")
        return 1
    finally:
        if conn is not None:
            conn.close()
    out.write(message + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
