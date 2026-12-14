"""Full data export/import (webui/backup.py + its Settings routes)."""

import io
import json
import zipfile

import pytest

from webui import backup, config, demo_mode
from webui.routers import backup as backup_router


def _manifest(files=(), fmt=backup.MANIFEST_FORMAT):
    return json.dumps(
        {"format": fmt, "manifest_version": 1, "files": list(files)}
    )


def _zip(members, *, manifest=None):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        if manifest is not False:
            archive.writestr(backup.MANIFEST_NAME, manifest or _manifest())
        for name, content in members.items():
            archive.writestr(name, content)
    return buffer.getvalue()


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    return tmp_path


def test_create_backup_includes_data_files_and_manifest(data_dir):
    (data_dir / "devices.yaml").write_text("devices: {}\n")
    (data_dir / "auth.yaml").write_text("aas_token: secret\n")
    (data_dir / "system.log").write_text("hello\n")
    # Supervisor-managed and hidden files are not app state.
    (data_dir / "options.json").write_text("{}")
    (data_dir / ".hidden").write_text("nope")

    archive = zipfile.ZipFile(io.BytesIO(backup.create_backup()))
    names = set(archive.namelist())
    assert names == {"manifest.json", "devices.yaml", "auth.yaml", "system.log"}

    manifest = json.loads(archive.read("manifest.json"))
    assert manifest["format"] == backup.MANIFEST_FORMAT
    assert manifest["manifest_version"] == backup.MANIFEST_VERSION
    assert set(manifest["files"]) == {"devices.yaml", "auth.yaml", "system.log"}


def test_restore_roundtrip_restores_files_and_keeps_previous_copy(data_dir):
    (data_dir / "devices.yaml").write_text("devices: {}\n")
    (data_dir / "config.yaml").write_text("mqtt:\n  enabled: true\n")
    archive = backup.create_backup()

    (data_dir / "devices.yaml").write_text("devices:\n  changed: {}\n")
    (data_dir / "config.yaml").unlink()

    restored = backup.restore_backup(archive)

    assert restored == ["config.yaml", "devices.yaml"]
    assert (data_dir / "devices.yaml").read_text() == "devices: {}\n"
    assert (data_dir / "config.yaml").read_text() == "mqtt:\n  enabled: true\n"
    previous = data_dir / ".pre-import-backup" / "devices.yaml"
    assert previous.read_text() == "devices:\n  changed: {}\n"


def test_restore_sets_restrictive_mode_on_credentials(data_dir):
    archive = _zip({"auth.yaml": "aas_token: secret\n"})
    backup.restore_backup(archive)
    assert (data_dir / "auth.yaml").stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize(
    "payload, message",
    [
        (b"not a zip", "not a valid .zip file"),
        (_zip({}, manifest=False), "manifest.json is missing"),
        (_zip({}, manifest=_manifest(fmt="something-else")), "unrecognized manifest format"),
        (_zip({"sub/devices.yaml": "devices: {}\n"}), "nested paths are not allowed"),
        (_zip({".hidden.yaml": "a: 1\n"}), "hidden files are not allowed"),
        (_zip({"options.json": "{}"}), "Supervisor-managed file"),
        (_zip({"run.py": "print('hi')\n"}), "unsupported file type"),
        (_zip({"devices.yaml": "devices: [unclosed\n"}), "invalid file content"),
        (_zip({}), "backup contains no data files"),
    ],
)
def test_restore_rejects_invalid_archives_without_writing(data_dir, payload, message):
    with pytest.raises(ValueError, match=message):
        backup.restore_backup(payload)
    assert list(data_dir.iterdir()) == []


def test_restore_rejects_oversized_archive(data_dir, monkeypatch):
    monkeypatch.setattr(backup, "MAX_ARCHIVE_BYTES", 10)
    with pytest.raises(ValueError, match="too large"):
        backup.restore_backup(b"x" * 11)


def test_restore_rejects_an_oversized_member(data_dir, monkeypatch):
    monkeypatch.setattr(backup, "MAX_MEMBER_BYTES", 100)
    padded = "devices: {}\n# " + "x" * 200 + "\n"
    with pytest.raises(ValueError, match="devices.yaml: file is too large"):
        backup.restore_backup(_zip({"devices.yaml": padded}))
    assert list(data_dir.iterdir()) == []


