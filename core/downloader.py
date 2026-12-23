"""
Downloader: resumable HTTP downloads with progress callbacks and checksum
verification, plus live resolution of current Kiwix ZIM download URLs.

Kiwix rotates dated snapshot filenames and deletes old ones (e.g.
wikipedia_en_all_mini_2025-12.zim eventually 404s once a newer snapshot
replaces it), so URLs are resolved live against Kiwix's OPDS v2 catalog
(https://library.kiwix.org/catalog/v2/entries) instead of being hardcoded.
"""

import errno
import hashlib
import logging
import os
import re
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
import xml.etree.ElementTree as ET
from typing import Callable

import requests

from core.paths import BASE_DIR, DOWNLOAD_DIR, MODULES_DIR

logger = logging.getLogger(__name__)

os.makedirs(DOWNLOAD_DIR, exist_ok=True)

CATALOG_URL = "https://library.kiwix.org/catalog/v2/entries"
_ATOM_NS = "{http://www.w3.org/2005/Atom}"
_ACQUISITION_REL = "http://opds-spec.org/acquisition/open-access"

# ── Curated "quick start" content ────────────────────────────────────────────
# Only metadata + how-to-find-it lives here. The actual download URL, size,
# and checksum are resolved live via resolve_catalogue_entry() so this never
# goes stale the way a hardcoded filename does. Khan Academy is deliberately
# not curated here: the Kiwix library now only publishes a single ~180GB
# "all" ZIM for it (no small subject-specific version exists anymore),
# unreasonable as a "quick start" button. Use search_catalogue() instead to
# let the admin browse the live library and see real sizes before choosing.

# Groups Quick Start's now-23 entries into admin-facing category tabs
# (templates/admin/_download_panel.html) instead of one long flat list.
# Order here is the tab display order.
CATEGORIES: list[tuple[str, str]] = [
    ("reference",   "download_panel.category_reference"),
    ("languages",   "download_panel.category_languages"),
    ("subjects",    "download_panel.category_subjects"),
    ("programming", "download_panel.category_programming"),
    ("more",        "download_panel.category_more"),
]

