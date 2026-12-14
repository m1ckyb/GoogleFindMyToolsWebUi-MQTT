"""Full backup/restore of the app's data directory.

The Docker image (and the Home Assistant add-on) keeps all persistent state
flat in one directory (`/data`): Google credentials, device configs,
locations, registered tracker EIDs, app settings, logs, and the optional TLS
key. A "backup" here is a zip of that directory, so restoring one gives a new
install the exact same state without re-authenticating or reconfiguring.

SECURITY: the archive includes `auth.yaml` (Google credentials - encrypted
values when `SECRETS_ENCRYPTION_KEY` is set) and `tls_key.pem`. Treat a
downloaded backup like a password. Restoring into an instance with a
different `SECRETS_ENCRYPTION_KEY` can't decrypt the credentials; sign in
again in that case.

Flat files only - /data never holds subdirectories of app state (the big
rebuildable ESP-IDF/firmware dirs live under GFMT_FIRMWARE_DIR instead), so a
backup can't accidentally grow to gigabytes. Home Assistant's own
`options.json` is deliberately excluded: the Supervisor owns it, not us.
"""

import io
import json
import os
import shutil
import time
import zipfile
from pathlib import Path

import yaml

from webui import config

MANIFEST_NAME = "manifest.json"
MANIFEST_FORMAT = "gfmt-backup"
MANIFEST_VERSION = 1

MAX_ARCHIVE_BYTES = 200 * 1024 * 1024
MAX_MEMBER_BYTES = 100 * 1024 * 1024
MAX_TOTAL_BYTES = 500 * 1024 * 1024
MAX_MEMBERS = 500

# Files the Supervisor writes into /data for an add-on; importing them would
# fight the add-on configuration UI rather than restore app state.
_EXCLUDED_NAMES = {"options.json", "services.json"}

# Everything the app writes uses one of these; refusing anything else on
# import means an uploaded archive can't drop an executable/importable file
# into the data directory.
_ALLOWED_SUFFIXES = {".yaml", ".yml", ".json", ".log", ".pem", ".crt", ".key", ".txt"}

_SENSITIVE_NAMES = {"auth.yaml", "secrets.json", "tls_key.pem", "tls_key.key"}
_PRE_IMPORT_DIR = ".pre-import-backup"


def _app_version() -> str:
    from webui import __version__

    return __version__


def _is_backupable(path: Path) -> bool:
    return (
        path.is_file()
        and not path.is_symlink()
        and not path.name.startswith(".")
        and path.name not in _EXCLUDED_NAMES
        and path.suffix.lower() in _ALLOWED_SUFFIXES
    )


def _data_files() -> list[Path]:
    if not config.DATA_DIR.is_dir():
        return []
    return sorted(p for p in config.DATA_DIR.iterdir() if _is_backupable(p))


def create_backup() -> bytes:
    """Build the zip in memory and return its bytes."""
    files = _data_files()
    manifest = {
        "format": MANIFEST_FORMAT,
        "manifest_version": MANIFEST_VERSION,
        "app_version": _app_version(),
        "exported_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "files": [p.name for p in files],
    }

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(MANIFEST_NAME, json.dumps(manifest, indent=2))
        manifest_mtime = time.localtime()[:6]
        for path in files:
            try:
                data = path.read_bytes()
            except OSError:
                # A log rotating/unlinking mid-export isn't worth failing the
                # whole backup over; it simply won't be in this snapshot.
                continue
            info = zipfile.ZipInfo(path.name, date_time=manifest_mtime)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = (path.stat().st_mode & 0o777) << 16
            archive.writestr(info, data)
    return buffer.getvalue()


def _member_error(name: str) -> str | None:
    """Return why `name` can't be restored, or None if it's acceptable."""
    if not name:
        return "empty filename"
    if name != Path(name).name:
        return "nested paths are not allowed"
    if "/" in name or "\\" in name:
        return "nested paths are not allowed"
    if name.startswith("."):
        return "hidden files are not allowed"
    if name in _EXCLUDED_NAMES:
        return "Supervisor-managed file"
    if Path(name).suffix.lower() not in _ALLOWED_SUFFIXES:
        return "unsupported file type"
    return None


