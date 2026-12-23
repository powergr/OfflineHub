"""
ModuleManager: install, list, remove, and open content modules.

No subprocesses. `zim` modules are opened in-process via ZimReader (libzim),
`mbtiles` modules are read in-process by TileServer (sqlite), `llm` modules
are opened in-process via LLMEngine (onnxruntime-genai), and `pdf` modules
(a teacher's own uploaded material) are opened in-process via PdfReader
(pypdf). There is no vendor binary of any kind involved.
"""

import glob
import json
import logging
import os
import shutil
import sqlite3
import threading
import time
from datetime import date
from shutil import copy2, rmtree

from core.paths import BASE_DIR, MODULES_DIR
from core.pdf_reader import PdfReader
from core.registry import ContentRegistry
from core.zim_reader import ZimReader

logger = logging.getLogger(__name__)


def _detect_mbtiles_format(path: str) -> str:
    """
    Reads the real "vector" vs "raster" split straight from the .mbtiles
    file's own metadata table ("format": "pbf" for vector, "png"/"jpg"/
    "webp" for raster - required by the MBTiles spec), instead of guessing
    from the filename. Confirmed live to matter: the old filename-substring
    guess ("vector" in the name -> vector, else raster) tagged real vector
    files as raster whenever the filename didn't happen to contain the word
    "vector," which made the portal request the wrong tile endpoint and
    render a blank map with no error. Defaults to "raster" if the file has
    no readable metadata table at all.
    """
    try:
        conn = sqlite3.connect(path)
        try:
            row = conn.execute(
                "SELECT value FROM metadata WHERE name = 'format'"
            ).fetchone()
        finally:
            conn.close()
    except sqlite3.Error:
        return "raster"
    return "vector" if row and row[0] == "pbf" else "raster"


VALID_TYPES = {"zim", "mbtiles", "llm", "pdf"}


def _resolve_module_dir(folder: str) -> str:
    """
    Resolves `folder` to a real path under MODULES_DIR, refusing anything
    that would escape it. Security-critical: `folder` comes straight from
    a URL path segment (module_id) on routes core/blueprints/portal.py's
    own docstring describes as having no authentication at all. Only "/"
    is a URL path separator, so a single route segment can legally contain
    a literal ".." or a backslash - and on Windows, os.path.join treats a
    backslash as a real path separator, so an unchecked folder like
    "..\\..\\Users\\name\\Documents" resolves straight outside MODULES_DIR.
    Checking the resolved real path is still inside MODULES_DIR catches
    every variant of that (relative ".." components, absolute paths, and
    backslash-smuggling) in one place, rather than trying to blocklist
    individual characters.
    """
    candidate = os.path.realpath(os.path.join(MODULES_DIR, folder))
    base = os.path.realpath(MODULES_DIR)
    if candidate != base and not candidate.startswith(base + os.sep):
        raise ValueError(f"Invalid module id: {folder!r}")
    return candidate


