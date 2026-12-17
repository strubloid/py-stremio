"""Console entry point for the full py-stremio workflow."""
from __future__ import annotations

import os
import sys
from contextlib import nullcontext

from .app import AppService

__all__ = ["run", "run_cron", "run_api", "update_config_imdb_ids", "run_migrate"]


CRON_DOWNLOAD_THREADS = 5
CRON_SPEED_PERCENT = 80


def _apply_cli_env_overrides() -> dict[str, str]:
    """Pull ``--root PATH`` and ``--key NAME=VALUE`` flags out of
    ``sys.argv`` and re-apply them to the live ``Settings`` singleton.

    This is the fix for the network-share trap: the ``.env`` lives
    next to the source tree (a shared mount), but ``ROOT_FOLDER`` is
    a per-machine path.  Editing the shared ``.env`` is wrong — the
    next person to clone the share would inherit the override.  The
    correct way is to keep the ``.env`` generic and let each user
    pass ``--root`` on the command line.

    Underscored ``--root_folder`` is accepted as an alias because it
    matches the env-var name.

    Returns the ``{key: value}`` overrides so the caller can reapply them
    after saved UI preferences are loaded.
    """
    if not sys.argv:
        return {}
    overrides: dict[str, str] = {}
    args = sys.argv[1:]
    consumed: set[int] = set()
    i = 0
    while i < len(args):
        arg = args[i]
        if arg in ("--root", "--root_folder", "--root-folder") and i + 1 < len(args):
            overrides["ROOT_FOLDER"] = args[i + 1]
            consumed.update((i, i + 1))
            i += 2
            continue
        if arg.startswith(("--root=", "--root_folder=", "--root-folder=")):
            overrides["ROOT_FOLDER"] = arg.split("=", 1)[1]
            consumed.add(i)
            i += 1
            continue
        if arg == "--key" and i + 1 < len(args):
            kv = args[i + 1].split("=", 1)
            if len(kv) == 2:
                overrides[kv[0]] = kv[1]
                consumed.update((i, i + 1))
            i += 2
            continue
        if arg.startswith("--key="):
            kv = arg.split("=", 2)[1:]
            if len(kv) == 2:
                overrides[kv[0]] = kv[1]
                consumed.add(i)
            i += 1
            continue
        i += 1

    if not overrides:
        return {}

    from py_stremio.components.configs.app_settings import Settings, settings

    for key, value in overrides.items():
        os.environ[key] = value

    _refresh_live_settings(overrides)
    sys.argv = [sys.argv[0], *(arg for index, arg in enumerate(args) if index not in consumed)]

    return overrides


def _refresh_live_settings(overrides: dict[str, str]) -> None:
    """Apply the already-exported override values to the Settings singleton."""
    from py_stremio.components.configs.app_settings import Settings, settings

    # AppService imports Settings before the CLI flags are parsed, so merely
    # updating the environment leaves the affected singleton fields stale.
    refreshed_settings = Settings()
    setting_aliases = {
        "ROOT_DOWNLOAD_FOLDER": "ROOT_FOLDER",
        "SMTP_USERNAME": "SMTP_USER",
        "EMAIL_FROM": "SMTP_FROM",
        "EMAIL_TO": "SMTP_TO",
    }
    for key in overrides:
        setting_name = setting_aliases.get(key, key)
        if setting_name == "ROOT_FOLDER":
            settings.reapply_root(overrides[key])
        elif hasattr(refreshed_settings, setting_name):
            setattr(settings, setting_name, getattr(refreshed_settings, setting_name))


def _safe_override_summary(overrides: dict[str, str]) -> dict[str, str]:
    from py_stremio.components.errors import redact_url

    return {
        key: "<redacted>" if any(secret in key.upper() for secret in ("KEY", "TOKEN", "PASSWORD", "SECRET"))
        else redact_url(value) if "URL" in key.upper() else value
        for key, value in overrides.items()
    }


def _job_name_from_argv() -> str | None:
    """Map CLI flags to the cron job name used for job_runs logging.

    The cron wrapper calls py-stremio-cron with these flags, so a
    manual ``py-stremio --download`` run is recorded the same way as a
    scheduled one.  Flags without a matching job (e.g. ``--run``,
    ``--library``, the interactive menu) are not job-wrapped.
    """
    args = set(sys.argv[1:])
    for flags, job in (
        (("--configs",), "configs"),
        (("--download", "--download-all"), "download"),
        (("--validate-addons", "--validate"), "validate-addons"),
        (("--discover-addons", "--discover", "--find-addons"), "discover-addons"),
    ):
        if args.intersection(flags):
            return job
    return None


def _job_log_context():
    """Return a job_run() context when argv names a scheduled job, else a no-op."""
    job = _job_name_from_argv()
    if not job:
        return nullcontext()
    from py_stremio.services.job_log import job_run

    return job_run(job)


