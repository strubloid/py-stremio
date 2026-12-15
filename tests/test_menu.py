"""Tests for the interactive CLI menu."""
from py_stremio.components import application


def test_menu_choice_two_updates_library(monkeypatch, capsys):
    """Menu option 2 = Update library only (no downloads)."""
    calls = []
    answers = iter(["2", "5"])

    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    monkeypatch.setattr(
        "py_stremio.services.scanner.ScanService.run",
        lambda self: calls.append("scan") or [],
    )
    monkeypatch.setattr(
        "py_stremio.services.metadata.MetadataService.run",
        lambda self, quiet=False, **kwargs: calls.append("metadata"),
    )

    application.run_menu()

    assert calls == ["scan", "metadata"]
    output = capsys.readouterr().out
    assert "Py-Stremio" in output
    assert "2" in output
    assert "Update library" in output


def test_menu_choice_one_uses_combined_library_sync_before_download(monkeypatch):
    """Menu option 1 = Download (does scan + metadata + download)."""
    calls = []
    folders = [object()]
    answers = iter(["1", "4", "55", "5"])

    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    monkeypatch.setattr(
        "py_stremio.services.scanner.ScanService.run_with_metadata",
        lambda self, metadata, quiet=False: calls.append(("library-sync", metadata, quiet)) or folders,
    )
    monkeypatch.setattr(
        "py_stremio.services.download.DownloadService.run",
        lambda self, folders=None, quiet=True, max_workers=1, speed_percent=None: calls.append(("download", folders, quiet, max_workers, speed_percent)),
    )

    application.run_menu()

    assert calls[0][0] == "library-sync"
    assert calls[0][2] is False
    assert calls[1] == ("download", folders, True, 4, 55)


def test_menu_choice_one_combined_download(monkeypatch):
    """Menu option 1 = combined download (no separate update step needed)."""
    calls = []
    folders = [object()]
    answers = iter(["1", "4", "60", "5"])

    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    monkeypatch.setattr(
        "py_stremio.services.scanner.ScanService.run_with_metadata",
        lambda self, metadata, quiet=False: calls.append(("library-sync", metadata)) or folders,
    )
    monkeypatch.setattr(
        "py_stremio.services.download.DownloadService.run",
        lambda self, folders=None, quiet=True, max_workers=1, speed_percent=None: calls.append(("download", folders, quiet, max_workers, speed_percent)),
    )

    application.run_menu()

    assert calls[0][0] == "library-sync"
    assert calls[1] == ("download", folders, True, 4, 60)


def test_menu_choice_zero_skips_library_refresh(monkeypatch):
    """Menu option 0 = download only, no metadata refresh."""
    calls = []
    answers = iter(["0", "3", "70", "5"])

    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    library_sync_calls = []
    monkeypatch.setattr(
        "py_stremio.services.scanner.ScanService.run_with_metadata",
        lambda *a, **kw: library_sync_calls.append((a, kw)) or [],
    )
    monkeypatch.setattr(
        "py_stremio.services.download.DownloadService.run",
        lambda self, folders=None, quiet=True, max_workers=1, speed_percent=None: calls.append((folders, quiet, max_workers, speed_percent)),
    )

    application.run_menu()

    assert calls == [(None, True, 3, 70)]
    assert library_sync_calls == []


def test_menu_choice_zero_text_in_menu(monkeypatch, capsys):
    """Menu banner should advertise the new option 0."""
    answers = iter(["5"])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    application.run_menu()
    output = capsys.readouterr().out
    assert "0" in output
    assert "Download only" in output


def test_menu_choice_one_asks_threads_and_speed_before_download(monkeypatch):
    """Menu option 1 should ask for threads and speed before downloading."""
    calls = []
    answers = iter(["1", "4", "60", "5"])

    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    monkeypatch.setattr(
        "py_stremio.services.scanner.ScanService.run_with_metadata",
        lambda self, metadata, quiet=False: [],
    )
    monkeypatch.setattr(
        "py_stremio.services.download.DownloadService.run",
        lambda self, folders=None, quiet=True, max_workers=1, speed_percent=None: calls.append((folders, quiet, max_workers, speed_percent)),
    )

    application.run_menu()

    assert calls == [([], True, 4, 60)]