class ModuleManager:

    def __init__(self, registry: ContentRegistry):
        self.registry = registry
        self._llm_loaded_module: str | None = None
        self._llm_lock = threading.Lock()
        self._llm_last_used = 0.0

    def unload_idle_llm(self, idle_seconds: int = 900) -> bool:
        """Frees the helper's memory once it has sat unused for a while."""
        with self._llm_lock:
            folder = self._llm_loaded_module
            if not folder or time.monotonic() - self._llm_last_used < idle_seconds:
                return False
            engine = self.registry.get_handle(folder)
            if engine is not None and getattr(engine, "busy", False):
                return False
            self.registry.unload(folder)
            self._llm_loaded_module = None
            return True

    # ── Listing ───────────────────────────────────────────────────────────────

    def list_modules(self) -> list[tuple[str, dict]]:
        results = []
        if not os.path.isdir(MODULES_DIR):
            return results
        for folder in sorted(os.listdir(MODULES_DIR)):
            mod_dir = os.path.join(MODULES_DIR, folder)
            if folder.startswith(".") or not os.path.isdir(mod_dir):
                continue
            manifest_path = os.path.join(mod_dir, "manifest.json")
            if os.path.exists(manifest_path):
                try:
                    with open(manifest_path, encoding="utf-8") as f:
                        data = json.load(f)
                    results.append((folder, data))
                    continue
                except Exception as e:
                    logger.warning(
                        "Module '%s' has an unreadable manifest.json (%s) - "
                        "attempting to reconstruct it from its actual content", folder, e
                    )
            # No manifest.json at all, or one that failed to parse. Confirmed
            # live to happen for a real reason, not just a theoretical edge
            # case: an uninstall that caught the app with a module's
            # .mbtiles connection still open deleted manifest.json (a tiny
            # file, never held open) while the locked .mbtiles data file
            # itself survived. Without this, a folder full of real,
            # perfectly good content just silently vanishes from every
            # listing - which is exactly what a reinstalled app showed the
            # admin: two real map files sitting right there on disk, and
            # "no maps installed" in the UI. Reconstruct + persist a
            # manifest from whatever content is actually still there,
            # rather than losing the module a second time.
            data = _reconstruct_manifest(folder, mod_dir)
            if data is not None:
                results.append((folder, data))
            else:
                logger.warning("Skipping module '%s': no manifest.json and no recognizable content", folder)
        return results

    def get_manifest(self, folder: str) -> dict | None:
        try:
            mod_dir = _resolve_module_dir(folder)
        except ValueError:
            return None
        manifest_path = os.path.join(mod_dir, "manifest.json")
        if not os.path.exists(manifest_path):
            return None
        with open(manifest_path, encoding="utf-8") as f:
            return json.load(f)

    # ── Install: raw file / zip / catalogue download ────────────────────────────

    def install_from_raw_file(self, filepath: str):
        """MAGIC INSTALLER: a raw .zim / .mbtiles / .pdf file -> folder + manifest."""
        filename = os.path.basename(filepath)
        basename, ext = os.path.splitext(filename)
        ext = ext.lower()

        if ext not in (".zim", ".mbtiles", ".pdf"):
            raise ValueError(f"Unsupported file type '{ext}'. Please select a .zim, .mbtiles, or .pdf file.")

        mod_type = {".zim": "zim", ".mbtiles": "mbtiles", ".pdf": "pdf"}[ext]

        clean_name = basename.replace("_", " ").title()

        emoji = "📦"
        lower_name = basename.lower()
        if "wikipedia" in lower_name: emoji = "📚"
        elif "gutenberg" in lower_name: emoji = "📖"
        elif "khan" in lower_name: emoji = "🎓"
        elif ext == ".mbtiles": emoji = "🗺️"
        elif ext == ".pdf": emoji = "📄"

        safe_name = _safe_name(basename)
        dest_dir = os.path.join(MODULES_DIR, safe_name)
        if os.path.exists(dest_dir):
            raise FileExistsError(f"Module '{safe_name}' is already installed.")

        content_dir = os.path.join(dest_dir, "content")
        os.makedirs(content_dir, exist_ok=True)

        dest_file = os.path.join(content_dir, filename)
        shutil.move(filepath, dest_file)

        manifest = {
            "name": clean_name,
            "emoji": emoji,
            "type": mod_type,
            "description": f"Imported automatically from {filename}",
        }
        if mod_type == "mbtiles":
            manifest["format"] = _detect_mbtiles_format(dest_file)

        with open(os.path.join(dest_dir, "manifest.json"), "w", encoding="utf-8") as f:
            json.dump(manifest, f, indent=2)

        self.open_module(safe_name, manifest)

    def install_from_zip(self, zip_path: str):
        """Extracts a ZIP (manifest.json + content/) and installs the module."""
        import tempfile
        import zipfile

        with tempfile.TemporaryDirectory() as temp_dir:
            with zipfile.ZipFile(zip_path, "r") as zip_ref:
                _safe_extract(zip_ref, temp_dir)

            manifest_dir = None
            for root, _dirs, files in os.walk(temp_dir):
                if "manifest.json" in files:
                    manifest_dir = root
                    break
            if not manifest_dir:
                raise FileNotFoundError("Invalid ZIP: 'manifest.json' not found inside.")

            manifest_path = os.path.join(manifest_dir, "manifest.json")
            try:
                with open(manifest_path, encoding="utf-8") as f:
                    data = json.load(f)
            except Exception as e:
                raise ValueError(f"manifest.json is corrupted or invalid JSON. Error: {e}")

            mod_type = data.get("type", "zim")
            if mod_type not in VALID_TYPES:
                raise ValueError(
                    f"Unknown module type '{mod_type}'. Must be one of: {', '.join(sorted(VALID_TYPES))}."
                )

            safe_name = _safe_name(data.get("name", "Custom Module"))
            dest = os.path.join(MODULES_DIR, safe_name)
            if os.path.exists(dest):
                raise FileExistsError(f"Module '{safe_name}' is already installed.")

            shutil.copytree(manifest_dir, dest)
            self.open_module(safe_name, data)

    # A downloaded file is MOVED into place, never copied, so it sits on disk
    # once. The new install is prepared beside the old one and swapped in only
    # when it is complete: a failure leaves the old content untouched.

    def install_from_download(self, key: str, item: dict, downloaded_path: str,
                              replace: bool = False, before_swap=None):
        """
        A single-file catalogue download (ZIM) finished. Install it as a
        module. `item["url"]` (the exact resolved download URL used) is
        recorded as the manifest's "source_url"; the update check compares it
        with the address Kiwix currently publishes. `replace=True` (the
        "update" flow) swaps out an existing install of the same key.
        `before_swap(key)` lets the caller release anything else holding the
        old files open.
        """
        manifest = {
            "name":        item["name"],
            "emoji":       item["emoji"],
            "type":        "zim",
            "description": item.get("description", ""),
            "source_url":  item.get("url"),
        }
        for field in ("opds_name", "opds_flavour", "lang", "shelf"):
            if item.get(field):
                manifest[field] = item[field]
        self._install_single_file(key, manifest, downloaded_path, replace, before_swap)

    def install_map_from_download(self, key: str, item: dict, downloaded_path: str,
                                  replace: bool = False, before_swap=None,
                                  build_date: str | None = None):
        """A catalogue map (mbtiles) finished - install it as a module.
        build_date says which daily build it was cut from, if it was."""
        manifest = {
            "name":        item["name"],
            "emoji":       item["emoji"],
            "type":        "mbtiles",
            "format":      _detect_mbtiles_format(downloaded_path),
            "description": item.get("description", ""),
            "source_url":  item.get("url"),
        }
        if build_date:
            manifest.update(source="protomaps_daily_build", build_date=build_date)
        self._install_single_file(key, manifest, downloaded_path, replace, before_swap)

    def install_extracted_map(self, iso: str, name: str, mbtiles_path: str,
                              replace: bool = False, before_swap=None,
                              build_date: str | None = None) -> str:
        """
        A country map (core/map_extract.py's extraction from Protomaps' daily
        build) finished - install it as a module. Uses a "country_<iso>" key,
        distinct from the old curated "map_<region>" keys. Returns the key.
        """
        key = f"country_{iso.lower()}"
        manifest = {
            "name":        f"Map: {name}",
            "emoji":       "🗺️",
            "type":        "mbtiles",
            "format":      _detect_mbtiles_format(mbtiles_path),
            "description": f"Self-serve extract of {name} from Protomaps' daily basemap build.",
            "source":      "protomaps_daily_build",
            "iso":         iso,
            "build_date":  build_date or date.today().strftime("%Y%m%d"),
        }
        self._install_single_file(key, manifest, mbtiles_path, replace, before_swap,
                                  filename=f"{key}.mbtiles")
        return key

    def _install_single_file(self, key, manifest, source_path, replace, before_swap,
                             filename=None):
        mod_dir = os.path.join(MODULES_DIR, key)
        if os.path.exists(mod_dir) and not replace:
            raise FileExistsError(
                f"'{key}' is already installed. Remove it first if you want to replace it."
            )

        os.makedirs(MODULES_DIR, exist_ok=True)
        # Dot-folders are skipped by list_modules(), so a half-built install
        # never shows up.
        staging = os.path.join(MODULES_DIR, f".new-{key}")
        retired = os.path.join(MODULES_DIR, f".old-{key}")
        rmtree(staging, ignore_errors=True)
        rmtree(retired, ignore_errors=True)
        os.makedirs(os.path.join(staging, "content"))
        staged_file = os.path.join(staging, "content", filename or os.path.basename(source_path))

        try:
            shutil.move(source_path, staged_file)
            with open(os.path.join(staging, "manifest.json"), "w", encoding="utf-8") as f:
                json.dump(manifest, f, indent=2)

            if os.path.exists(mod_dir):
                self.registry.unload(key)
                if before_swap:
                    before_swap(key)
                try:
                    os.rename(mod_dir, retired)
                except OSError as exc:
                    raise RuntimeError(
                        "The old copy is in use right now, so it was kept. "
                        "Try the update again in a moment."
                    ) from exc
                try:
                    os.rename(staging, mod_dir)
                except OSError:
                    os.rename(retired, mod_dir)
                    raise
                rmtree(retired, ignore_errors=True)
            else:
                os.rename(staging, mod_dir)
        except BaseException:
            # Hand the download back so a retry does not fetch it again.
            if os.path.exists(staged_file) and not os.path.exists(source_path):
                shutil.move(staged_file, source_path)
            rmtree(staging, ignore_errors=True)
            raise

        self.open_module(key, manifest)

    def install_llm_from_download(self, key: str, item: dict, downloaded_dir: str,
                                  replace: bool = False):
        """A multi-file LLM model download finished. Install it as an llm module."""
        mod_dir = os.path.join(MODULES_DIR, key)
        if os.path.exists(mod_dir):
            if not replace:
                raise FileExistsError(
                    f"'{key}' is already installed. Remove it first if you want to replace it."
                )
            self.remove(key)
        content_dir = os.path.join(mod_dir, "content")
        os.makedirs(mod_dir, exist_ok=True)

        if downloaded_dir != content_dir:
            shutil.move(downloaded_dir, content_dir)

        manifest = {
            "name":        item["name"],
            "emoji":       item.get("emoji", "🤖"),
            "type":        "llm",
            "description": item.get("description", ""),
            "revision":    item.get("revision"),
        }
        with open(os.path.join(mod_dir, "manifest.json"), "w", encoding="utf-8") as f:
            json.dump(manifest, f, indent=2)

        self.registry.register(key, "llm")

    # ── Remove ────────────────────────────────────────────────────────────────

    def remove(self, folder: str):
        """
        Removes an installed module by name (not a caller-supplied path) -
        resolved internally via `_resolve_module_dir`, the same
        traversal-safe helper the getters use, so a bad `folder` value
        can't end up deleting something outside MODULES_DIR here either.
        Callers only ever need to know the module's key, not construct a
        filesystem path themselves.
        """
        mod_dir = _resolve_module_dir(folder)
        self.registry.unload(folder)
        if folder == self._llm_loaded_module:
            self._llm_loaded_module = None
        rmtree(mod_dir)

    # ── Open (in-process, no subprocess) ─────────────────────────────────────

    def open_module(self, folder: str, data: dict):
        """Validate + register a module right after install so the admin UI
        can immediately show it as loaded rather than waiting for first use."""
        mod_type = data.get("type")
        path = os.path.join(MODULES_DIR, folder)

        if mod_type == "zim":
            self.get_zim_reader(folder)
        elif mod_type == "mbtiles":
            mbtiles = glob.glob(os.path.join(path, "**", "*.mbtiles"), recursive=True)
            if not mbtiles:
                self.registry.mark_error(folder, "No .mbtiles file found in module folder.")
            else:
                self.registry.register(folder, "mbtiles")
        elif mod_type == "llm":
            self.registry.register(folder, "llm")
        elif mod_type == "pdf":
            self.get_pdf_reader(folder)
        else:
            self.registry.mark_error(folder, f"Unknown module type: '{mod_type}'")

    def get_pdf_reader(self, folder: str) -> PdfReader:
        """Return the cached PdfReader for `folder`, opening it on first use."""
        existing = self.registry.get_handle(folder)
        if existing is not None:
            return existing

        path = _resolve_module_dir(folder)
        pdfs = glob.glob(os.path.join(path, "**", "*.pdf"), recursive=True)
        if not pdfs:
            self.registry.mark_error(folder, "No .pdf file found in module folder.")
            raise FileNotFoundError(f"No .pdf file found for module '{folder}'.")

        try:
            reader = PdfReader(pdfs[0])
        except Exception as e:
            self.registry.mark_error(folder, str(e))
            raise

        self.registry.register(folder, "pdf", handle=reader)
        return reader

    def get_zim_reader(self, folder: str) -> ZimReader:
        """Return the cached ZimReader for `folder`, opening it on first use."""
        existing = self.registry.get_handle(folder)
        if existing is not None:
            return existing

        path = _resolve_module_dir(folder)
        zims = glob.glob(os.path.join(path, "**", "*.zim"), recursive=True)
        if not zims:
            self.registry.mark_error(folder, "No .zim file found in module folder.")
            raise FileNotFoundError(f"No .zim file found for module '{folder}'.")

        try:
            reader = ZimReader(zims[0])
        except Exception as e:
            self.registry.mark_error(folder, str(e))
            raise

        self.registry.register(folder, "zim", handle=reader)
        return reader

    def get_llm_engine(self, folder: str):
        """
        Return the cached LLMEngine for `folder`, loading it on first use.
        Only one LLM model is kept resident at a time. Loading a different
        one unloads whichever was previously loaded.

        The whole check-existing/unload-previous/load-new sequence runs
        under `_llm_lock`. Without it, two Flask threads requesting two
        different chat modules at nearly the same moment could both pass
        the initial "existing is None" check before either one records
        which module is now loaded, so both would load a full multi-GB
        model concurrently - defeating the single-resident-model design
        this method's own docstring describes, and leaking whichever
        engine's registry.register() call loses the race.
        """
        from core.llm_engine import LLMEngine  # imported lazily: heavy dependency

        self._llm_last_used = time.monotonic()
        existing = self.registry.get_handle(folder)
        if existing is not None:
            return existing

        with self._llm_lock:
            # Re-check now that we hold the lock - another thread may have
            # already loaded exactly this module while we were waiting.
            existing = self.registry.get_handle(folder)
            if existing is not None:
                return existing

            if self._llm_loaded_module and self._llm_loaded_module != folder:
                self.registry.unload(self._llm_loaded_module)

            mod_dir = _resolve_module_dir(folder)
            path = os.path.join(mod_dir, "content")
            try:
                engine = LLMEngine(path)
                engine.load()
            except Exception as e:
                self.registry.mark_error(folder, str(e))
                raise

            self.registry.register(folder, "llm", handle=engine)
            self._llm_loaded_module = folder
            return engine