def run() -> None:
    from py_stremio.components.errors import install_uncaught_exception_hooks

    install_uncaught_exception_hooks()
    overrides = _apply_cli_env_overrides()
    if "--show-config" in sys.argv:
        _print_resolved_config()
        return
    if "--migrate" in sys.argv or (len(sys.argv) > 1 and sys.argv[1] == "migrate"):
        run_migrate()
        return
    if len(sys.argv) > 1 and sys.argv[1] == "export-json":
        run_export_json()
        return
    _apply_retry_failed_flag()
    with _job_log_context():
        app = AppService()
        _refresh_live_settings(overrides)
        app.run(cli_overrides=_safe_override_summary(overrides))


def _cron_speed_percent() -> int:
    """Resolve the cron download speed cap.

    The cron wrapper exports ``INTERNET_SPEED_LIMIT`` (= ``--speed`` on
    ``./cron.sh install``, default 50) so that cap must win here —
    otherwise ``CRON_SPEED_PERCENT`` (80) would silently override it and
    ``--speed`` would have no effect.  Without a wrapper-set env var,
    fall back to the 80% cron preset.
    """
    raw = os.environ.get("INTERNET_SPEED_LIMIT")
    if raw is not None:
        try:
            speed_percent = int(raw)
            if 1 <= speed_percent <= 100:
                return speed_percent
        except ValueError:
            pass
    return CRON_SPEED_PERCENT


def run_cron() -> None:
    """Cron-friendly entry point using the same AppService path as py-stremio."""
    from py_stremio.components.errors import install_uncaught_exception_hooks

    install_uncaught_exception_hooks()
    overrides = _apply_cli_env_overrides()
    if "--show-config" in sys.argv:
        _print_resolved_config()
        return
    _apply_retry_failed_flag()
    with _job_log_context():
        app = AppService()
        _refresh_live_settings(overrides)
        app.run(
            interactive=False,
            default_max_workers=CRON_DOWNLOAD_THREADS,
            default_speed_percent=_cron_speed_percent(),
            cli_overrides=_safe_override_summary(overrides),
        )


def run_api() -> None:
    """Start the optional local dashboard API."""
    from py_stremio.components.errors import install_uncaught_exception_hooks

    install_uncaught_exception_hooks()
    try:
        import uvicorn
    except ImportError as exc:
        raise SystemExit("Install the API extra with `pip install 'py-stremio[api]'`.") from exc
    host = os.environ.get("PY_STREMIO_API_HOST", "127.0.0.1")
    port = int(os.environ.get("PY_STREMIO_API_PORT", "8765"))
    print(
        f"[py-stremio-api pid={os.getpid()}] Dashboard server starting at "
        f"http://{host}:{port} — stop this server with Ctrl+C in this terminal.",
        flush=True,
    )
    uvicorn.run(
        "py_stremio.api.main:app",
        host=host,
        port=port,
        log_level=os.environ.get("PY_STREMIO_API_LOG_LEVEL", "info").lower(),
        access_log=True,
        reload=os.environ.get("PY_STREMIO_API_RELOAD", "false").lower() in ("1", "true", "yes"),
    )


def _apply_retry_failed_flag() -> None:
    """Translate ``--retry-failed`` into the ``PY_STREMIO_RETRY_FAILED``
    env var so :func:`py_stremio.components.download.processing._retry_failed_episodes_requested`
    can see it without the CLI surface leaking into the processing layer.

    The flag re-attempts every episode that has previously exhausted its
    retry budget — useful after a long outage, once a previously dead
    addon has come back online, or after the user manually deleted a
    failed ``.part`` file. The skip-notice message reflects that the
    bypass is active so the behaviour is not surprising in the report.
    """
    if "--retry-failed" in sys.argv:
        os.environ["PY_STREMIO_RETRY_FAILED"] = "true"
        os.environ["PY_STREMIO_CLI_RETRY_FAILED"] = "true"