def test_menu_choice_three_addons_submenu_experimental(monkeypatch, capsys):
    """Menu option 3 = Addons submenu, then 4 = Experimental addons."""
    answers = iter(["3", "4", "5", "5"])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    monkeypatch.setattr(
        "py_stremio.components.addons.experimental.generate_experimental_urls",
        lambda: ["https://example.test"],
    )

    application.run_menu()

    output = capsys.readouterr().out
    assert "Generated 1 URL(s) in addons/experimental.txt" in output


def test_menu_choice_one_prints_library_sync_status_before_blocking_work(monkeypatch, capsys):
    answers = iter(["1", "2", "100", "5"])
    folders = []

    monkeypatch.setattr("builtins.input", lambda _: next(answers))

    def fake_sync(self, metadata, quiet=False):
        output_before_sync = capsys.readouterr().out
        assert "Library sync" in output_before_sync
        assert "scan" in output_before_sync.lower()
        assert "metadata" in output_before_sync.lower()
        return folders

    monkeypatch.setattr("py_stremio.services.scanner.ScanService.run_with_metadata", fake_sync)
    monkeypatch.setattr(
        "py_stremio.services.download.DownloadService.run",
        lambda self, folders=None, quiet=True, max_workers=1, speed_percent=None: None,
    )

    application.run_menu()

def test_run_pipeline_uses_combined_library_sync(monkeypatch, capsys):
    from py_stremio.app import AppService

    folders = []

    def fake_sync(self, metadata, quiet=False):
        output_before_sync = capsys.readouterr().out
        assert "Library sync" in output_before_sync
        assert "scan" in output_before_sync.lower()
        assert "metadata" in output_before_sync.lower()
        return folders

    monkeypatch.setattr("py_stremio.services.scanner.ScanService.run_with_metadata", fake_sync)
    monkeypatch.setattr("py_stremio.app.validate_and_update", lambda: None)
    monkeypatch.setattr(
        "py_stremio.services.download.DownloadService.run",
        lambda self, folders=None, quiet=True, max_workers=1, speed_percent=None: None,
    )

    AppService().run_pipeline(download=True, quiet=True, max_workers=2)


def test_cron_positional_run_all_and_speed_limit(monkeypatch):
    """`py-stremio --run THREADS SPEED` runs the full pipeline with cron-friendly defaults."""
    calls = []

    def fake_run_pipeline(self, download=True, quiet=True, max_workers=1, speed_percent=None):
        calls.append((download, quiet, max_workers, speed_percent))
        return None

    monkeypatch.setattr("py_stremio.app.sys", type("sys", (), {"argv": ["py-stremio", "--run", "5", "80"]})())
    monkeypatch.setattr("py_stremio.app.AppService.run_pipeline", fake_run_pipeline)

    application.run(interactive=False)

    assert calls == [(True, True, 5, 80)]


def test_cron_entrypoint_delegates_to_same_appservice_with_presets(monkeypatch):
    from py_stremio import main

    calls = []

    class FakeAppService:
        def run(self, **kwargs):
            calls.append(kwargs)

    monkeypatch.setattr("py_stremio.main.AppService", lambda: FakeAppService())

    main.run_cron()

    assert calls == [
        {
            "interactive": False,
            "default_max_workers": 5,
            "default_speed_percent": 80,
            "cli_overrides": {},
        }
    ]


def test_job_log_name_matches_appservice_action_precedence(monkeypatch):
    import sys
    from py_stremio import main

    monkeypatch.setattr(sys, "argv", ["py-stremio", "--validate", "--download"])
    assert main._job_name_from_argv() == "download"

    monkeypatch.setattr(sys, "argv", ["py-stremio", "--find-addons"])
    assert main._job_name_from_argv() == "discover-addons"


def test_cron_entrypoint_download_uses_shared_parser_with_cron_presets(monkeypatch):
    from py_stremio.app import AppService

    calls = []

    monkeypatch.setattr("py_stremio.app.sys", type("sys", (), {"argv": ["py-stremio-cron", "--download-only"]})())
    monkeypatch.setattr(
        "py_stremio.services.download.DownloadService.run",
        lambda self, folders=None, quiet=True, max_workers=1, speed_percent=None: calls.append((folders, quiet, max_workers, speed_percent)),
    )

    AppService().run(interactive=False, default_max_workers=5, default_speed_percent=80)

    assert calls == [(None, True, 5, 80)]