CATALOGUE: dict[str, dict] = {
    "wikipedia_en_mini": {
        "name":        "Wikipedia (English, Mini)",
        "emoji":       "📚",
        "description": "All Wikipedia articles, short introductions only, no pictures.",
        "opds_name":   "wikipedia_en_all",
        "opds_flavour": "mini",
        "category":    "reference",
        "server":      "zim",
    },
    "gutenberg_lcc_l": {
        "name":        "Project Gutenberg (Education)",
        "emoji":       "📖",
        "description": "Classic books about teaching and education (LCC class L).",
        "opds_name":   "gutenberg_en_lcc-l",
        "opds_flavour": None,
        "category":    "reference",
        "server":      "zim",
    },
    "vikidia_en": {
        "name":        "Vikidia",
        "emoji":       "🧒",
        "description": "A kids' encyclopedia written for ~8-13 year olds.",
        "opds_name":   "vikidia_en_all",
        "opds_flavour": "maxi",
        "category":    "reference",
        "server":      "zim",
    },
    "wikipedia_en_simple": {
        "name":        "Wikipedia (Simple English)",
        "emoji":       "🔤",
        "description": "Simplified vocabulary and shorter sentences, good for younger or ESL readers.",
        "opds_name":   "wikipedia_en-simple_all",
        "opds_flavour": "mini",
        "category":    "reference",
        "server":      "zim",
    },
    "phet_simulations": {
        "name":        "PhET Interactive Simulations",
        "emoji":       "🧪",
        "description": "Free interactive science & math simulations from University of Colorado Boulder.",
        "opds_name":   "phet_en_all",
        "opds_flavour": None,
        "category":    "subjects",
        "server":      "zim",
    },
    "wikibooks_en": {
        "name":        "Wikibooks",
        "emoji":       "📓",
        "description": "Collaboratively written textbooks and study guides across subjects.",
        "opds_name":   "wikibooks_en_all",
        "opds_flavour": "maxi",
        "category":    "reference",
        "server":      "zim",
    },
    "wiktionary_en_simple": {
        "name":        "Wiktionary (Simple English)",
        "emoji":       "📔",
        "description": "A basic dictionary with simplified definitions.",
        "opds_name":   "wiktionary_en-simple_all",
        "opds_flavour": "nopic",
        "category":    "reference",
        "server":      "zim",
    },

    # ── Non-English (Phase 3: "more content variety") ───────────────────────
    # Checked live against the Kiwix catalog before adding rather than
    # guessed - e.g. there's no non-English "mini" flavour of every language
    # some only ship "maxi"/"nopic", and sizes vary a lot by language
    # (Spanish/French each have ~4M articles, so "mini" is still ~3.5GB,
    # nowhere near English "mini"'s ~12GB but not small either). Paired each
    # language with its own Vikidia (kids' encyclopedia), which is a much
    # smaller, easy first download in that language.
    "wikipedia_es_mini": {
        "name":        "Wikipedia (Spanish, Mini)",
        "emoji":       "🇪🇸",
        "description": "All Spanish Wikipedia articles, short introductions only, no pictures.",
        "opds_name":   "wikipedia_es_all",
        "opds_flavour": "mini",
        "lang":        "spa",
        "category":    "languages",
        "server":      "zim",
    },
    "vikidia_es": {
        "name":        "Vikidia (Spanish)",
        "emoji":       "🧒",
        "description": "A kids' encyclopedia in Spanish, written for ~8-13 year olds.",
        "opds_name":   "vikidia_es_all",
        "opds_flavour": "nopic",
        "lang":        "spa",
        "category":    "languages",
        "server":      "zim",
    },
    "wikipedia_fr_mini": {
        "name":        "Wikipedia (French, Mini)",
        "emoji":       "🇫🇷",
        "description": "All French Wikipedia articles, short introductions only, no pictures.",
        "opds_name":   "wikipedia_fr_all",
        "opds_flavour": "mini",
        "lang":        "fra",
        "category":    "languages",
        "server":      "zim",
    },
    "vikidia_fr": {
        "name":        "Vikidia (French)",
        "emoji":       "🧒",
        "description": "A kids' encyclopedia in French, written for ~8-13 year olds.",
        "opds_name":   "vikidia_fr_all",
        "opds_flavour": "nopic",
        "lang":        "fra",
        "category":    "languages",
        "server":      "zim",
    },

    # ── Subject-specific (Phase 3: "more subject-specific content beyond
    # PhET") ─────────────────────────────────────────────────────────────
    # Kiwix curates dozens of subject-filtered Wikipedia slices; checked
    # live for which subjects actually exist rather than assuming ("civics"
    # and "art" specifically do NOT exist as of this check - "history",
    # "mathematics", and "chemistry" do). Picked the smallest flavour
    # (nopic/mini) that still keeps real article counts, matching how the
    # existing wikipedia_en_mini/wiktionary_en_simple entries above already
    # favor a light footprint over the full-image "maxi" builds.
    "wikipedia_en_history": {
        "name":        "Wikipedia (History)",
        "emoji":       "📜",
        "description": "224,000+ history articles, from ancient civilizations to modern events.",
        "opds_name":   "wikipedia_en_history",
        "opds_flavour": "nopic",
        "category":    "subjects",
        "server":      "zim",
    },
    "wikipedia_en_mathematics": {
        "name":        "Wikipedia (Mathematics)",
        "emoji":       "🔢",
        "description": "112,000+ mathematics articles, from arithmetic to advanced topics.",
        "opds_name":   "wikipedia_en_mathematics",
        "opds_flavour": "mini",
        "category":    "subjects",
        "server":      "zim",
    },
    "wikipedia_en_chemistry": {
        "name":        "Wikipedia (Chemistry)",
        "emoji":       "⚗️",
        "description": "57,000+ chemistry articles, from the periodic table to organic chemistry.",
        "opds_name":   "wikipedia_en_chemistry",
        "opds_flavour": "mini",
        "category":    "subjects",
        "server":      "zim",
    },

    # ── Phase 6: more knowledge sources ──────────────────────────────────────
    # Checked live against the Kiwix catalog before adding these, not assumed
    # from an old list. Every "name"/"flavour" below was confirmed to resolve
    # a real URL via resolve_catalogue_entry() the same way the app itself
    # calls it at runtime, not just that search_catalogue() could find it.

    # devdocs.io-style reference docs: small (a few MB each, text-only, no
    # video/images), one language/tool per ZIM. Picked the languages most
    # likely to be taught in a K-12/intro CS setting rather than the whole
    # dozen-plus Kiwix hosts (PHP, Ruby, Docker, PostgreSQL, MariaDB, Rust,
    # and more are all real entries too - use Discover Content for those).
    "devdocs_python": {
        "name":        "Python Docs",
        "emoji":       "🐍",
        "description": "Official Python language and standard library reference.",
        "opds_name":   "devdocs_en_python",
        "opds_flavour": None,
        "category":    "programming",
        "server":      "zim",
    },
    "devdocs_javascript": {
        "name":        "JavaScript Docs",
        "emoji":       "💛",
        "description": "JavaScript language reference, from devdocs.io.",
        "opds_name":   "devdocs_en_javascript",
        "opds_flavour": None,
        "category":    "programming",
        "server":      "zim",
    },
    "devdocs_cpp": {
        "name":        "C++ Docs",
        "emoji":       "➕",
        "description": "C++ language and standard library reference.",
        "opds_name":   "devdocs_en_cpp",
        "opds_flavour": None,
        "category":    "programming",
        "server":      "zim",
    },
    "devdocs_html": {
        "name":        "HTML Docs",
        "emoji":       "🌐",
        "description": "HTML element and attribute reference, from devdocs.io.",
        "opds_name":   "devdocs_en_html",
        "opds_flavour": None,
        "category":    "programming",
        "server":      "zim",
    },
    "devdocs_css": {
        "name":        "CSS Docs",
        "emoji":       "🎨",
        "description": "CSS property and selector reference, from devdocs.io.",
        "opds_name":   "devdocs_en_css",
        "opds_flavour": None,
        "category":    "programming",
        "server":      "zim",
    },

    "medlineplus": {
        "name":        "MedlinePlus",
        "emoji":       "🏥",
        "description": "The US National Library of Medicine's consumer health encyclopedia.",
        "opds_name":   "medlineplus.gov_en_all",
        "opds_flavour": None,
        "category":    "more",
        "server":      "zim",
    },
    "project_euler": {
        "name":        "Project Euler",
        "emoji":       "🧮",
        "description": "A math and programming problem archive, for enrichment beyond class.",
        "opds_name":   "freecodecamp_en_project-euler",
        "opds_flavour": None,
        "category":    "subjects",
        "server":      "zim",
    },
    "wikivoyage_en": {
        "name":        "Wikivoyage",
        "emoji":       "🧳",
        "description": "A worldwide travel guide: geography, culture, and practical local info.",
        "opds_name":   "wikivoyage_en_all",
        "opds_flavour": "nopic",
        "category":    "more",
        "server":      "zim",
    },

    # TED (video). Only added after confirming portal.py's content route
    # actually supports HTTP Range requests (see content_page()) - without
    # that, a video entry could never be seeked and had to fully download
    # before it would even start playing. TED-Ed specifically, not a plain
    # TED conference talks ZIM: it's TED's own curriculum-style short
    # lesson format, the clearest fit for a classroom. Other TED topic
    # slices (science, technology, etc.) are real catalogue entries too,
    # reachable via Discover Content, if a school wants more than this one.
    "ted_ed": {
        "name":        "TED-Ed",
        "emoji":       "🎬",
        "description": "Short, curriculum-style animated lessons on science, history, and more.",
        "opds_name":   "ted_mul_ted-ed",
        "opds_flavour": None,
        "category":    "more",
        "server":      "zim",
    },
}

