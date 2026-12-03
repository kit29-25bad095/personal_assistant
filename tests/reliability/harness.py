"""Isolated test harness, benchmark utilities, and local HTTP fault server for Phase T13."""

from __future__ import annotations

import os
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, Optional

import psutil

from jarvis.config import JarvisConfig


def make_isolated_config(tmp_dir: str | Path, *, require_confirmation: bool = True) -> JarvisConfig:
    """Create a strictly isolated, offline-safe JarvisConfig inside tmp_dir."""
    root = Path(tmp_dir)
    approved = root / "approved_workspace"
    approved.mkdir(parents=True, exist_ok=True)
    return JarvisConfig(
        db_path=root / "jarvis_rel.db",
        llm_provider="mock",
        ollama_base_url="http://127.0.0.1:19999",
        ollama_model="mock-offline",
        memory_semantic_enabled=False,
        integrations_approved_dirs_str=str(approved),
        n8n_enabled=False,
        require_confirmation=require_confirmation,
    )


def sample_process_metrics() -> Dict[str, Any]:
    """Capture current process RSS MB, CPU%, and active thread count."""
    proc = psutil.Process(os.getpid())
    return {
        "rss_mb": round(proc.memory_info().rss / (1024.0 * 1024.0), 3),
        "cpu_percent": round(proc.cpu_percent(interval=None), 2),
        "active_threads": threading.active_count(),
        "timestamp": time.perf_counter(),
    }


@contextmanager
def local_fault_http_server(
    handler_fn: Callable[[BaseHTTPRequestHandler], None],
) -> Iterator[str]:
    """Run a deterministic local loopback HTTP server on an ephemeral port and clean up."""

    class _DynamicHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            handler_fn(self)

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length > 0:
                _ = self.rfile.read(length)
            handler_fn(self)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), _DynamicHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True, name=f"FaultHTTP_{port}")
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)