def _validate_content(name: str, data: bytes) -> None:
    """Reject a malformed YAML/JSON file before anything touches disk - a
    corrupt restore is otherwise indistinguishable from "the app lost my
    settings" until every page reports a load failure."""
    suffix = Path(name).suffix.lower()
    try:
        if suffix in (".yaml", ".yml"):
            yaml.safe_load(data)
        elif suffix == ".json":
            json.loads(data)
    except (yaml.YAMLError, json.JSONDecodeError, UnicodeDecodeError) as e:
        raise ValueError(f"{name}: invalid file content ({e})") from None


def _read_archive(data: bytes) -> tuple[dict[str, bytes], dict]:
    if len(data) > MAX_ARCHIVE_BYTES:
        raise ValueError("backup is too large")
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, OSError):
        raise ValueError("not a valid .zip file") from None

    with archive:
        try:
            manifest_info = archive.getinfo(MANIFEST_NAME)
        except KeyError:
            raise ValueError("not a GFMT backup (manifest.json is missing)") from None
        if manifest_info.file_size > MAX_MEMBER_BYTES:
            raise ValueError("not a GFMT backup (manifest.json is too large)")
        try:
            manifest = json.loads(archive.read(manifest_info))
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise ValueError("not a GFMT backup (manifest.json is unreadable)") from None
        if not isinstance(manifest, dict) or manifest.get("format") != MANIFEST_FORMAT:
            raise ValueError("not a GFMT backup (unrecognized manifest format)")

        restored: dict[str, bytes] = {}
        total = 0
        members = 0
        for info in archive.infolist():
            if info.is_dir() or info.filename == MANIFEST_NAME:
                continue
            members += 1
            if members > MAX_MEMBERS:
                raise ValueError("backup contains too many files")
            reason = _member_error(info.filename)
            if reason:
                raise ValueError(f"{info.filename}: {reason}")
            if info.flag_bits & 0x1:
                raise ValueError("encrypted archives aren't supported")
            if info.file_size > MAX_MEMBER_BYTES:
                raise ValueError(f"{info.filename}: file is too large")
            # Read in chunks and cap the bytes actually produced: the header's
            # declared size is attacker-controlled and wouldn't stop a zip
            # bomb from expanding past it before a whole-file read returned.
            content = bytearray()
            with archive.open(info) as member:
                while True:
                    chunk = member.read(1024 * 1024)
                    if not chunk:
                        break
                    content += chunk
                    if len(content) > MAX_MEMBER_BYTES:
                        raise ValueError(f"{info.filename}: file is too large")
            total += len(content)
            if total > MAX_TOTAL_BYTES:
                raise ValueError("backup expands to too much data")
            _validate_content(info.filename, bytes(content))
            restored[info.filename] = bytes(content)

    if not restored:
        raise ValueError("backup contains no data files")
    return restored, manifest


def _current_files() -> dict[str, bytes]:
    return {path.name: path.read_bytes() for path in _data_files()}


def _backup_current_files() -> None:
    """Keep one copy of the pre-restore state under a hidden directory.

    Hidden so it's never included in a later export, and replaced (not
    appended) on every restore so it can't grow.
    """
    target = config.DATA_DIR / _PRE_IMPORT_DIR
    shutil.rmtree(target, ignore_errors=True)
    target.mkdir(parents=True, exist_ok=True)
    for name, content in _current_files().items():
        (target / name).write_bytes(content)


def _write_atomic(name: str, content: bytes) -> None:
    target = config.DATA_DIR / name
    existing_mode = None
    try:
        existing_mode = target.stat().st_mode & 0o777
    except OSError:
        pass
    temp = config.DATA_DIR / f".{name}.restore-tmp"
    temp.write_bytes(content)
    os.chmod(temp, existing_mode or (0o600 if name in _SENSITIVE_NAMES else 0o644))
    os.replace(temp, target)


def restore_backup(data: bytes) -> list[str]:
    """Validate the archive, snapshot current files, then write it in place.

    Raises ValueError with a user-facing message for anything invalid; in
    that case no file has been changed yet.
    """
    restored, _manifest = _read_archive(data)
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    _backup_current_files()
    for name, content in sorted(restored.items()):
        _write_atomic(name, content)
    return sorted(restored)


def backup_filename() -> str:
    return f"gfmt-backup-{time.strftime('%Y%m%d-%H%M%S')}.zip"
