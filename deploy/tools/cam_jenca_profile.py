"""Share only the existing Jenca settings with the separate batch service."""
from pathlib import Path
import re
import stat

UNITS = Path("/etc/systemd/system")
SERVICE = "creative-asset-manager-jenca.service"
PROFILE = "95-cam-jenca-vertical15.conf"


def trusted(path, kind):
    info = path.lstat()
    if not kind(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise ValueError("Unsafe Jenca service configuration")


def configure(units):
    source_dir = units / "creative-asset-manager-api.service.d"
    source = source_dir / PROFILE
    dest_dir = units / (SERVICE + ".d")
    dest = dest_dir / PROFILE
    if not source.exists() and not source.is_symlink():
        if dest.is_symlink() or dest.exists():
            raise ValueError("Original Jenca settings missing")
        return
    trusted(source_dir, stat.S_ISDIR)
    trusted(source, stat.S_ISREG)
    for line in source.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith(("#", ";")) or line == "[Service]":
            continue
        if not re.fullmatch(r'Environment=(?P<quote>["\x27]?)CAM_JENCA_(MODE|MODEL|MAX_CREDITS|PAID_ENABLED)=[a-zA-Z0-9./_-]+(?P=quote)', line):
            raise ValueError("Unexpected Jenca service directive")
    dest_dir.mkdir(mode=0o755, exist_ok=True)
    trusted(dest_dir, stat.S_ISDIR)
    if dest.is_symlink():
        if dest.readlink() != source:
            raise ValueError("Conflicting Jenca link")
    else:
        dest.symlink_to(source)


if __name__ == "__main__":
    configure(UNITS)
