"""Export/import every piece of persistent app state as one zip.

Routes live under /settings alongside the rest of the configuration UI.
No Google sign-in is required - the BasicAuthMiddleware protects these at
the HTTP level, and restoring a backup before sign-in is exactly what a
new install needs (the backup contains the Google credentials). See
webui/backup.py for what's included and the validation rules.
"""

import asyncio
import logging

from fastapi import APIRouter, File, HTTPException, Request, UploadFile
from fastapi.responses import Response

from webui import backup, config, demo_mode, device_store, mqtt_poller, notify, scheduler, settings_store
from webui.templating import templates

logger = logging.getLogger("webui.routers.backup")

router = APIRouter()


def _require_not_demo() -> None:
    # A public demo instance shares one real data directory; letting a
    # visitor download (or replace) auth.yaml would be a credential leak and
    # a trivial takeover of the demo. Same reasoning as the debug export's
    # live-query block in webui/routers/debug_export.py.
    if demo_mode.is_demo_mode():
        raise HTTPException(status_code=404)


@router.get("/settings/backup/export")
async def export_backup(request: Request):
    _require_not_demo()
    archive = await asyncio.to_thread(backup.create_backup)
    filename = backup.backup_filename()
    return Response(
        archive,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )


def _result(request: Request, *, restored: list[str] | None = None, error: str | None = None, status_code: int = 200):
    return templates.TemplateResponse(
        request,
        "settings/_backup_result.html",
        {"restored": restored or [], "error": error, "data_dir": str(config.DATA_DIR)},
        status_code=status_code,
    )


@router.post("/settings/backup/import")
async def import_backup(request: Request, file: UploadFile = File(...)):
    _require_not_demo()

    if not (file.filename or "").lower().endswith(".zip"):
        return _result(request, error="Choose the .zip file downloaded from Export.", status_code=400)

    content = await file.read(backup.MAX_ARCHIVE_BYTES + 1)
    if len(content) > backup.MAX_ARCHIVE_BYTES:
        return _result(request, error="Backup is too large.", status_code=400)

    try:
        restored = await asyncio.to_thread(backup.restore_backup, content)
    except ValueError as e:
        return _result(request, error=str(e), status_code=400)
    except OSError as e:
        logger.exception("Backup restore failed while writing files")
        return _result(request, error=f"Could not write the restored files: {e}", status_code=500)

    # Everything reads from disk on demand (settings/auth) or is keyed off
    # devices.yaml's mtime (device_store), but the two background schedulers
    # hold tasks built from the pre-restore config - restart both so the
    # restored device list/endpoints/polling settings take effect now rather
    # than at the next container restart.
    try:
        device_store.invalidate_cache()
        scheduler.stop_all()
        scheduler.start_all()
    except Exception:
        logger.exception("Restarting forwarding scheduler after restore failed")
    try:
        mqtt_poller.stop_all_polling()
        await mqtt_poller.start_all_enabled()
    except Exception:
        logger.exception("Restarting MQTT polling after restore failed")
    try:
        notify.configure_apprise_logging(env=settings_store.apprise_env())
    except Exception:
        logger.exception("Reloading Apprise notification settings after restore failed")

    logger.info("Restored %d data file(s) from a backup: %s", len(restored), ", ".join(restored))
    return _result(request, restored=restored)
