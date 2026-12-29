"""Abandona privilégios de root, se houver, e inicia a aplicação."""

import os
import sys
from pathlib import Path

UID = 10001


def main() -> None:
    volume = os.environ.get("RAILWAY_VOLUME_MOUNT_PATH")
    if os.getuid() == 0:
        if volume:
            root = Path(volume)
            for p in [root, *root.rglob("*")]:
                if p.name != "lost+found" and not p.is_symlink():
                    os.chown(p, UID, UID)
        os.setgroups([])
        os.setgid(UID)
        os.setuid(UID)
    os.umask(0o077)
    os.execv(sys.executable, [sys.executable, "-m", "richbot", "serve"])  # noqa: S606  # nosec B606


if __name__ == "__main__":
    main()
