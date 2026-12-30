from __future__ import annotations

import datetime as dt
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import admin_studio as studio  # noqa: E402

DB_PATH = Path("/var/lib/ori-blog-admin/admin.sqlite3")
BACKUP_DIR = studio.AUTO_BACKUP_DIR
KEEP_COUNT = 4
SHANGHAI_TZ = dt.timezone(dt.timedelta(hours=8))


def main() -> int:
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(BACKUP_DIR, 0o700)
    stamp = dt.datetime.now(SHANGHAI_TZ).strftime("%Y%m%d-%H%M%S")
    dest = BACKUP_DIR / f"ori-blog-backup-{stamp}.tar.gz"
    data = studio.create_backup_archive_bytes(DB_PATH)
    tmp = dest.with_suffix(".tmp")
    tmp.write_bytes(data)
    os.chmod(tmp, 0o600)
    os.replace(tmp, dest)

    # Prune old snapshots, keep newest KEEP_COUNT
    archives = sorted(
        BACKUP_DIR.glob("ori-blog-backup-*.tar.gz"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    removed = 0
    for old in archives[KEEP_COUNT:]:
        old.unlink(missing_ok=True)
        removed += 1

    print(f"Backup OK: {dest.name} ({round(len(data) / 1024, 1)} KB), kept={min(len(archives), KEEP_COUNT)}, removed={removed}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
