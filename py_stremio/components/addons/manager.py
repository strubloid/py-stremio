"""Manager for searching registered Stremio addons."""
from concurrent.futures import ThreadPoolExecutor, as_completed
import threading
from typing import Callable

from .base import BaseAddon, UrlAddon
from .models import StreamInfo
from py_stremio.utils.cancellation import request_shutdown, shutdown_executor_now, shutdown_requested

SEARCH_CONCURRENCY = 10  # max parallel addon queries
INTERACTIVE_SEARCH_CONCURRENCY = 20


def _addon_url(addon: BaseAddon) -> str:
    """Return the clean addon URL to remember in configs.

    Runtime get_url(api_key) may embed RealDebrid keys or base64 configs.  Those
    URLs are only for requests; persisted server caches must stay clean so the
    key continues to live in .env only.
    """
    ref = getattr(addon, 'source_ref', None)
    if isinstance(ref, str) and ref:
        return ref
    try:
        return addon.get_url(None)
    except TypeError:
        return addon.get_url()


def video_providers(addons: list[BaseAddon], kind: str, video_id: str) -> list[BaseAddon]:
    from .stremio_directory import supports_stream

    return [addon for addon in addons
            if not isinstance(getattr(addon, 'manifest', None), dict)
            or supports_stream(addon.manifest, kind, video_id)]


class AddonManager:
    """Manager to handle multiple addons."""

    def __init__(self):
        self.addons: list[BaseAddon] = []

    def register(self, addon: BaseAddon):
        """Register an addon unless it has been disabled."""
        if not getattr(addon, "enabled", True):
            return
        self.addons.append(addon)

    def register_url(self, url: str):
        """Register an addon from URL."""
        self.addons.append(UrlAddon(url))

    def search_all(self, type_: str, id_: str, max_addons: int = 3) -> list[StreamInfo]:
        """Search registered addons for streams (stops at first success)."""
        for addon in video_providers(self.addons, type_, id_)[:max_addons]:
            chunks = self._try_addon(addon, type_, id_)
            if chunks:
                return chunks
        return []

    def search_all_addons_and_collect_working(
        self,
        type_: str,
        id_: str,
        on_progress: Callable[[int, int], None] | None = None,
    ) -> tuple[list[StreamInfo], list[str]]:
        """Search ALL addons concurrently and return streams + working addon URLs.

        ``on_progress`` (optional) is invoked as ``on_progress(done, total)``
        after each addon completes.  Callers use it to drive a per-episode
        stage indicator on the progress line (e.g. the ``T`` block in
        ``make_progress_printer``) instead of the old "Searching addons
        (X/Y)" spinner that used to be printed directly to stdout.
        """
        providers = video_providers(self.addons, type_, id_)
        if not providers:
            return [], []

        total = len(providers)
        done_count = 0

        working_addon_urls: list[str] = []
        all_streams: list[StreamInfo] = []
        result_lock = threading.Lock()

        executor = ThreadPoolExecutor(max_workers=SEARCH_CONCURRENCY)
        futures = {}
        # Stagger addon submission to avoid burst rate limits
        for i, addon in enumerate(providers):
            if i > 0 and i % 3 == 0:
                import time
                time.sleep(0.3)
            futures[executor.submit(self._try_addon, addon, type_, id_)] = addon
        try:
            for future in as_completed(futures):
                if shutdown_requested():
                    break
                done_count += 1
                if on_progress is not None:
                    try:
                        on_progress(done_count, total)
                    except Exception:
                        # A buggy progress callback must never abort the search.
                        pass

                addon = futures[future]
                try:
                    streams = future.result(timeout=20)
                except Exception as exc:
                    from py_stremio.components.errors.error_logger import log_error

                    log_error(
                        f"addon_timeout({addon.name})",
                        exc,
                        f"{type_}/{id_}",
                    )
                    streams = []
                if streams:
                    with result_lock:
                        addon_url = _addon_url(addon)
                        for stream in streams:
                            stream.addon_url = stream.addon_url or addon_url
                        all_streams.extend(streams)
                        if addon_url and addon_url not in working_addon_urls:
                            working_addon_urls.append(addon_url)
        except KeyboardInterrupt:
            request_shutdown()
            shutdown_executor_now(executor, futures.keys())
            raise
        else:
            executor.shutdown(wait=True)

        return all_streams, working_addon_urls

    def search_all_addons_incremental(
        self,
        type_: str,
        id_: str,
        on_result: Callable[[BaseAddon, list[StreamInfo], int, int, str], None],
    ) -> tuple[list[StreamInfo], list[str]]:
        """Search concurrently and report each addon as soon as it completes.

        Unlike the bulk downloader search, interactive lookups start their
        bounded worker pool without stagger delays and expose partial results.
        """
        providers = video_providers(self.addons, type_, id_)
        if not providers:
            return [], []

        all_streams: list[StreamInfo] = []
        working_addon_urls: list[str] = []
        futures = {}
        done_count = 0

        def _try_addon(addon: BaseAddon) -> tuple[list[StreamInfo], str]:
            try:
                return addon.get_streams(type_, id_), "complete"
            except Exception as exc:
                from py_stremio.components.errors import report_error

                report_error(context=f"try_addon({addon.name})", exception=exc, url=f"{type_}/{id_}")
                return [], "error"

        executor = ThreadPoolExecutor(max_workers=min(len(providers), INTERACTIVE_SEARCH_CONCURRENCY))
        try:
            for addon in providers:
                futures[executor.submit(_try_addon, addon)] = addon

            for future in as_completed(futures):
                addon = futures[future]
                try:
                    streams, status = future.result()
                except Exception as exc:
                    from py_stremio.components.errors import report_error

                    report_error(context=f"try_addon({addon.name})", exception=exc, url=f"{type_}/{id_}")
                    streams, status = [], "error"
                done_count += 1
                addon_url = _addon_url(addon)
                for stream in streams:
                    stream.addon_url = stream.addon_url or addon_url
                all_streams.extend(streams)
                if streams and addon_url and addon_url not in working_addon_urls:
                    working_addon_urls.append(addon_url)
                try:
                    on_result(addon, streams, done_count, len(providers), status)
                except Exception:
                    pass
        except KeyboardInterrupt:
            request_shutdown()
            shutdown_executor_now(executor, futures.keys())
            raise
        else:
            executor.shutdown(wait=True)

        return all_streams, working_addon_urls

    def _try_addon(self, addon: BaseAddon, type_: str, id_: str) -> list[StreamInfo]:
        """Query one addon — returns streams or empty list."""
        try:
            return addon.get_streams(type_, id_)
        except Exception as exc:
            from py_stremio.components.errors.error_logger import log_error

            log_error(f"try_addon({addon.name})", exc, f"{type_}/{id_}")
            return []

    def search_until_found(self, type_: str, id_: str) -> list[StreamInfo]:
        """Search addons until streams are found."""
        return self.search_all(type_, id_, max_addons=len(self.addons))


def load_addons_from_file(filepath: str | None = None) -> list[str]:
    """Load addon URLs from file."""
    from .factory import load_addons_from_file as load
    return load(filepath)


def create_addon_manager() -> AddonManager:
    """Create and configure addon manager with all available addons."""
    from .factory import create_addon_manager as create
    return create()


def search_addons(type_: str, id_: str, max_addons: int = 3) -> list[StreamInfo]:
    """Search all addons for streams."""
    from .factory import search_addons as search
    return search(type_, id_, max_addons)


def create_addon_manager_from_urls(urls: list[str]) -> AddonManager:
    """Create addon manager from specific URLs."""
    from .factory import create_addon_manager_from_urls as create
    return create(urls)
