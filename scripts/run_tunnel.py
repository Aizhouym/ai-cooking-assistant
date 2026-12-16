"""Keep the current temporary share URL discoverable while cloudflared runs."""
from __future__ import annotations

import os
import re
import signal
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main():
    os.chdir(ROOT)
    def terminate(signum, frame):
        raise SystemExit(128 + signum)
    signal.signal(signal.SIGTERM, terminate)
    # A dead tunnel's URL must not be mistaken for the new running tunnel's URL.
    current = ROOT / '.tools/current-share-url'
    current.unlink(missing_ok=True)
    process = subprocess.Popen(
        [str(ROOT / '.tools/cloudflared'), 'tunnel', '--no-autoupdate', '--url', 'http://127.0.0.1:7861'],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1,
    )
    try:
        for line in process.stdout:
            print(line, end='', flush=True)
            match = re.search(r'https://[a-z0-9-]+\.trycloudflare\.com', line)
            if match:
                temporary = current.with_suffix('.tmp')
                temporary.write_text(match.group(0) + '\n')
                temporary.replace(current)
        return process.wait()
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        current.unlink(missing_ok=True)


if __name__ == '__main__':
    raise SystemExit(main())