# Extra items used by the ready-made collections (content-list.json). Names
# and flavours were checked live against the Kiwix catalogue.
def _item(name, emoji, description, opds_name, flavour, category="languages", lang=None):
    item = {"name": name, "emoji": emoji, "description": description, "opds_name": opds_name,
            "opds_flavour": flavour, "category": category, "server": "zim"}
    if lang:
        item["lang"] = lang
    return item


CATALOGUE.update({
    "wikipedia_en_simple_full": _item("Wikipedia (Simple English, with pictures)", "🔤",
        "Encyclopedia in easy English, with pictures.", "wikipedia_en-simple_all", "maxi", "reference"),
    "wikipedia_en_medicine": _item("Medical encyclopedia", "🩺",
        "Health and medicine articles from Wikipedia.", "wikipedia_en_medicine", "nopic", "more"),
    "gutenberg_literature_en": _item("Project Gutenberg (Literature)", "📖",
        "Classic literature from Project Gutenberg.", "gutenberg_en_lcc-pn", None, "reference"),
    "wikipedia_es_top": _item("Wikipedia (Spanish, top articles)", "📚",
        "The most used Spanish Wikipedia articles.", "wikipedia_es_top", "nopic", lang="spa"),
    "wikipedia_es_medicine": _item("Medical encyclopedia (Spanish)", "🩺",
        "Health and medicine articles in Spanish.", "wikipedia_es_medicine", "maxi", lang="spa"),
    "wiktionary_es": _item("Dictionary (Spanish)", "📔",
        "Spanish dictionary from Wiktionary.", "wiktionary_es_all", "nopic", lang="spa"),
    "wikipedia_es_full": _item("Wikipedia (Spanish, full text)", "📚",
        "All Spanish Wikipedia articles, without pictures.", "wikipedia_es_all", "nopic", lang="spa"),
    "wikibooks_es": _item("Wikibooks (Spanish)", "📓",
        "Textbooks and study guides in Spanish.", "wikibooks_es_all", "maxi", lang="spa"),
    "wikivoyage_es": _item("Travel guide (Spanish)", "🧭",
        "Travel guide in Spanish from Wikivoyage.", "wikivoyage_es_all", "maxi", lang="spa"),
    "phet_es": _item("Science lab (Spanish)", "🧪",
        "Interactive science and maths simulations in Spanish.", "phet_es_all", None, lang="spa"),
    "gutenberg_es": _item("Project Gutenberg (Spanish)", "📖",
        "Classic books in Spanish.", "gutenberg_es_all", None, lang="spa"),
    "wikipedia_fr_top": _item("Wikipedia (French, top articles)", "📚",
        "The most used French Wikipedia articles.", "wikipedia_fr_top", "nopic", lang="fra"),
    "wikipedia_fr_medicine": _item("Medical encyclopedia (French)", "🩺",
        "Health and medicine articles in French.", "wikipedia_fr_medicine", "maxi", lang="fra"),
    "wiktionary_fr": _item("Dictionary (French)", "📔",
        "French dictionary from Wiktionary.", "wiktionary_fr_all", "nopic", lang="fra"),
    "wikipedia_fr_full": _item("Wikipedia (French, full text)", "📚",
        "All French Wikipedia articles, without pictures.", "wikipedia_fr_all", "nopic", lang="fra"),
    "wikibooks_fr": _item("Wikibooks (French)", "📓",
        "Textbooks and study guides in French.", "wikibooks_fr_all", "maxi", lang="fra"),
    "wikivoyage_fr": _item("Travel guide (French)", "🧭",
        "Travel guide in French from Wikivoyage.", "wikivoyage_fr_all", "maxi", lang="fra"),
    "phet_fr": _item("Science lab (French)", "🧪",
        "Interactive science and maths simulations in French.", "phet_fr_all", None, lang="fra"),
    "gutenberg_fr": _item("Project Gutenberg (French)", "📖",
        "Classic books in French.", "gutenberg_fr_all", None, lang="fra"),
    "wikipedia_de_top": _item("Wikipedia (German, top articles)", "📚",
        "The most used German Wikipedia articles.", "wikipedia_de_top", "nopic", lang="deu"),
    "wikipedia_de_mini": _item("Wikipedia (German, Mini)", "📚",
        "All German Wikipedia articles, short introductions only.", "wikipedia_de_all", "mini", lang="deu"),
    "klexikon_de": _item("Klexikon", "🧒",
        "A German encyclopedia written for children.", "klexikon_de_all", "maxi", lang="deu"),
    "wikipedia_de_medicine": _item("Medical encyclopedia (German)", "🩺",
        "Health and medicine articles in German.", "wikipedia_de_medicine", "maxi", lang="deu"),
    "wiktionary_de": _item("Dictionary (German)", "📔",
        "German dictionary from Wiktionary.", "wiktionary_de_all", "nopic", lang="deu"),
    "wikibooks_de": _item("Wikibooks (German)", "📓",
        "Textbooks and study guides in German.", "wikibooks_de_all", "nopic", lang="deu"),
    "wikivoyage_de": _item("Travel guide (German)", "🧭",
        "Travel guide in German from Wikivoyage.", "wikivoyage_de_all", "maxi", lang="deu"),
    "phet_de": _item("Science lab (German)", "🧪",
        "Interactive science and maths simulations in German.", "phet_de_all", None, lang="deu"),
    "gutenberg_de": _item("Project Gutenberg (German)", "📖",
        "Classic books in German.", "gutenberg_de_all", None, lang="deu"),
})