def _print_resolved_config() -> None:
    """Dump every resolved settings value so a user can see exactly
    which ``.env`` was loaded and what overrides are in effect.

    The .env lookup order (first hit wins) is also listed so the
    user can verify their ``.env`` is in a location the loader will
    actually check.
    """
    from py_stremio.components.configs.app_settings import (
        SETTINGS_DOTENV_PATH,
        settings,
    )
    from py_stremio.components.errors import redact_url
    from pathlib import Path as _Path

    print("py-stremio resolved configuration")
    print("=" * 60)
    print(f"  .env loaded from: {SETTINGS_DOTENV_PATH or '(none — using hardcoded defaults)'}")
    print(f"  cwd:               {_Path.cwd()}")
    print()
    print("  .env lookup order (first hit wins):")
    explicit = os.environ.get("PY_STREMIO_ENV") or "(unset)"
    print(f"    1. $PY_STREMIO_ENV       = {explicit}")
    print(f"    2. cwd/.env             = {_Path.cwd() / '.env'}")
    project_root = _Path(__file__).resolve().parent
    while project_root != project_root.parent and not (project_root / "pyproject.toml").is_file():
        project_root = project_root.parent
    print(f"    3. project root/.env    = {project_root / '.env'}")
    print(f"    4. settings module/.env = {_Path(__file__).resolve().parent / 'components' / 'configs' / '.env'}")
    print(f"    5. $HOME/.env           = {_Path.home() / '.env'}")
    print()
    print("  Resolved values:")
    print(f"    ROOT_FOLDER          = {settings.ROOT_FOLDER}")
    print(f"    SERIES_FOLDER        = {settings.SERIES_FOLDER}")
    print(f"    MOVIES_FOLDER        = {settings.MOVIES_FOLDER}")
    print(f"    REAL_DEBRID_API_KEY  = {'<set>' if settings.REAL_DEBRID_API_KEY else '<unset>'}")
    print(f"    PREMIUMIZE_API_KEY   = {'<set>' if settings.PREMIUMIZE_API_KEY else '<unset>'}")
    print(f"    ALLDEBRID_API_KEY     = {'<set>' if settings.ALLDEBRID_API_KEY else '<unset>'}")
    print(f"    STREMIO_ADDON_URL    = {redact_url(settings.STREMIO_ADDON_URL) or '<unset>'}")
    print(f"    STREMIO_ADDON_URL_BASE = {redact_url(settings.STREMIO_ADDON_URL_BASE)}")
    print(f"    DOWNLOAD_THREADS     = {settings.DOWNLOAD_THREADS}")
    print(f"    INTERNET_SPEED_LIMIT = {settings.INTERNET_SPEED_LIMIT}")
    print(f"    INTERNET_MAX_SPEED_MBPS = {settings.INTERNET_MAX_SPEED_MBPS}")
    print(f"    PREFERRED_LANGUAGES  = {settings.PREFERRED_LANGUAGES}")
    print(f"    DRY_RUN              = {settings.DRY_RUN}")
    print(f"    MAX_DOWNLOAD_ATTEMPTS = {settings.MAX_DOWNLOAD_ATTEMPTS}")
    print(f"    MIN_COMPLETED_VIDEO_SIZE_MB = {settings.MIN_COMPLETED_VIDEO_SIZE_MB}")
    print(f"    DOWNLOAD_STALL_TIMEOUT = {settings.DOWNLOAD_STALL_TIMEOUT}")
    print(f"    VALIDATE_DOWNLOAD_STRUCTURE = {settings.VALIDATE_DOWNLOAD_STRUCTURE}")
    print(f"    METADATA_CACHE_HOURS = {settings.METADATA_CACHE_HOURS}")
    print(f"    CONFIGS_CACHE_HOURS = {settings.CONFIGS_CACHE_HOURS}")
    print(f"    TORRENT_PROXY_URL    = {settings.TORRENT_PROXY_URL or '<unset>'}")
    print(f"    SMTP configured      = {settings.smtp_configured}")


def update_config_imdb_ids(quiet: bool = False) -> int:
    """Backward-compat alias — delegates to MetadataService."""
    from py_stremio.services.metadata import MetadataService
    return MetadataService().run(quiet=quiet)


def run_migrate() -> None:
    """Migrate per-folder JSON configs/states to SQLite catalog."""
    import argparse
    from pathlib import Path

    parser = argparse.ArgumentParser(
        prog="py-stremio migrate",
        description="Migrate download-config.json + .download-state.json to SQLite catalog",
    )
    parser.add_argument("--db", type=Path, help="Target SQLite database path (default: ~/.local/share/py-stremio/library.sqlite)")
    parser.add_argument("--root", type=Path, help="Media root folder (default: from .env/ROOT_FOLDER)")
    parser.add_argument("--dry-run", action="store_true", help="Show what would be migrated without writing")
    parser.add_argument("--export", type=Path, help="Export a folder's config/state from SQLite back to JSON (debugging)")

    args = parser.parse_args(sys.argv[2:])

    if args.export:
        from py_stremio.storage.migration import export_json
        from py_stremio.components.configs.app_settings import settings
        export_json(args.export, args.export.parent)
        print(f"Exported {args.export} to {args.export.parent}")
        return

    from py_stremio.storage.migration import migrate
    from py_stremio.components.configs.app_settings import settings

    root = args.root or settings.ROOT_FOLDER
    print(f"Migrating from {root} to SQLite catalog...")
    if args.dry_run:
        print("  (dry-run mode — no changes will be written)")

    counts = migrate(root_folder=root, db_path=args.db, dry_run=args.dry_run)

    print("Migration complete:")
    print(f"  Series:   {counts['series']}")
    print(f"  Seasons:  {counts['seasons']}")
    print(f"  Movies:   {counts['movies']}")
    print(f"  Files:    {counts['files']}")
    print(f"  States:   {counts['states']}")


def run_export_json() -> None:
    """Export one catalog folder to the transitional JSON format."""
    import argparse
    from pathlib import Path

    parser = argparse.ArgumentParser(prog="py-stremio export-json")
    parser.add_argument("folder", type=Path, help="Managed season or movie folder")
    args = parser.parse_args(sys.argv[2:])

    from py_stremio.storage.migration import export_json

    export_json(args.folder, args.folder)
    print(f"Exported JSON config and state to {args.folder}")


if __name__ == "__main__":
    run()