def test_cron_entrypoint_download_refreshes_then_downloads(monkeypatch):
    """The cron ``download`` job passes ``--download``; the dispatcher
    runs the freshness gate (``ensure_fresh``: scan + cached metadata
    refresh with the short CONFIGS_CACHE_HOURS window) before starting
    the downloader, so a download never starts on stale episode lists.
    It must NOT run the full pipeline (``run_with_metadata`` / addon
    validation), which is what the dedicated ``--configs`` job and
    ``--run`` do."""
    from py_stremio.app import AppService
    from py_stremio.components.configs.app_settings import settings

    calls = []
    folders = [object()]
    metadata_calls = []

    monkeypatch.setattr("py_stremio.app.sys", type("sys", (), {"argv": ["py-stremio-cron", "--download"]})())
    library_sync_calls = []
    monkeypatch.setattr(
        "py_stremio.services.scanner.ScanService.run_with_metadata",
        lambda *a, **kw: library_sync_calls.append((a, kw)) or [],
    )
    monkeypatch.setattr(
        "py_stremio.services.scanner.ScanService.run",
        lambda self: folders,
    )
    monkeypatch.setattr(
        "py_stremio.services.metadata.MetadataService.run",
        lambda self, folders=None, quiet=True, use_cache=False, cache_hours=None: metadata_calls.append(cache_hours),
    )
    monkeypatch.setattr(
        "py_stremio.services.download.DownloadService.run",
        lambda self, folders=None, quiet=True, max_workers=1, speed_percent=None: calls.append(folders),
    )

    AppService().run(interactive=False, default_max_workers=5, default_speed_percent=80)

    # The downloader receives the ensure-fresh folder list (no internal rescan).
    assert calls == [folders]
    # The freshness gate asked for the short CONFIGS_CACHE_HOURS window.
    assert metadata_calls == [settings.CONFIGS_CACHE_HOURS]
    # The full-pipeline sync was NOT triggered.
    assert library_sync_calls == []


def test_cron_entrypoint_download_still_respects_legacy_positional(monkeypatch):
    """``py-stremio 1`` (legacy positional CLI shorthand) keeps its
    pre-existing download-only behavior — adding the ``--download``
    alias must not regress this older entrypoint."""
    from py_stremio.app import AppService

    calls = []
    library_sync_calls = []

    monkeypatch.setattr("py_stremio.app.sys", type("sys", (), {"argv": ["py-stremio", "1"]})())
    monkeypatch.setattr(
        "py_stremio.services.scanner.ScanService.run_with_metadata",
        lambda *a, **kw: library_sync_calls.append((a, kw)) or [],
    )
    monkeypatch.setattr(
        "py_stremio.services.download.DownloadService.run",
        lambda self, folders=None, quiet=True, max_workers=1, speed_percent=None: calls.append((folders, quiet, max_workers, speed_percent)),
    )

    AppService().run(interactive=False, default_max_workers=5, default_speed_percent=80)

    assert calls == [(None, True, 5, 80)]
    assert library_sync_calls == []


def test_cron_entrypoint_update_and_download_uses_shared_parser(monkeypatch):
    from py_stremio.app import AppService

    calls = []
    folders = [object()]

    monkeypatch.setattr("py_stremio.app.sys", type("sys", (), {"argv": ["py-stremio-cron", "--update-and-download"]})())
    monkeypatch.setattr(
        "py_stremio.services.scanner.ScanService.run",
        lambda self: calls.append("scan") or folders,
    )
    monkeypatch.setattr(
        "py_stremio.services.scanner.ScanService.sync_catalog",
        lambda self, folders, progress_callback=None: calls.append(("sync_catalog", folders)),
    )
    monkeypatch.setattr(
        "py_stremio.services.metadata.MetadataService.run",
        lambda self, folders=None, quiet=False, **kwargs: calls.append(("metadata", folders)),
    )
    monkeypatch.setattr(
        "py_stremio.services.download.DownloadService.run",
        lambda self, folders=None, quiet=True, max_workers=1, speed_percent=None: calls.append(("download", folders, quiet, max_workers, speed_percent)),
    )

    AppService().run(interactive=False, default_max_workers=5, default_speed_percent=80)

    assert calls[0] == "scan"
    assert calls[1] == ("metadata", folders)
    assert calls[2] == ("sync_catalog", folders)
    assert calls[3] == ("download", folders, True, 5, 80)