# Which tile on the visitor's home page each item appears under.
_SHELF_PREFIXES = (
    ("wikivoyage", "travel"), ("wikibooks", "books"), ("gutenberg", "books"), ("medlineplus", "health"),
    ("wikipedia_en_medicine", "health"), ("wikipedia_es_medicine", "health"),
    ("wikipedia_fr_medicine", "health"), ("wikipedia_de_medicine", "health"),
    ("phet", "science"), ("ted", "videos"), ("devdocs", "code"), ("freecodecamp", "code"),
    ("project_euler", "code"),
)


def shelf_for(*names: str | None) -> str:
    """
    The shelf for a module, judged from whatever names it has: catalogue key,
    Kiwix name or file name. Anything unrecognised is something to look up.
    """
    for name in names:
        lowered = (name or "").lower().rsplit("/", 1)[-1]
        for prefix, shelf in _SHELF_PREFIXES:
            if lowered.startswith(prefix):
                return shelf
    return "lookup"


# Last-known-good fallback, used only if the live OPDS lookup fails (e.g. no
# internet at that moment, or the API changes shape). May go stale over time
# like the old hardcoded catalogue did. It's a safety net, not the primary path.
_FALLBACK_URLS = {
    "wikipedia_en_mini":   "https://download.kiwix.org/zim/wikipedia/wikipedia_en_all_mini_2026-06.zim",
    "gutenberg_lcc_l":     "https://download.kiwix.org/zim/gutenberg/gutenberg_en_lcc-l_2026-03.zim",
    "vikidia_en":          "https://download.kiwix.org/zim/vikidia/vikidia_en_all_maxi_2026-06.zim",
    "wikipedia_en_simple": "https://download.kiwix.org/zim/wikipedia/wikipedia_en-simple_all_mini_2026-06.zim",
    "phet_simulations":    "https://download.kiwix.org/zim/phet/phet_en_all_2026-08.zim",
    "wikibooks_en":        "https://download.kiwix.org/zim/wikibooks/wikibooks_en_all_maxi_2026-04.zim",
    "wiktionary_en_simple": "https://download.kiwix.org/zim/wiktionary/wiktionary_en-simple_all_nopic_2026-07.zim",
    "wikipedia_es_mini":    "https://lb.download.kiwix.org/zim/wikipedia/wikipedia_es_all_mini_2026-08.zim",
    "vikidia_es":           "https://lb.download.kiwix.org/zim/vikidia/vikidia_es_all_nopic_2026-09.zim",
    "wikipedia_fr_mini":    "https://lb.download.kiwix.org/zim/wikipedia/wikipedia_fr_all_mini_2026-05.zim",
    "vikidia_fr":           "https://lb.download.kiwix.org/zim/vikidia/vikidia_fr_all_nopic_2026-09.zim",
    "wikipedia_en_history": "https://lb.download.kiwix.org/zim/wikipedia/wikipedia_en_history_nopic_2026-07.zim",
    "wikipedia_en_mathematics": "https://lb.download.kiwix.org/zim/wikipedia/wikipedia_en_mathematics_mini_2026-06.zim",
    "wikipedia_en_chemistry": "https://lb.download.kiwix.org/zim/wikipedia/wikipedia_en_chemistry_mini_2026-07.zim",
    "devdocs_python":       "https://lb.download.kiwix.org/zim/devdocs/devdocs_en_python_2026-08.zim",
    "devdocs_javascript":   "https://lb.download.kiwix.org/zim/devdocs/devdocs_en_javascript_2026-07.zim",
    "devdocs_cpp":          "https://lb.download.kiwix.org/zim/devdocs/devdocs_en_cpp_2026-07.zim",
    "devdocs_html":         "https://lb.download.kiwix.org/zim/devdocs/devdocs_en_html_2026-07.zim",
    "devdocs_css":          "https://lb.download.kiwix.org/zim/devdocs/devdocs_en_css_2026-07.zim",
    "medlineplus":          "https://lb.download.kiwix.org/zim/zimit/medlineplus.gov_en_all_2025-01.zim",
    "project_euler":        "https://lb.download.kiwix.org/zim/freecodecamp/freecodecamp_en_project-euler_2026-08.zim",
    "wikivoyage_en":        "https://lb.download.kiwix.org/zim/wikivoyage/wikivoyage_en_all_nopic_2026-06.zim",
    "ted_ed":               "https://lb.download.kiwix.org/zim/ted/ted_mul_ted-ed_2026-04.zim",
}

