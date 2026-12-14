"""Home Assistant add-on packaging sanity checks.

The Supervisor pulls `image:version` from the registry, so a version bump
that misses either config.yaml or webui/__init__.py silently breaks add-on
installs (the image tag simply doesn't exist). These tests catch that class
of drift, plus the repository layout the add-on store expects.
"""

import pathlib
import re

import yaml

from webui import __version__

_ROOT = pathlib.Path(__file__).resolve().parents[1]
_ADDON = _ROOT / "googlefindmytools"


def _config() -> dict:
    return yaml.safe_load((_ADDON / "config.yaml").read_text())


def test_repository_layout():
    # The add-on store finds apps one directory below repository.yaml - a
    # root-level config.yaml is not an add-on.
    assert (_ROOT / "repository.yaml").is_file()
    assert not (_ROOT / "config.yaml").exists()
    assert (_ADDON / "config.yaml").is_file()
    assert (_ADDON / "DOCS.md").is_file()
    assert (_ADDON / "icon.png").is_file()
    assert (_ADDON / "logo.png").is_file()


def test_repository_manifest_points_at_this_repo():
    repo = yaml.safe_load((_ROOT / "repository.yaml").read_text())
    assert repo["name"]
    assert repo["url"] == "https://github.com/m1ckyb/GoogleFindMyToolsWebUi-MQTT"


def test_addon_version_matches_the_app_version():
    assert _config()["version"] == __version__


def test_addon_runs_the_published_multi_arch_image():
    config = _config()
    assert config["image"] == "ghcr.io/m1ckyb/googlefindmytools"
    assert config["arch"] == ["aarch64", "amd64"]


def test_ingress_is_configured_on_the_image_port():
    config = _config()
    assert config["ingress"] is True
    assert config["ingress_port"] == 4321

    dockerfile = (_ROOT / "docker" / "web" / "Dockerfile").read_text()
    assert re.search(r"^EXPOSE 4321$", dockerfile, re.MULTILINE)


def test_mqtt_service_is_requested():
    assert "mqtt:want" in _config()["services"]


def test_watchdog_and_sidebar_panel_are_configured():
    config = _config()
    assert config["watchdog"].startswith("http://[HOST]:")
    assert "/health" in config["watchdog"]
    assert config["ingress_stream"] is True
    assert config["panel_title"]
    assert config["panel_icon"].startswith("mdi:")


def test_options_and_schema_are_in_sync_with_translations():
    config = _config()
    options = config["options"]
    schema = config["schema"]
    translations = yaml.safe_load((_ADDON / "translations" / "en.yaml").read_text())

    assert set(options) == set(schema)
    assert set(options) == set(translations["configuration"])
    for name, description in translations["configuration"].items():
        assert description["name"]
        assert description["description"]