def test_run_pipeline_ctrl_c_exits_cleanly(monkeypatch, capsys):
    from py_stremio.app import AppService

    monkeypatch.setattr(
        "py_stremio.services.scanner.ScanService.run_with_metadata",
        lambda self, metadata, quiet=False: (_ for _ in ()).throw(KeyboardInterrupt()),
    )

    AppService().run_pipeline(download=True, quiet=True, max_workers=2)

    output = capsys.readouterr().out
    assert "Interrupted" in output
    assert "shutting down" in output.lower()


def test_root_cli_flag_overrides_env(monkeypatch):
    """The ``--root PATH`` flag must override the ``.env``-loaded
    ``ROOT_FOLDER`` without requiring the user to edit the shared
    ``.env``.  Critical for the network-share workflow where the
    ``.env`` lives on a mount that is read-only on some clients."""
    import sys
    from py_stremio import main
    from py_stremio.components.configs.app_settings import settings

    # Pretend the .env says /mnt/d/shared/stremio-downloads, which
    # is the original author's machine.  The user on the network
    # share wants to point at their own /home/strubloid/windows/...
    # path instead.
    original_root = settings.ROOT_FOLDER
    sys.argv = ["py-stremio", "--root", "/home/strubloid/windows/stremio-downloads"]
    try:
        overrides = main._apply_cli_env_overrides()
    finally:
        sys.argv = ["py-stremio"]
    assert overrides == {"ROOT_FOLDER": "/home/strubloid/windows/stremio-downloads"}
    assert settings.ROOT_FOLDER.as_posix() == "/home/strubloid/windows/stremio-downloads"
    assert settings.SERIES_FOLDER.as_posix() == "/home/strubloid/windows/stremio-downloads/series"
    assert settings.MOVIES_FOLDER.as_posix() == "/home/strubloid/windows/stremio-downloads/movies"
    # Restore so we do not leak the override into other tests.
    settings.reapply_root(original_root)


def test_root_cli_flag_equals_syntax(monkeypatch):
    """``--root=PATH`` (single-arg form) must also work."""
    import sys
    from py_stremio import main
    from py_stremio.components.configs.app_settings import settings

    original_root = settings.ROOT_FOLDER
    sys.argv = ["py-stremio", "--root=/tmp/alt-library"]
    try:
        overrides = main._apply_cli_env_overrides()
    finally:
        sys.argv = ["py-stremio"]
    assert overrides == {"ROOT_FOLDER": "/tmp/alt-library"}
    assert settings.ROOT_FOLDER.as_posix() == "/tmp/alt-library"
    settings.reapply_root(original_root)


def test_key_cli_flag_overrides_env(monkeypatch):
    """The ``--key NAME=VALUE`` flag updates the live settings and is consumed."""
    import os
    import sys
    from py_stremio import main
    from py_stremio.components.configs.app_settings import settings

    monkeypatch.setattr(sys, "argv", ["py-stremio", "--key", "DOWNLOAD_THREADS=8", "--download"])
    monkeypatch.setitem(os.environ, "DOWNLOAD_THREADS", os.environ.get("DOWNLOAD_THREADS", "2"))
    monkeypatch.setattr(settings, "DOWNLOAD_THREADS", settings.DOWNLOAD_THREADS)

    overrides = main._apply_cli_env_overrides()

    assert overrides == {"DOWNLOAD_THREADS": "8"}
    assert os.environ.get("DOWNLOAD_THREADS") == "8"
    assert settings.DOWNLOAD_THREADS == 8
    assert sys.argv == ["py-stremio", "--download"]


def test_key_cli_flag_redacts_credentials_in_summary(monkeypatch):
    import os
    import sys
    from py_stremio import main
    from py_stremio.components.configs.app_settings import settings

    monkeypatch.setattr(sys, "argv", ["py-stremio", "--key", "REAL_DEBRID_API_KEY=test-secret"])
    monkeypatch.setitem(os.environ, "REAL_DEBRID_API_KEY", os.environ.get("REAL_DEBRID_API_KEY", ""))
    monkeypatch.setattr(settings, "REAL_DEBRID_API_KEY", settings.REAL_DEBRID_API_KEY)

    overrides = main._apply_cli_env_overrides()

    assert overrides == {"REAL_DEBRID_API_KEY": "test-secret"}
    assert main._safe_override_summary(overrides) == {"REAL_DEBRID_API_KEY": "<redacted>"}
    assert settings.REAL_DEBRID_API_KEY == "test-secret"


