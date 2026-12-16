"""Start the managed password gateway without putting secrets in arguments or logs."""
from __future__ import annotations

import os
import secrets
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def persistent_secret(path: Path, size: int) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        pass
    else:
        with os.fdopen(descriptor, 'w') as output:
            output.write(secrets.token_urlsafe(size) + '\n')
    path.chmod(0o600)
    value = path.read_text().strip()
    if len(value) < 20:
        raise RuntimeError(f'The secret file is empty or invalid: {path.name}')
    return value


def main():
    os.chdir(ROOT)
    os.environ['COOK_SHARE_PASSWORD'] = persistent_secret(ROOT / '.tools/share-password', 20)
    os.environ['COOK_SHARE_SECRET'] = persistent_secret(ROOT / '.tools/share-signing-key', 32)
    os.environ.setdefault('COOK_JOB_DB', str(ROOT / '.runtime/share-jobs.sqlite3'))
    executable = str(ROOT / '.venv/bin/uvicorn')
    os.execv(executable, [executable, 'app.share:create_share_app', '--factory', '--host', '127.0.0.1', '--port', '7861'])


if __name__ == '__main__':
    main()