def test_restore_rejects_too_much_total_data(data_dir, monkeypatch):
    monkeypatch.setattr(backup, "MAX_TOTAL_BYTES", 20)
    members = {
        "devices.yaml": "devices: {}\n# aaaa\n",
        "config.yaml": "mqtt: {}\n# bbbbbbbb\n",
    }
    with pytest.raises(ValueError, match="too much data"):
        backup.restore_backup(_zip(members))
    assert list(data_dir.iterdir()) == []


def test_restore_rejects_too_many_members(data_dir, monkeypatch):
    monkeypatch.setattr(backup, "MAX_MEMBERS", 1)
    members = {"devices.yaml": "devices: {}\n", "config.yaml": "mqtt: {}\n"}
    with pytest.raises(ValueError, match="too many files"):
        backup.restore_backup(_zip(members))
    assert list(data_dir.iterdir()) == []


def test_backup_filename_shape():
    name = backup.backup_filename()
    assert name.startswith("gfmt-backup-")
    assert name.endswith(".zip")


def test_settings_page_shows_backup_and_restore(client):
    resp = client.get("/settings")
    assert resp.status_code == 200
    assert 'href="/settings/backup/export"' in resp.text
    assert 'hx-post="/settings/backup/import"' in resp.text
    assert "The backup contains your Google credentials" in resp.text


def test_export_route_returns_zip(client, data_dir):
    (data_dir / "devices.yaml").write_text("devices: {}\n")

    resp = client.get("/settings/backup/export")

    assert resp.status_code == 200
    assert resp.headers["content-type"] == "application/zip"
    assert "attachment" in resp.headers["content-disposition"]
    names = set(zipfile.ZipFile(io.BytesIO(resp.content)).namelist())
    assert names == {"manifest.json", "devices.yaml"}


def test_backup_routes_404_in_demo_mode(client, monkeypatch):
    monkeypatch.setattr(demo_mode, "is_demo_mode", lambda: True)
    assert client.get("/settings/backup/export").status_code == 404
    resp = client.post(
        "/settings/backup/import",
        files={"file": ("backup.zip", b"not a zip", "application/zip")},
    )
    assert resp.status_code == 404


def _stub_reload(monkeypatch):
    calls = []
    monkeypatch.setattr(backup_router.scheduler, "stop_all", lambda: calls.append("stop"))
    monkeypatch.setattr(backup_router.scheduler, "start_all", lambda: calls.append("start"))
    monkeypatch.setattr(
        backup_router.mqtt_poller, "stop_all_polling", lambda: calls.append("mqtt-stop")
    )

    async def fake_start_all_enabled():
        calls.append("mqtt-start")

    monkeypatch.setattr(
        backup_router.mqtt_poller, "start_all_enabled", fake_start_all_enabled
    )
    monkeypatch.setattr(
        backup_router.notify, "configure_apprise_logging", lambda **kwargs: None
    )
    return calls


def test_import_route_restores_and_reloads(client, data_dir, monkeypatch):
    calls = _stub_reload(monkeypatch)
    archive = _zip({"devices.yaml": "devices: {}\n"})

    resp = client.post(
        "/settings/backup/import",
        files={"file": ("backup.zip", archive, "application/zip")},
    )

    assert resp.status_code == 200
    assert "Restored 1 file" in resp.text
    assert (data_dir / "devices.yaml").read_text() == "devices: {}\n"
    assert calls == ["stop", "start", "mqtt-stop", "mqtt-start"]


def test_import_route_rejects_bad_archive(client, data_dir, monkeypatch):
    _stub_reload(monkeypatch)

    resp = client.post(
        "/settings/backup/import",
        files={"file": ("backup.zip", b"not a zip", "application/zip")},
    )

    assert resp.status_code == 400
    assert "Restore failed" in resp.text
    assert list(data_dir.iterdir()) == []


def test_import_route_rejects_non_zip_filename(client, data_dir, monkeypatch):
    _stub_reload(monkeypatch)

    resp = client.post(
        "/settings/backup/import",
        files={"file": ("backup.tar", b"anything", "application/x-tar")},
    )

    assert resp.status_code == 400
    assert ".zip" in resp.text