def test_safe_override_summary_redacts_tokens_embedded_in_urls():
    from py_stremio.main import _safe_override_summary

    summary = _safe_override_summary({
        "STREMIO_ADDON_URL": "https://addons.example/realdebrid=test-secret/manifest.json",
    })

    assert "test-secret" not in summary["STREMIO_ADDON_URL"]
    assert "***REDACTED***" in summary["STREMIO_ADDON_URL"]


def test_run_reapplies_cli_setting_after_saved_preferences_load(monkeypatch):
    import os
    import sys
    from py_stremio import main
    from py_stremio.components.configs.app_settings import settings

    monkeypatch.setattr(sys, "argv", ["py-stremio", "--key", "DOWNLOAD_THREADS=8", "--run"])
    monkeypatch.setitem(os.environ, "DOWNLOAD_THREADS", os.environ.get("DOWNLOAD_THREADS", "2"))
    monkeypatch.setattr(settings, "DOWNLOAD_THREADS", settings.DOWNLOAD_THREADS)
    observed = []

    class FakeAppService:
        def __init__(self):
            settings.DOWNLOAD_THREADS = 2

        def run(self, **kwargs):
            observed.append((settings.DOWNLOAD_THREADS, kwargs["cli_overrides"]))

    monkeypatch.setattr(main, "AppService", FakeAppService)

    main.run()

    assert observed == [(8, {"DOWNLOAD_THREADS": "8"})]


def test_root_folder_hyphenated_equals_alias(monkeypatch):
    import os
    import sys
    from py_stremio import main
    from py_stremio.components.configs.app_settings import settings

    monkeypatch.setattr(sys, "argv", ["py-stremio", "--root-folder=/tmp/alt-library"])
    monkeypatch.setattr(settings, "ROOT_FOLDER", settings.ROOT_FOLDER)
    monkeypatch.setattr(settings, "SERIES_FOLDER", settings.SERIES_FOLDER)
    monkeypatch.setattr(settings, "MOVIES_FOLDER", settings.MOVIES_FOLDER)
    monkeypatch.setitem(os.environ, "ROOT_FOLDER", os.environ.get("ROOT_FOLDER", ""))

    overrides = main._apply_cli_env_overrides()

    assert overrides == {"ROOT_FOLDER": "/tmp/alt-library"}
    assert settings.ROOT_FOLDER.as_posix() == "/tmp/alt-library"
    assert sys.argv == ["py-stremio"]


def test_show_config_applies_global_root_override_first(monkeypatch):
    import os
    import sys
    from py_stremio import main
    from py_stremio.components.configs.app_settings import settings

    monkeypatch.setattr(sys, "argv", ["py-stremio", "--root-folder=/tmp/config-root", "--show-config"])
    monkeypatch.setattr(settings, "ROOT_FOLDER", settings.ROOT_FOLDER)
    monkeypatch.setattr(settings, "SERIES_FOLDER", settings.SERIES_FOLDER)
    monkeypatch.setattr(settings, "MOVIES_FOLDER", settings.MOVIES_FOLDER)
    monkeypatch.setitem(os.environ, "ROOT_FOLDER", os.environ.get("ROOT_FOLDER", ""))
    printed = []
    monkeypatch.setattr(main, "_print_resolved_config", lambda: printed.append(settings.ROOT_FOLDER.as_posix()))

    main.run()

    assert printed == ["/tmp/config-root"]


def test_resolved_config_redacts_addon_url_secrets(monkeypatch, capsys):
    from py_stremio import main
    from py_stremio.components.configs.app_settings import settings

    monkeypatch.setattr(settings, "STREMIO_ADDON_URL", "https://addons.example/realdebrid/test-secret/manifest.json")
    monkeypatch.setattr(settings, "STREMIO_ADDON_URL_BASE", "https://addons.example/config?token=test-secret")

    main._print_resolved_config()
    output = capsys.readouterr().out

    assert "test-secret" not in output
    assert output.count("***REDACTED***") == 2
    assert "ALLDEBRID_API_KEY     = " in output
    assert "<unset}" not in output
