"""Print an HTML page to PDF with a Chromium-family browser (Chrome, Edge or Chromium).

The teacher's guide is laid out as an HTML page with print CSS, then printed by the browser in
headless mode. Browsers lay out every script correctly (Bengali, Hindi, Tamil, Arabic...),
hyphenate, keep figures with their captions and put running headers and page numbers in the
page margins, so the PDF reads like a printed book rather than a generated report.

Which browser is used, in order:

1. ``PDF_BROWSER_PATH`` from the settings, if set;
2. Microsoft Edge or Google Chrome in their usual places (Edge ships with every Windows 10/11);
3. ``chromium`` / ``google-chrome`` / ``microsoft-edge`` on the PATH (Linux servers);
4. the Chromium that ``playwright install chromium`` downloads.

If none is found, or printing fails, callers fall back to the built-in ReportLab layout, so a
lesson never fails because of the PDF engine.
"""

from __future__ import annotations

import glob
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from functools import lru_cache
from pathlib import Path

from app.core.config import settings

logger = logging.getLogger(__name__)

# Each print starts a browser process; a small limit keeps memory use predictable on a server.
_SLOTS = threading.BoundedSemaphore(2)


class BrowserPdfError(RuntimeError):
    """The page could not be printed (no browser, timeout or browser error)."""


def _windows_candidates() -> list[str]:
    roots = [os.environ.get(name) for name in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
    names = (
        r"Microsoft\Edge\Application\msedge.exe",
        r"Google\Chrome\Application\chrome.exe",
        r"Chromium\Application\chrome.exe",
    )
    return [str(Path(root) / name) for root in roots if root for name in names]


def _mac_candidates() -> list[str]:
    return [
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        "/Applications/Chromium.app/Contents/MacOS/Chromium",
    ]


def _playwright_candidates() -> list[str]:
    roots = [os.environ.get("PLAYWRIGHT_BROWSERS_PATH"), str(Path.home() / ".cache" / "ms-playwright"),
             str(Path(os.environ.get("LOCALAPPDATA", "")) / "ms-playwright"), "/opt/pw-browsers"]
    patterns = ("chromium-*/chrome-linux*/chrome", "chromium-*/chrome-win*/chrome.exe",
                "chromium-*/chrome-mac*/Chromium.app/Contents/MacOS/Chromium")
    found: list[str] = []
    for root in roots:
        if root and Path(root).is_dir():
            for pattern in patterns:
                found += sorted(glob.glob(str(Path(root) / pattern)), reverse=True)
    return found


@lru_cache(maxsize=1)
def find_browser() -> str | None:
    """Path of a Chromium-family browser that can print PDFs, or None."""
    configured = (getattr(settings, "pdf_browser_path", None) or "").strip().strip('"')
    if configured:
        return configured if Path(configured).exists() else None
    candidates: list[str] = []
    if sys.platform.startswith("win"):
        candidates += _windows_candidates()
    elif sys.platform == "darwin":
        candidates += _mac_candidates()
    for name in ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable",
                 "microsoft-edge", "microsoft-edge-stable", "msedge", "chrome"):
        path = shutil.which(name)
        if path:
            candidates.append(path)
    candidates += _playwright_candidates()
    return next((path for path in candidates if Path(path).is_file()), None)


def browser_available() -> bool:
    return find_browser() is not None


def html_to_pdf(html_file: Path, pdf_file: Path, *, timeout: float | None = None) -> Path:
    """Print a local HTML file to PDF. Raises BrowserPdfError on any problem."""
    browser = find_browser()
    if not browser:
        raise BrowserPdfError("No Chrome, Edge or Chromium browser was found.")
    timeout = timeout or float(getattr(settings, "pdf_browser_timeout_seconds", 90))
    pdf_file.parent.mkdir(parents=True, exist_ok=True)
    if pdf_file.exists():
        pdf_file.unlink()
    # ignore_cleanup_errors: on Windows the browser can hold profile files for a moment after exit.
    with _SLOTS, tempfile.TemporaryDirectory(prefix="pdf-profile-", ignore_cleanup_errors=True) as profile:
        command = [
            browser,
            "--headless=new",
            "--disable-gpu",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-extensions",
            "--disable-sync",
            "--disable-background-networking",
            "--disable-component-update",
            "--disable-default-apps",
            "--mute-audio",
            "--hide-scrollbars",
            "--allow-file-access-from-files",
            "--run-all-compositor-stages-before-draw",
            "--virtual-time-budget=15000",  # lets fonts and pictures finish loading
            "--no-pdf-header-footer",
            "--print-to-pdf-no-header",  # the same option in browsers older than version 120
            f"--user-data-dir={profile}",
            f"--print-to-pdf={pdf_file}",
            html_file.resolve().as_uri(),
        ]
        if sys.platform.startswith("linux") and hasattr(os, "geteuid") and os.geteuid() == 0:
            command.insert(1, "--no-sandbox")  # Chrome refuses to start as root otherwise
        try:
            completed = subprocess.run(  # noqa: S603 - fixed arguments, no shell
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=timeout,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except subprocess.TimeoutExpired as exc:
            raise BrowserPdfError("The browser took too long to print the guide.") from exc
        except OSError as exc:
            raise BrowserPdfError(f"The browser could not be started: {exc}") from exc
    if not pdf_file.exists() or pdf_file.stat().st_size < 1000:
        detail = completed.stderr.decode("utf-8", "replace")[-400:]
        raise BrowserPdfError(f"The browser did not write the PDF (exit {completed.returncode}). {detail}")
    return pdf_file


def set_pdf_properties(pdf_file: Path, *, title: str, author: str, subject: str) -> None:
    """Replace the browser's own Creator/Producer with the document's details."""
    from pypdf import PdfReader, PdfWriter

    reader = PdfReader(str(pdf_file))
    writer = PdfWriter(clone_from=reader)
    writer.metadata = None
    writer.add_metadata({
        "/Title": title,
        "/Author": author,
        "/Subject": subject,
        "/Creator": author,
        "/Producer": author,
    })
    temporary = pdf_file.with_suffix(".tmp.pdf")
    with temporary.open("wb") as handle:
        writer.write(handle)
    temporary.replace(pdf_file)