# ── Offline LLM (onnxruntime-genai model) ────────────────────────────────────
# Model files ship as several files under one Hugging Face repo path, unlike
# a ZIM's single file, hence a separate small catalogue + Downloader.download_set().
# Each entry carries its OWN repo/subfolder/file list (rather than one shared
# constant) because different model repos use different onnx filenames (some
# ship "model.onnx", others "phi3-mini-4k-instruct-....onnx") and different
# subfolder layouts. File lists and sizes below were checked live against
# each repo's file tree this session. Hugging Face repos do get reorganized
# over time, so if one ever starts 404ing, check that repo's current file
# tree before assuming the code is at fault. All three are ungated/MIT or
# Apache-licensed public repos (no HF login/token needed to download).
#
# Sizes are ordered smallest-to-largest so the download panel (which lists
# LLM_CATALOGUE in dict order) shows the easy option first and the heaviest
# last; "assistant_phi4_mini" is flagged recommended as the best quality/size
# tradeoff for a typical PC (~5GB disk, 8GB+ RAM). The Qwen2.5 0.5B option
# was removed - answers were too weak to be useful in practice.
#
# "min_ram_gb" and "min_score" feed core/benchmark.py's PC check. min_ram_gb
# is total RAM the model needs to run comfortably. min_score (0-100) keeps the
# slowest model off weaker PCs even when they have enough RAM.

LLM_CATALOGUE: dict[str, dict] = {
    "assistant_phi3_mini": {
        "min_ram_gb":  6,
        "min_score":   0,
        "name":        "Offline Assistant: Phi-3-mini 3.8B (~2.7 GB)",
        "emoji":       "🤖",
        "description": "Noticeably smarter than the 0.5B model at a modest size. A good "
                        "middle ground if you want better answers but limited disk space.",
        "size":        2_725_547_235,
        "repo":        "microsoft/Phi-3-mini-4k-instruct-onnx",
        "revision":    "5f5f794c1c23c9d5ee142af85df02a6cc52d6945",
        "subfolder":   "cpu_and_mobile/cpu-int4-rtn-block-32-acc-level-4",
        "files": [
            "added_tokens.json", "config.json", "configuration_phi3.py", "genai_config.json",
            "phi3-mini-4k-instruct-cpu-int4-rtn-block-32-acc-level-4.onnx",
            "phi3-mini-4k-instruct-cpu-int4-rtn-block-32-acc-level-4.onnx.data",
            "special_tokens_map.json", "tokenizer.json", "tokenizer.model", "tokenizer_config.json",
        ],
    },
    "assistant_phi4_mini": {
        "min_ram_gb":  8,
        "min_score":   30,
        "name":        "Offline Assistant: Phi-4-mini 3.8B (~4.9 GB, recommended)",
        "emoji":       "⭐",
        "description": "Newer and noticeably better quality than Phi-3-mini at a similar "
                        "parameter count. Recommended default for most PCs (~5GB disk, 8GB+ RAM).",
        "size":        4_930_563_630,
        "repo":        "microsoft/Phi-4-mini-instruct-onnx",
        "revision":    "fc04c8f93df696602fd9f300a30d1bf2e3081347",
        "subfolder":   "cpu_and_mobile/cpu-int4-rtn-block-32-acc-level-4",
        "files": [
            "added_tokens.json", "config.json", "configuration_phi3.py", "genai_config.json",
            "merges.txt", "model.onnx", "model.onnx.data", "special_tokens_map.json",
            "tokenizer.json", "tokenizer_config.json", "vocab.json",
        ],
    },
    "assistant_phi3_medium": {
        "min_ram_gb":  24,
        "min_score":   70,
        "name":        "Offline Assistant: Phi-3-medium 14B (~9.3 GB, largest)",
        "emoji":       "🏋️",
        "description": "The best answer quality of these options, but needs a capable "
                        "PC (16GB+ RAM) and is noticeably slower per reply.",
        "size":        9_285_363_032,
        "repo":        "microsoft/Phi-3-medium-4k-instruct-onnx-cpu",
        "revision":    "165bf962a409d2fec064cc6bc82f1917afe9e7a8",
        "subfolder":   "cpu-int4-rtn-block-32-acc-level-4",
        "files": [
            "added_tokens.json", "config.json", "configuration_phi3.py", "genai_config.json",
            "phi3-medium-4k-instruct-cpu-int4-rtn-block-32-acc-level-4.onnx",
            "phi3-medium-4k-instruct-cpu-int4-rtn-block-32-acc-level-4.onnx.data",
            "special_tokens_map.json", "tokenizer.json", "tokenizer.model", "tokenizer_config.json",
        ],
    },
}

# ── Offline maps ─────────────────────────────────────────────────────────────
# Every map is cut on demand from Protomaps' daily build (see
# core/map_extract.py), so it is always recent and nothing needs hosting. The
# world overview is the same thing with a box around the whole globe. "size"
# is an estimate, shown before adding it.
MAPS_CATALOGUE: dict[str, dict] = {
    "map_world_overview": {
        "name":        "Map: World (overview)",
        "emoji":       "🗺️",
        "description": "Low-detail whole-world map - country outlines and major borders, no street detail.",
        "size":        47_000_000,
        "bbox":        (-180, -85, 180, 85),
        "maxzoom":     6,
    },
}

