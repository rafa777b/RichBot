"""python -m richbot serve | migrate [N] | backup | restore-check ARQUIVO | verify-audit | reset-mfa USUÁRIO | live-check"""

from __future__ import annotations

import os
import sys

from .actions import Ctx
from .audit import verify_chain
from .config import ConfigError, load_config
from .db import Database
from .logs import setup_logging
from .settings import Settings


def main(argv: list[str]) -> int:
    try:
        cfg = load_config()
    except ConfigError as exc:
        print(f"Configuração inválida: {exc}", file=sys.stderr)
        return 2
    setup_logging(cfg.secrets())
    cmd = argv[0] if argv else "serve"
    if cmd == "serve":
        import uvicorn

        from .web.app import App

        # access_log fica desligado: o log próprio não registra query string nem cookies.
        uvicorn.run(App(cfg).asgi, host=os.environ.get("HOST", "127.0.0.1"), port=int(os.environ.get("PORT", "8000")),
                    log_config=None, access_log=False, server_header=False, timeout_graceful_shutdown=15)
        return 0
    if cmd == "live-check":
        from .live_check import run

        return run()
    if cmd == "restore-check":
        path = argv[1]
        if path.endswith(".enc"):
            from cryptography.fernet import Fernet

            out = path.removesuffix(".enc") + ".restored"
            fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as f, open(path, "rb") as src:
                f.write(Fernet(cfg.backup_encryption_key).decrypt(src.read()))
            path = out
        db = Database(path)
        ok = db.scalar("PRAGMA integrity_check") == "ok" and verify_chain(db)
        count = db.scalar("SELECT COUNT(*) FROM cases")
        print(f"{path}: {'íntegro' if ok else 'CORROMPIDO'}, esquema {db.version()}, {count} casos")
        return 0 if ok else 1
    db = Database(cfg.database_path)
    if cmd == "migrate":
        print("esquema na versão", db.migrate(int(argv[1]) if len(argv) > 1 else None))
        return 0
    if cmd == "verify-audit":
        ok = verify_chain(db)
        print("auditoria íntegra" if ok else "auditoria VIOLADA")
        return 0 if ok else 1
    if cmd == "reset-mfa" and len(argv) == 2:
        from .audit import audit

        n = db.run("UPDATE users SET mfa_secret=NULL, mfa_pending=NULL WHERE username=?", (argv[1],))
        db.run("DELETE FROM sessions WHERE user_id=(SELECT id FROM users WHERE username=?)", (argv[1],))
        audit(db, None, "servidor", "user.mfa_reset", {"user": argv[1], "changed": n})
        print("verificação removida" if n else "usuário não encontrado")
        return 0 if n else 1
    if cmd == "backup":
        from .market.transport import ReadOnlyTransport
        from .runtime import Runtime

        print(Runtime(Ctx(db, Settings(db), cfg), ReadOnlyTransport()).backup())
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
