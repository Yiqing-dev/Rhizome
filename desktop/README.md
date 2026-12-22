# Rhizome for Windows

A Tauri v2 window around the Python backend. The backend is frozen with PyInstaller (one-folder) and
installed next to the app, so nothing else needs to be installed: no Python, no Node, no Docker.

## What gets installed where

| Location | Contents |
| --- | --- |
| Install folder (chosen in the installer, any folder you can write to, Chinese names and spaces included; default `%LOCALAPPDATA%\Rhizome`; per-user, no administrator rights needed) | `Rhizome.exe` (window), `server\rhz.exe` + `server\_internal\` (backend, CLI, MCP server), `rhz.cmd` (CLI shim) |
| Data folder (default `%APPDATA%\Rhizome`; movable under Settings → Advanced) | `rhizome.db`, `raw\` (your RXF exports and PDFs), `inbox\`, `backups\`, `logs\`, `models\`, `settings.json` |
| `%APPDATA%\Rhizome\location.json` | pointer written when you move the library elsewhere |
| WebView2 | installed by the installer if missing: `*-setup.exe` downloads it, `*-offline-setup.exe` carries it |

Uninstalling or upgrading never touches the data folder. **Portable mode:** put an empty file named
`portable` next to `Rhizome.exe` and the library lives in `data\` inside the install folder.

## How it runs

`Rhizome.exe` picks a free localhost port, generates an access token, starts `server\rhz.exe serve`
without a console window, waits until it accepts connections and opens the UI. Closing the window
stops the backend. If the window process dies, the backend notices (`RHIZOME_PARENT_PID`) and exits.
A second launch focuses the existing window. Backend output: `%LOCALAPPDATA%\dev.rhizome.desktop\logs\`
(`backend-console.log`, the previous run in `backend-console.prev.log`, the shell's own `shell.log`; `rhz diag` bundles them).

The same `rhz.exe` is the command-line tool (`rhz.cmd search …`; add the install folder to PATH to
use `rhz` anywhere) and the MCP server for Claude Desktop (Settings → *Connect to Claude Desktop*
writes `claude_desktop_config.json`, or use `"command": "<install>\\server\\rhz.exe", "args": ["mcp"]`).
When the app is running, the CLI and MCP server talk to it; otherwise they open the library directly.

The runtime of the optional local models (ONNX Runtime, tokenizers) is bundled; the models themselves are
downloaded when chosen in Settings, and until then the built-in lightweight ones are used. Not bundled:
the local LLM. The Anthropic API backend and the credential store (`anthropic`, `keyring`) are bundled. The installer is not code-signed yet, so SmartScreen will warn on first run.

## Build

CI does this on a clean Windows runner (`.github/workflows/release.yml`, run manually or on a `v*` tag):

```powershell
cd frontend; npm ci; npm run build; cd ..                     # UI into backend/rhizome/web
pip install -c desktop/constraints.txt "./backend[api,models]" pyinstaller
cd desktop
pyinstaller rhz.spec --noconfirm --distpath build --workpath build/pyi   # -> build\server\
npm ci
npx tauri build --bundles nsis                               # -> src-tauri\target\release\bundle\nsis
npx tauri build --bundles nsis --config src-tauri/offline.conf.json   # offline variant
```

Icons are generated from `docs/logo.png` with `npm run icons`.