# ── Utility ───────────────────────────────────────────────────────────────────

def _safe_extract(zip_ref, dest_dir: str):
    """
    zipfile.ZipFile.extractall() does not guard against "zip slip": a member
    named e.g. "../../Windows/System32/evil.dll" or an absolute path extracts
    outside dest_dir (os.path.join silently discards the first argument when
    the second is absolute, which is exactly how an absolute-path member
    escapes too). Manual Install explicitly accepts ZIPs uploaded from any
    device on the hotspot, so a crafted "content pack" is a real path here,
    not a theoretical one - reject any member that resolves outside dest_dir
    before extracting anything.
    """
    dest_root = os.path.realpath(dest_dir)
    for member in zip_ref.namelist():
        target = os.path.realpath(os.path.join(dest_dir, member))
        if target != dest_root and not target.startswith(dest_root + os.sep):
            raise ValueError(f"Refusing to extract '{member}': escapes the destination folder.")
    zip_ref.extractall(dest_dir)


def _safe_name(raw: str) -> str:
    return "".join(c if c.isalnum() or c in (" ", "-", "_") else "_" for c in raw).strip()


def _reconstruct_manifest(folder: str, mod_dir: str) -> dict | None:
    """
    Rebuilds a manifest.json from whatever real content is still sitting in
    `mod_dir`, and persists it so this only has to happen once per folder.
    Returns None if there's nothing recognizable to recover (an empty or
    genuinely unrelated folder), in which case the caller still skips it.

    Prefers real, known-good data over a guess wherever one is available:
    - A "country_<iso>" folder (core/map_extract.py's self-serve extractor)
      gets its exact original name/description/emoji reconstructed from the
      bundled country list and _detect_mbtiles_format(), matching
      ModuleManager.install_extracted_map() exactly, not approximated.
    - A folder whose key matches a live catalogue entry (Kiwix ZIM, curated
      map pack, or LLM model - core/downloader.py) gets that entry's real
      name/emoji/description back, the same way it would look if installed
      fresh today.
    - Anything else falls back to a title-cased folder name, same heuristic
      install_from_raw_file() already uses for a manually-dropped-in file.
    """
    mbtiles = glob.glob(os.path.join(mod_dir, "**", "*.mbtiles"), recursive=True)
    zims = glob.glob(os.path.join(mod_dir, "**", "*.zim"), recursive=True)
    pdfs = glob.glob(os.path.join(mod_dir, "**", "*.pdf"), recursive=True)
    has_llm_content = os.path.isdir(os.path.join(mod_dir, "content")) and bool(
        os.listdir(os.path.join(mod_dir, "content"))
    ) and not mbtiles and not zims and not pdfs
    if not mbtiles and not zims and not pdfs and not has_llm_content:
        return None

    if folder.startswith("country_") and mbtiles:
        from core.map_extract import load_countries
        iso = folder[len("country_"):].upper()
        try:
            country_name = load_countries()[iso][0]
        except (FileNotFoundError, KeyError):
            country_name = folder[len("country_"):].replace("_", " ").title()
        manifest = {
            "name":        f"Map: {country_name}",
            "emoji":       "🗺️",
            "type":        "mbtiles",
            "format":      _detect_mbtiles_format(mbtiles[0]),
            "description": f"Self-serve extract of {country_name} from Protomaps' daily basemap build.",
            "source":      "protomaps_daily_build",
            "iso":         iso.lower(),
        }
    else:
        from core.downloader import CATALOGUE, LLM_CATALOGUE, MAPS_CATALOGUE, RETIRED_MAP_NAMES
        catalogue_item = CATALOGUE.get(folder) or MAPS_CATALOGUE.get(folder) or LLM_CATALOGUE.get(folder)
        name = catalogue_item["name"] if catalogue_item else (
            RETIRED_MAP_NAMES.get(folder) or folder.replace("_", " ").title())
        description = catalogue_item.get("description", "") if catalogue_item else (
            "Recovered module: manifest.json was missing or unreadable, "
            "rebuilt from the content still on disk."
        )
        if mbtiles:
            manifest = {
                "name": name, "emoji": catalogue_item["emoji"] if catalogue_item else "🗺️",
                "type": "mbtiles", "format": _detect_mbtiles_format(mbtiles[0]), "description": description,
            }
        elif zims:
            manifest = {
                "name": name, "emoji": catalogue_item["emoji"] if catalogue_item else "📚",
                "type": "zim", "description": description,
            }
        elif pdfs:
            manifest = {
                "name": name, "emoji": catalogue_item["emoji"] if catalogue_item else "📄",
                "type": "pdf", "description": description,
            }
        else:
            manifest = {
                "name": name, "emoji": catalogue_item["emoji"] if catalogue_item else "🤖",
                "type": "llm", "description": description,
            }

    try:
        with open(os.path.join(mod_dir, "manifest.json"), "w", encoding="utf-8") as f:
            json.dump(manifest, f, indent=2)
        logger.warning("Reconstructed manifest.json for module '%s' from its content", folder)
    except Exception:
        logger.exception("Could not persist reconstructed manifest.json for '%s'", folder)

    return manifest
