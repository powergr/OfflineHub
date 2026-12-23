"""
paths: where OfflineHub keeps its data.

Normally C:\\OfflineHub. The OFFLINEHUB_HOME environment variable overrides
it, so tests and demo runs can work in a throwaway folder and never touch a
real install.
"""

import ctypes
import os

BASE_DIR     = os.environ.get("OFFLINEHUB_HOME") or r"C:\OfflineHub"
MODULES_DIR  = os.path.join(BASE_DIR, "modules")
DOWNLOAD_DIR = os.path.join(BASE_DIR, "downloads")
SHARED_DIR   = os.path.join(BASE_DIR, "shared")
LOG_DIR      = os.path.join(BASE_DIR, "logs")
CONFIG_PATH  = os.path.join(BASE_DIR, "config.json")
STATS_PATH   = os.path.join(BASE_DIR, "usage_stats.json")


def installed_program() -> str | None:
    """
    The path of OfflineHub.exe, or None when run from source. Asks Windows,
    because the compiled program reports a python.exe in sys.executable.
    """
    buffer = ctypes.create_unicode_buffer(32768)
    ctypes.windll.kernel32.GetModuleFileNameW(None, buffer, len(buffer))
    name = os.path.basename(buffer.value).lower()
    return None if not name or name.startswith("python") else buffer.value