# Names of the fixed country packs earlier versions offered, so a recovered
# module still gets a readable name (see module_manager._reconstruct_manifest).
RETIRED_MAP_NAMES = {
    "map_uk": "Map: United Kingdom", "map_japan": "Map: Japan", "map_germany": "Map: Germany",
    "map_france": "Map: France", "map_usa": "Map: United States (contiguous)",
}


class CatalogueError(Exception):
    pass


def llm_download_plan(key: str) -> tuple[list[dict], str]:
    """
    Returns (files, dest_dir) for Downloader.download_set(), where `files` is
    [{"url", "dest", "checksum"}, ...] for every file LLM_CATALOGUE[key] needs.
    """
    if key not in LLM_CATALOGUE:
        raise CatalogueError(f"Unknown LLM catalogue key: {key!r}")

    entry = LLM_CATALOGUE[key]
    dest_dir = os.path.join(DOWNLOAD_DIR, key)
    base_url = f"https://huggingface.co/{entry['repo']}/resolve/{entry['revision']}/{entry['subfolder']}"
    files = [
        {"url": f"{base_url}/{fname}", "dest": os.path.join(dest_dir, fname), "checksum": None}
        for fname in entry["files"]
    ]
    return files, dest_dir


def fetch_kiwix_checksum(url: str, timeout: int = 20) -> str | None:
    """
    Kiwix publishes "<file>.sha256" next to every download. Returns
    "sha256:<hex>", or None when there is no such file to compare against.
    """
    if ".kiwix.org/" not in url:
        return None
    try:
        resp = requests.get(url + ".sha256", timeout=timeout)
        resp.raise_for_status()
        match = re.match(r"\s*([0-9a-fA-F]{64})\b", resp.text)
    except Exception as exc:
        logger.warning("No checksum for %s: %s", url, exc)
        return None
    return f"sha256:{match.group(1).lower()}" if match else None


def add_llm_checksums(files: list[dict], key: str, timeout: int = 20) -> list[dict]:
    """
    Fills in each model file's checksum from the Hugging Face file list of the
    pinned revision. Large files carry a sha256, small ones a git blob sha1.
    Raises CatalogueError if the list can't be read, rather than installing a
    model nobody has checked.
    """
    entry = LLM_CATALOGUE[key]
    url = (f"https://huggingface.co/api/models/{entry['repo']}/tree/"
           f"{entry['revision']}/{entry['subfolder']}")
    try:
        resp = requests.get(url, timeout=timeout)
        resp.raise_for_status()
        tree = {item["path"].rsplit("/", 1)[-1]: item for item in resp.json()}
    except Exception as exc:
        raise CatalogueError(f"Could not read the model's file list: {exc}") from exc

    for f in files:
        item = tree.get(os.path.basename(f["dest"]))
        if item is None:
            raise CatalogueError(f"The model file {os.path.basename(f['dest'])!r} is no longer published.")
        lfs = item.get("lfs")
        f["checksum"] = f"sha256:{lfs['oid']}" if lfs else f"gitsha1:{item['oid']}"
        f["size"] = (lfs or item).get("size", 0)
    return files


def remove_duplicate_downloads(modules_dir: str, download_dir: str | None = None) -> int:
    """
    Earlier versions copied a finished download into its module folder and
    kept the original, so each encyclopedia sat on disk twice. Deletes a
    download only when an identical-size copy is installed. Returns the number
    of bytes freed.
    """
    download_dir = download_dir or DOWNLOAD_DIR
    if not os.path.isdir(download_dir):
        return 0
    freed = 0
    for name in os.listdir(download_dir):
        key, ext = os.path.splitext(name)
        if ext not in (".zim", ".mbtiles"):
            continue
        original = os.path.join(download_dir, name)
        installed = os.path.join(modules_dir, key, "content", name)
        try:
            size = os.path.getsize(original)
            if os.path.isfile(installed) and os.path.getsize(installed) == size:
                os.remove(original)
                freed += size
        except OSError as exc:
            logger.warning("Could not remove duplicate download %s: %s", original, exc)
    return freed


def resolve_catalogue_entry(opds_name: str, opds_flavour: str | None = None,
                             lang: str = "eng", timeout: int = 15) -> dict:
    """
    Look up the current download URL/size for a Kiwix catalogue book by its
    stable `name` (and optional `flavour` to disambiguate mini/nopic/maxi).
    Returns {"url": str, "size": int, "title": str}. Raises CatalogueError
    if nothing matches or the request fails.
    """
    params = {"name": opds_name, "lang": lang, "count": 50}
    resp = requests.get(CATALOG_URL, params=params, timeout=timeout)
    resp.raise_for_status()

    root = ET.fromstring(resp.content)
    for entry in root.findall(f"{_ATOM_NS}entry"):
        flavour = _text(entry, "flavour") or None
        if opds_flavour is not None and flavour != opds_flavour:
            continue

        link = _find_acquisition_link(entry)
        if link is None:
            continue

        url = link.attrib["href"]
        if url.endswith(".meta4"):
            url = url[: -len(".meta4")]

        return {
            "url":   url,
            "size":  int(link.attrib.get("length", 0)),
            "title": _text(entry, "title") or opds_name,
        }

    raise CatalogueError(f"No catalogue entry found for name={opds_name!r} flavour={opds_flavour!r}")


