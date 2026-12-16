"""Install and manage Cook Tonight as persistent systemd user services."""
from __future__ import annotations

import argparse
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PREFIX = 'cook-tonight'
UNITS = ('model', 'images', 'app', 'gateway', 'tunnel')


def systemctl(*arguments):
    return subprocess.run(['systemctl', '--user', *arguments], check=True)


def install():
    # ExecStart uses systemd argument quoting; WorkingDirectory is a literal path.
    def quote(value):
        return '"' + str(value).replace('\\', '\\\\').replace('"', '\\"').replace('%', '%%') + '"'
    directory = Path(os.environ.get('XDG_CONFIG_HOME', Path.home() / '.config')) / 'systemd/user'
    directory.mkdir(parents=True, exist_ok=True)
    working_directory = str(ROOT).replace('%', '%%')
    specifications = {
        'model': ('Local Qwen model', '/bin/bash ' + quote(ROOT / 'scripts/start_model.sh'), ''),
        'images': ('Local recipe image generator', '/bin/bash ' + quote(ROOT / 'scripts/start_images.sh'),
                   f'Wants={PREFIX}-model.service\nAfter={PREFIX}-model.service\n'),
        'app': ('Cooking app for local access', '/bin/bash ' + quote(ROOT / 'scripts/start_app.sh'),
                f'Wants={PREFIX}-model.service\nAfter={PREFIX}-model.service\n'),
        'gateway': ('Password-protected cooking app', quote(ROOT / '.venv/bin/python') + ' ' + quote(ROOT / 'scripts/start_gateway.py'),
                    f'Wants={PREFIX}-model.service\nAfter={PREFIX}-model.service\n'),
        'tunnel': ('Temporary public cooking link', quote(ROOT / '.venv/bin/python') + ' -u ' + quote(ROOT / 'scripts/run_tunnel.py'),
                   f'Wants={PREFIX}-gateway.service\nAfter={PREFIX}-gateway.service\n'),
    }
    for name, (description, command, dependencies) in specifications.items():
        (directory / f'{PREFIX}-{name}.service').write_text(
            f'[Unit]\nDescription={description}\nPartOf={PREFIX}.target\n{dependencies}StartLimitIntervalSec=0\n\n'
            f'[Service]\nType=simple\nWorkingDirectory={working_directory}\nExecStart={command}\n'
            'Restart=always\nRestartSec=10\nTimeoutStopSec=35\nKillMode=control-group\n'
            'Environment=PYTHONUNBUFFERED=1\nUMask=0077\nStandardOutput=journal\nStandardError=journal\n'
        )
    (directory / f'{PREFIX}.target').write_text(
        '[Unit]\nDescription=Cook Tonight persistent demo\n'
        f'Wants={" ".join(f"{PREFIX}-{name}.service" for name in UNITS)}\n\n'
        '[Install]\nWantedBy=default.target\n'
    )
    systemctl('daemon-reload')
    systemctl('enable', '--now', f'{PREFIX}.target')
    systemctl('start', *(f'{PREFIX}-{name}.service' for name in UNITS))
    print('Installed and started the demo services. For logout/reboot persistence, enable user lingering with:')
    print(f'loginctl enable-linger {os.environ.get("USER", "YOUR_USERNAME")}')


def status():
    systemctl('status', f'{PREFIX}.target', *(f'{PREFIX}-{name}.service' for name in UNITS), '--no-pager', '--lines=2')
    current = ROOT / '.tools/current-share-url'
    if current.exists():
        print('\nCurrent share link:', current.read_text().strip())
    else:
        print('\nNo current share link yet. Check: journalctl --user -u cook-tonight-tunnel.service -n 30')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['install', 'status', 'stop', 'start', 'restart'])
    args = parser.parse_args()
    if args.action == 'install':
        install()
    elif args.action == 'status':
        status()
    elif args.action == 'restart':
        # Restart app/model/gateway without replacing a working temporary tunnel URL.
        systemctl('restart', *(f'{PREFIX}-{name}.service' for name in ('model', 'images', 'app', 'gateway')))
    else:
        systemctl(args.action, f'{PREFIX}.target')
        if args.action == 'start':
            systemctl('start', *(f'{PREFIX}-{name}.service' for name in UNITS))


if __name__ == '__main__':
    main()
