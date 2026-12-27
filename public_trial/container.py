"""Linux container bootstrap. No HTTP listener or model setup runs as root."""
import os
from pathlib import Path
import sys


if __name__ == "__main__":
    os.umask(0o077)
    if os.getuid() == 0:
        directory = Path("/data/trial")
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        if directory.is_symlink():
            raise SystemExit("Invalid trial volume directory")
        os.chown(directory, 10001, 10001)
        os.setgroups([])
        os.setgid(10001)
        os.setuid(10001)
    os.execv(sys.executable, [sys.executable, "-m", "public_trial"])