def search_catalogue(query: str, lang: str = "eng", count: int = 20, timeout: int = 15) -> list[dict]:
    """
    Search the live Kiwix library for the admin's "Discover Content" page.
    Returns a list of {"name", "flavour", "title", "summary", "language",
    "article_count", "url", "size"} dicts.
    """
    params = {"q": query, "count": count}
    if lang:
        params["lang"] = lang
    resp = requests.get(CATALOG_URL, params=params, timeout=timeout)
    resp.raise_for_status()

    root = ET.fromstring(resp.content)
    results = []
    for entry in root.findall(f"{_ATOM_NS}entry"):
        link = _find_acquisition_link(entry)
        if link is None:
            continue
        url = link.attrib["href"]
        if url.endswith(".meta4"):
            url = url[: -len(".meta4")]

        results.append({
            "name":          _text(entry, "name"),
            "flavour":       _text(entry, "flavour"),
            "title":         _text(entry, "title"),
            "summary":       _text(entry, "summary"),
            "language":      _text(entry, "language"),
            "article_count": _int(_text(entry, "articleCount")),
            "url":           url,
            "size":          int(link.attrib.get("length", 0)),
        })
    return results


# refresh_catalogue() used to do a live HTTP request per CATALOGUE entry on
# every single call (one per key: currently 14, growing as more are added),
# with no caching at all - confirmed live to be the actual cause of "the
# Modules page takes a long time to open," since both setup() and modules()
# call it fresh on every page load. Cached here for _CATALOGUE_CACHE_TTL so
# repeat page loads within that window are instant, while still refreshing
# automatically often enough to catch a real newer Kiwix snapshot.
_CATALOGUE_CACHE_TTL = 300  # seconds
_catalogue_cache: dict[str, tuple[float, dict]] = {}


def invalidate_catalogue():
    """Forget cached addresses, after the catalogue itself has changed."""
    _catalogue_cache.clear()


def _resolve_item(key: str, item: dict) -> dict:
    merged = dict(item)
    try:
        live = resolve_catalogue_entry(
            item["opds_name"], item.get("opds_flavour"), lang=item.get("lang", "eng")
        )
        merged["url"] = live["url"]
        merged["size"] = live["size"]
        merged["live"] = True
    except Exception as exc:
        merged["url"] = _FALLBACK_URLS.get(key)
        merged["size"] = 0
        merged["live"] = False
        merged["error"] = str(exc)
    merged["dest"] = os.path.join(DOWNLOAD_DIR, f"{key}.zim")
    return merged


def refresh_catalogue(force: bool = False, keys: list[str] | None = None) -> dict:
    """
    Returns CATALOGUE entries (all, or just `keys`) merged with a live-resolved
    url/size, falling back to the last-known-good static URL (with unknown
    size) if the live lookup fails. Each result is cached for
    _CATALOGUE_CACHE_TTL seconds; pass force=True to look everything up again.
    """
    wanted = [k for k in (CATALOGUE if keys is None else keys) if k in CATALOGUE]
    now = time.monotonic()
    missing = [
        k for k in wanted
        if force or k not in _catalogue_cache or now - _catalogue_cache[k][0] >= _CATALOGUE_CACHE_TTL
    ]
    if missing:
        with ThreadPoolExecutor(max_workers=8) as pool:
            for key, merged in zip(missing, pool.map(lambda k: _resolve_item(k, CATALOGUE[k]), missing)):
                _catalogue_cache[key] = (now, merged)
    return {k: _catalogue_cache[k][1] for k in wanted}


def _find_acquisition_link(entry) -> ET.Element | None:
    for link in entry.findall(f"{_ATOM_NS}link"):
        if link.attrib.get("rel") == _ACQUISITION_REL:
            return link
    return None


def _text(entry, tag: str) -> str | None:
    el = entry.find(f"{_ATOM_NS}{tag}")
    return el.text if el is not None else None


def _int(value: str | None) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


# ── Downloader ────────────────────────────────────────────────────────────────

