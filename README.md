# Offline Knowledge Hub

A Windows app that turns one PC into a library any phone can open. It serves
encyclopedias, books, maps, shared files and an optional offline chat helper.
People use it over the PC's hotspot or a router. No internet is needed after
setup.

**Up to 8 people can connect with just the PC. More than that needs a
router.** The router does not need internet. The app draws the steps at
`/connect-help`.

The running version always comes from the [`VERSION`](VERSION) file. See
[Recent Changes](#recent-changes) at the bottom of this file for what changed.

---

## Project Structure

```bash
hub/
├── main.py                  # Entry point: boots the Flask app + tray icon
├── content-list.json        # What belongs in each collection
├── requirements.txt
├── build.bat                # 1-click build script (Nuitka + Inno Setup)
├── installer.iss            # Inno Setup configuration script
│
├── core/
│   ├── app_factory.py       # Builds the single Flask app
│   ├── web.py               # Language, CSRF and login lockout helpers
│   ├── module_manager.py    # Install / remove / open content
│   ├── installer.py         # From "add this" to installed and checked
│   ├── downloader.py        # Resumable, checked downloads + Kiwix catalogue
│   ├── content_list.py      # Reads and refreshes content-list.json
│   ├── updates.py           # Finds newer content. It never downloads
│   ├── jobs.py              # One-at-a-time download queue and progress
│   ├── connect.py           # Addresses, QR codes, hotspot places
│   ├── shared_sets.py       # Teacher sets
│   ├── library_search.py    # One search over everything
│   ├── transfer.py          # Copy the library to and from a USB drive
│   ├── zim_reader.py        # Reads .zim files in-process (libzim)
│   ├── map_extract.py       # Cuts maps from the Protomaps daily build
│   ├── tileserver.py        # SQLite MBTiles tile server
│   ├── llm_engine.py        # Small offline chat model (onnxruntime-genai)
│   ├── hotspot.py           # Windows hotspot (WinRT + netsh fallback)
│   └── blueprints/
│       ├── portal.py        # Public pages for visitors
│       ├── teacher.py       # Teacher corner, opened with a PIN
│       └── admin.py         # Password-gated setup and management
│
├── templates/               # portal/, teacher/ and admin/ pages
├── translations/            # English, Spanish, French and German
└── assets/portal/           # Styles, scripts and the vendored map viewer
```

There is no `vendor/` folder. Wikipedia and Gutenberg content is read
directly via the `libzim` Python package. The offline LLM runs via
`onnxruntime-genai`. Both are plain pip dependencies with real Windows
wheels, bundled straight into the compiled exe by Nuitka.

---

## Development Setup

```powershell
# 1. Create a virtual environment
python -m venv .venv
With Bash:
source .venv/Scripts/activate
With PowerShell:
.venv\Scripts\Activate.ps1

# 2. Install dependencies (including Nuitka for building)
pip install -r requirements.txt
pip install nuitka==4.4.4

# 3. Run from source
python main.py
```

The first launch opens the setup wizard in your browser at
`http://127.0.0.1:8000/admin/setup`. No separate desktop window opens
anymore. A system tray icon (Open Portal / Open Admin / Quit) is the visible
sign. It shows the app is running.

### Running the Tests

```powershell
pip install -r requirements-dev.txt
python -m pytest tests/ -v
```

The tests cover downloads, installs, updates, search, sharing, USB copy and
every page for all three roles. Download tests run against a small web server
on this PC. Anything that would change Windows, the network or the tray is
faked. Search and reading tests build real, tiny ZIM, map and PDF files.
No real network calls are made. GitHub Actions
(`.github/workflows/test.yml`) runs the suite on every push and PR.

---

## How Content Works

| Module type | Engine                           | Notes                                              |
| ----------- | -------------------------------- | -------------------------------------------------- |
| `zim`       | `libzim` (in-process)            | Wikipedia, books, or any Kiwix ZIM                 |
| `mbtiles`   | sqlite (in-process)              | Offline maps, served straight from the file        |
| `pdf`       | `pypdf` (in-process)             | Your own documents, searchable page by page        |
| `llm`       | `onnxruntime-genai` (in-process) | The offline helper, downloaded like other content  |

### Adding content

Go to **Admin → Content**. Pick a ready-made collection, **Essentials** or
**Full library**, in your language. The app shows the real size and whether it
fits. It offers a map of your country and a small world map too. Single items
and a search of the whole Kiwix library sit under **Advanced**.

Downloads wait in a queue and run one at a time. Any of them can be
cancelled.

### Where it comes from, and how it stays current

| Content                 | Source                        | Staying current                      |
| ----------------------- | ----------------------------- | ------------------------------------ |
| Encyclopedias and books | The live Kiwix catalogue      | The newest file is asked for by name |
| Maps                    | The Protomaps daily build     | A refresh is offered after 90 days   |
| Helper model            | Hugging Face, one fixed build | Moves when `content-list.json` does  |

Kiwix and Hugging Face files are compared with their published checksums. A
file that fails is thrown away.

The app looks for updates once a day when it has internet. **Nothing is
downloaded until the admin says yes.** The old version keeps working until the
new one has arrived and passed its check.

`content-list.json` names what belongs in each collection. The app reads the
copy on the `master` branch once a day. It ships with its own copy as well.
The list may add Kiwix items, but it cannot point the app at other websites.

Maps of large countries get less detail, to keep them a reasonable size. The
size and time shown before a map download are estimates.

---

## Companion Content Pack

A pre-downloaded zip of the quick-start modules, for testing or a first
install without waiting on multiple large downloads:

**[Download OfflineHub_CompanionPack.zip (~1.6GB)](https://www.dropbox.com/scl/fi/m3ef49rm14idr32h0i6mn/OfflineHub_CompanionPack.zip?rlkey=aptcv0ku09rxf5th467gwbh0r&st=o8ymmhgg&dl=0)**

Contains Wikipedia (Simple English) and Vikidia. Also includes Wiktionary
(Simple English), PhET Simulations, and the Qwen2.5 0.5B offline assistant.
Unzip it directly into `C:\OfflineHub\` so it creates
`C:\OfflineHub\modules\<key>\...`. The app picks up any module folder with
a `manifest.json` automatically on next launch. No admin-panel download is
needed. Built with `tools/build_companion_pack.py`.

---

## Adding Your Own Files

Open **Admin → Content** and find the section for your own files:

- **Single files**: a `.zim`, `.mbtiles` or `.pdf`, uploaded or given as a
  path on this PC.
- **ZIP module**: a `manifest.json` + `content/` folder, zipped up, for
  granular control:

```bash
my_module/
├── manifest.json
└── content/
    └── myfile.zim       # or .mbtiles, or ONNX model files for type "llm"
```

```json
{
  "name": "London Map",
  "emoji": "🗺️",
  "type": "mbtiles",
  "format": "vector",
  "description": "A short description shown on the module card."
}
```

| Field         | Required | Values                    | Notes                             |
| ------------- | -------- | ------------------------- | --------------------------------- |
| `name`        | ✅       | Any string                | Card title                        |
| `emoji`       | ✅       | Any single emoji          | Shown next to the title           |
| `type`        | ✅       | `zim` / `mbtiles` / `llm` | Controls how content is read      |
| `format`      | ❌       | `raster` / `vector`       | Maps (`mbtiles`) only             |
| `description` | ❌       | Any string                | Shown in smaller text on the card |

---

## The Offline Helper

Go to **Admin → Content** and press **Set up the helper**. The app checks the
PC and picks a model it can run. You can also choose one under **Advanced**.
**Phi-4-mini** (~4.9GB, Microsoft, MIT license) is the usual pick. The helper
can be open to everyone, to teachers only, or switched off.

The helper searches your documents and the library before it answers.

A standalone zip of just the Phi-4-mini model is also available, for testing
or a first install without a 4.9GB admin-panel download:

**[Download OfflineHub_LLM_Phi4Mini.zip (~4.6GB)](https://drive.google.com/file/d/1fcf9yW2tl9JQcDXmwDusx8t0jk6uMrdD/view?usp=sharing)**

Unzip it directly into `C:\OfflineHub\` (same drop-in pattern as the
companion pack above). The app picks it up as the `assistant_phi4_mini`
module automatically on next launch. Built with `tools/build_llm_pack.py`.

Any other small instruction-tuned model exported for `onnxruntime-genai`
works too (e.g. a Phi-3.5-mini ONNX build). Download all of that variant's
files (`genai_config.json`, `*.onnx`, `*.onnx.data`, tokenizer files) into
one `content/` folder. Package it as a `type: "llm"` ZIP module. Use the
same approach as any other custom module (see above). The curated one-click
model is defined in `core/downloader.py`'s `LLM_CATALOGUE` / `LLM_REPO` /
`LLM_SUBFOLDER`. Swap in a different default there if you want.

It runs on the CPU and answers one person at a time. An answer can take a
minute. Treat it as an extra, not the main way to find things.

---

## Teacher Corner

Set a PIN under **Admin → Home** to switch it on. A teacher then opens
`/teacher` and makes a set of files and library articles. The set appears on
the home page with its own QR code. Visitors need no accounts.

---

## Copy to Another PC

**Admin → Content → Advanced** can copy the whole library to a USB drive. The
other PC reads it from there and needs no internet. Passwords are not copied.

---

## Testing the Hotspot on Your Laptop

Your laptop can share its existing Wi-Fi connection as a second hotspot
network simultaneously. Windows calls this **Mobile Hotspot**.

1. Open **Settings → Network & Internet → Mobile Hotspot**
2. Set a network name and password, toggle it on
3. Connect another device to that network and open `http://<your-laptop-IP>:8000`

**Admin → Home** shows the address and two QR codes to print. One joins the
Wi-Fi and the other opens the library.

**Hardware requirement:** your Wi-Fi adapter must support hosted networks
(virtually all modern adapters do). If the WinRT API fails, the hub falls
back to `netsh wlan hostednetwork`. If both fail, the error appears on the
Admin home page. A router works as well.

---

## Admin Panel

Open `http://<hub-ip>:8000/admin` (password-gated after first-run setup).

| Page     | Purpose                                                        |
| -------- | -------------------------------------------------------------- |
| Home     | Is it ready, how to connect, join poster, updates, teacher PIN |
| Content  | Collections, maps, your files, the helper, USB copy            |
| Help     | Common problems and the router diagram                         |
| Settings | Port, start with Windows, password, diagnostics                |

---

## Building the Installer

This project avoids antivirus false-positives (common with PyInstaller) by
using two tools. **Nuitka** compiles the code to standard C executables.
**Inno Setup** then packages everything into a Windows installer.

1. **Nuitka & C Compiler**: `pip install nuitka==4.4.4` (it prompts to download a
   MinGW compiler on first run).
2. **Inno Setup 6**: install from [jrsoftware.org](https://jrsoftware.org/isdl.php)
   to `C:\Program Files (x86)\Inno Setup 6\`.

Run `build.bat`. It compiles `main.py` into `main.dist\`, then packages
`main.dist\`, `assets\`, and `config.json` into `Output\OfflineHub_Setup.exe`.

`libzim` and `onnxruntime-genai` ship compiled native extensions with
backing DLLs. After building, **run `main.dist\OfflineHub.exe` directly**,
open a ZIM module, and send one chat message. Do this before trusting the
build. Missing-DLL failures from Nuitka's standalone packaging only show up
in the frozen exe. They never appear when running `python main.py` from
source.

---

## Architecture Notes

- **No vendor binaries.** ZIM content and the LLM both run in-process via
  pip packages with real Windows wheels. Those packages are `libzim` and
  `onnxruntime-genai`. That means no subprocess management and no
  missing-exe failures. It also avoids antivirus flags on a bundled
  third-party server binary.
- **One process.** The student portal and the admin UI are the same Flask
  app. There's no separate desktop GUI framework to compile or crash.
- **Fully offline pages.** MapLibre GL JS is vendored locally
  (`assets/portal/vendor/`). Nothing on the portal fetches from a CDN at
  runtime. It genuinely works with zero internet once installed.
- **Hotspot** uses the Windows WinRT Mobile Hotspot API first (Win10/11),
  falling back to `netsh wlan hostednetwork` for older hardware.
- **Downloads are resumable.** Interrupted downloads pick up from where
  they left off, using HTTP Range headers.

---

## Recent Changes

For all the changes check **[Changelog](https://github.com/powergr/OfflineHub/blob/master/changelog.md)**

## 0.4.0

- A simpler design: one search box, plain tiles and four admin pages.
- Ready-made collections in four languages, with real sizes.
- Teacher corner, join poster with QR codes, router guide and USB copy.
- Every download is now checked. Updates are offered and wait for a yes.
- Fixed damaged resumed downloads, double disk use and a broken world map.
- Upgrading now keeps your admin password and settings.

## LICENCE MIT