class Downloader:
    """
    Thread-safe, resumable HTTP downloader.

    progress_cb(pct: float, speed_kbps: float)
    done_cb(success: bool, path: str, error: str | None = None)

    On failure, `error` is a plain-English message (not a raw traceback) -
    e.g. disk-full is reported as "Not enough disk space..." rather than
    whatever OSError.__str__ happens to say. The partially-downloaded
    `.part` file is deliberately left in place on any I/O/network failure
    (as opposed to the checksum-mismatch case below, where it's deleted
    because it's actively wrong) so a later retry can resume from where it
    stopped instead of re-downloading from zero.
    """

    def download(
        self,
        url:           str,
        dest:          str,
        progress_cb:   Callable[[float, float], None] | None = None,
        done_cb:       Callable[[bool, str], None] | None    = None,
        checksum:      str | None                            = None,
        cancel_event=None,
        expected_size: int = 0,
    ):
        """
        `checksum` is "sha256:<hex>", "gitsha1:<hex>" or a bare sha256.
        `expected_size` rejects a file of any other length, for sources that
        publish no checksum.
        """
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        part_file = dest + ".part"
        source_file = part_file + ".url"

        def fail(message):
            if done_cb:
                done_cb(False, dest, message)

        try:
            # A partial file may only be continued from the address that made
            # it. Kiwix publishes new snapshots under new names, and appending
            # the new file to half of the old one produced a broken file.
            if os.path.exists(part_file) and _read_text(source_file) != url:
                os.remove(part_file)
            existing = os.path.getsize(part_file) if os.path.exists(part_file) else 0
            with open(source_file, "w", encoding="utf-8") as f:
                f.write(url)

            headers = {"Range": f"bytes={existing}-"} if existing else {}
            with requests.get(url, headers=headers, stream=True, timeout=30) as r:
                if existing and getattr(r, "status_code", None) == 416:
                    # The partial file is as long as, or longer than, the source.
                    os.remove(part_file)
                    return self.download(url, dest, progress_cb, done_cb, checksum,
                                         cancel_event, expected_size)
                r.raise_for_status()

                content_range = r.headers.get("Content-Range")
                if existing and not content_range:
                    existing = 0  # the server ignored Range and is sending it all
                if content_range:
                    total = int(content_range.split("/")[-1])
                else:
                    total = int(r.headers.get("Content-Length", 0))

                _require_free_space(os.path.dirname(dest), total - existing)

                downloaded = existing
                t0         = time.time()
                with open(part_file, "ab" if existing else "wb") as f:
                    for chunk in r.iter_content(chunk_size=1024 * 256):
                        if cancel_event is not None and cancel_event.is_set():
                            # The .part file stays, so a retry of the same
                            # address resumes from here.
                            return fail("Cancelled")
                        if not chunk:
                            continue
                        f.write(chunk)
                        downloaded += len(chunk)
                        elapsed     = max(time.time() - t0, 0.001)
                        speed_kbps  = (downloaded - existing) / elapsed / 1024
                        pct         = (downloaded / total * 100) if total else 0

                        if progress_cb:
                            progress_cb(min(pct, 100), speed_kbps)

            if total and downloaded < total:
                return fail("The download stopped early. Press Retry to continue it.")

            wrong_size = expected_size and downloaded != expected_size
            if wrong_size or (checksum and not verify_checksum(part_file, checksum)):
                os.remove(part_file)
                _remove_quietly(source_file)
                return fail("Downloaded file failed checksum verification "
                            "- it may be corrupted. Try downloading again.")

            os.replace(part_file, dest)
            _remove_quietly(source_file)
            if done_cb:
                done_cb(True, dest)

        except Exception as exc:
            logger.error("Error downloading %s: %s", url, exc)
            fail(_friendly_error(exc))

    def download_set(
        self,
        files:       list[dict],   # [{"url":..., "dest":..., "checksum": None}, ...]
        dest_dir:    str,
        progress_cb: Callable[[float, float], None] | None = None,
        done_cb:     Callable[[bool, str], None] | None    = None,
        cancel_event=None,
    ):
        """
        Sequentially downloads several files into `dest_dir` (used for LLM
        models, which ship as multiple files). Aggregates progress across
        the whole set. Calls done_cb(success, dest_dir) once, at the end.
        """
        os.makedirs(dest_dir, exist_ok=True)
        total_files = len(files)

        for i, f in enumerate(files):
            if cancel_event is not None and cancel_event.is_set():
                if done_cb:
                    done_cb(False, dest_dir, "Cancelled")
                return

            file_failed = []
            file_error = []

            def file_progress(pct, speed_kbps, i=i):
                overall = (i + pct / 100) / total_files * 100
                if progress_cb:
                    progress_cb(overall, speed_kbps)

            def file_done(success, path, error=None):
                if not success:
                    file_failed.append(True)
                    file_error.append(error)

            # A retry after a failure keeps the files that already check out.
            if f.get("checksum") and os.path.isfile(f["dest"]) and verify_checksum(f["dest"], f["checksum"]):
                file_progress(100, 0)
                continue

            self.download(f["url"], f["dest"], file_progress, file_done, f.get("checksum"), cancel_event)

            if file_failed:
                if done_cb:
                    done_cb(False, dest_dir, file_error[0] if file_error else None)
                return

        if done_cb:
            done_cb(True, dest_dir)


def _friendly_error(exc: Exception) -> str:
    """
    Turns a raw exception into a plain-English message a non-technical
    school admin can act on, instead of a Python traceback. Disk-full is
    the specific case this was written for (OSError.__str__ for ENOSPC is
    just "[Errno 28] No space left on device: '...'"), but network errors
    get a friendlier prefix too since requests' own messages are verbose.
    """
    if isinstance(exc, OSError):
        if exc.errno == errno.ENOSPC:
            return "Not enough disk space to finish this download. Free up space and try again."
        if exc.errno == errno.EACCES:
            return f"Permission denied writing to '{exc.filename or 'the destination folder'}'. Check folder permissions and try again."
    if isinstance(exc, requests.RequestException):
        return f"Network error: {exc}"
    return str(exc)


def _read_text(path: str) -> str | None:
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return None


def _remove_quietly(path: str):
    try:
        os.remove(path)
    except OSError:
        pass


_SPACE_MARGIN = 100 * 1024 * 1024


def _require_free_space(folder: str, needed: int):
    """Fail before downloading for an hour, not after."""
    if needed <= 0:
        return
    free = shutil.disk_usage(folder).free
    if needed + _SPACE_MARGIN > free:
        raise OSError(errno.ENOSPC, "not enough space")


def verify_checksum(path: str, expected: str) -> bool:
    kind, _, digest = expected.rpartition(":")
    if kind == "gitsha1":
        sha = hashlib.sha1(f"blob {os.path.getsize(path)}\0".encode())
    else:
        sha = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            sha.update(block)
    return sha.hexdigest().lower() == digest.lower()
