# Substance Painter MCP

Lets Claude drive an open Adobe Substance 3D Painter: bake, build layers, tune materials, look at the result and export. 86 tools. Live-tested on Painter 12.2.0 on macOS.

**This branch adds Windows 10/11 support**: the bridge talks over a token-protected loopback port instead of a Unix socket, and `capture_viewport` / `capture_turntable` capture Painter's window with the Windows API. The Windows code is covered by tests against real Qt and a simulated Win32 API, but has not been live-tested in Painter on Windows yet. macOS behaves exactly as before.

This is a fork of [MrReverso/substance-painter-mcp](https://github.com/MrReverso/substance-painter-mcp), itself a fork of [elliezu/SubstancePainterMCP](https://github.com/elliezu/SubstancePainterMCP) 1.0.0. See [CHANGELOG.md](CHANGELOG.md) for what changed, and elliezu's README for the full tool list. It is not affiliated with Adobe.

## Setup on Windows

You need Painter, [Git](https://git-scm.com/) and [uv](https://docs.astral.sh/uv/). In PowerShell:

```powershell
git clone -b windows https://github.com/feridmemmedov141098/substance-painter-mcp.git
cd substance-painter-mcp
uv venv --python 3.12 .venv
uv pip install --python .venv\Scripts\python.exe -e ".[dev]"
powershell -ExecutionPolicy Bypass -File scripts\install_bridge.ps1
```

The last line puts a small loader in `Documents\Adobe\Adobe Substance 3D Painter\python\startup` that runs `painter_plugin\painter_bridge.py` from this folder, so after a `git pull` you only restart Painter. `-Uninstall` removes it.

Restart Painter. Its log (**Window > Log**) then shows `Bridge listening on 127.0.0.1:<port>`. The port and a random token are in `%LOCALAPPDATA%\substance-painter-mcp\bridge.json`, which the server reads, so there is nothing to configure. No launch flag is needed, and Painter's own `--enable-remote-scripting` should stay off.

Then add the server to your MCP client. For Claude Code, put this in a `.mcp.json` in your project, using your own paths (JSON needs doubled backslashes):

```json
{
  "mcpServers": {
    "substance-painter": {
      "command": "C:\\path\\to\\substance-painter-mcp\\.venv\\Scripts\\python.exe",
      "args": ["-m", "substance_painter_mcp"],
      "env": {
        "SP_MCP_TIMEOUT": "300",
        "SP_MCP_EXPORT_ROOTS": "D:\\Textures\\exports",
        "SP_MCP_PROJECT_ROOTS": "D:\\Textures\\projects",
        "SP_MCP_MESH_ROOTS": "D:\\Models;D:\\Unity\\MyGame\\Assets"
      }
    }
  }
}
```

For Claude Desktop, put the same `mcpServers` block in `%APPDATA%\Claude\claude_desktop_config.json` and restart the app.

Check it with `painter_status`, then `capture_viewport`. If the capture comes back black or fails, see [Windows capture](#windows-capture).

## Setup on macOS

You need Painter on macOS and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/MrReverso/substance-painter-mcp.git
```

```bash
cd substance-painter-mcp
```

```bash
uv venv --python 3.12 .venv
```

```bash
uv pip install --python .venv/bin/python -e ".[dev]"
```

```bash
ln -sfn "$PWD/painter_plugin/painter_bridge.py" ~/Documents/Adobe/"Adobe Substance 3D Painter"/python/startup/painter_bridge.py
```

Restart Painter. Its log then shows `Bridge listening on ...`. No launch flag is needed.

Then add the server to your MCP client. For Claude Code, put this in a `.mcp.json`, using your own paths:

```json
{
  "mcpServers": {
    "substance-painter": {
      "command": "/path/to/substance-painter-mcp/.venv/bin/python",
      "args": ["-m", "substance_painter_mcp"],
      "env": {
        "SP_MCP_TIMEOUT": "300",
        "SP_MCP_EXPORT_ROOTS": "/path/to/exports",
        "SP_MCP_PROJECT_ROOTS": "/path/to/projects",
        "SP_MCP_MESH_ROOTS": "/path/to/meshes"
      }
    }
  }
}
```

## Settings

| Variable | Meaning |
|---|---|
| `SP_MCP_TRANSPORT` | `tcp` (default on Windows) or `unix` (default elsewhere). Set it for both Painter and the server. |
| `SP_MCP_SOCKET` | Unix bridge socket, default `~/.painter_bridge.sock`. Set it for both Painter and the server. |
| `SP_MCP_BRIDGE_FILE` | TCP bridge file with port and token, default `%LOCALAPPDATA%\substance-painter-mcp\bridge.json`. Set it for both. |
| `SP_MCP_PORT` | Fixed TCP port for Painter's bridge. Default 0: a free port, published in the bridge file. Painter only. |
| `SP_MCP_CAPTURE_METHOD` | Windows: `auto` (default), `print` or `screen`. See [Windows capture](#windows-capture). |
| `SP_MCP_TIMEOUT` | Seconds to wait for Painter, default 30. |
| `SP_MCP_ALLOW_EXECUTE_PYTHON` | `1` enables `execute_python`. |
| `SP_MCP_EXPORT_ROOTS` | Folders exports may write to. |
| `SP_MCP_PROJECT_ROOTS` | Folders `.spp` files may be saved in. |
| `SP_MCP_MESH_ROOTS` | Folders project meshes may come from. |
| `SP_MCP_BAKE_MESH_ROOTS` | Folders high-poly and cage meshes may come from. |
| `SP_MCP_RESOURCE_ROOTS` | Folders imported resources may come from. |

Each file feature stays off until its folders are set. Separate several folders with `;` on Windows and `:` on macOS.

## Typical flow

1. `create_project` with the mesh. If its UVs overlap or tile, pass `settings={"auto_unwrap_settings": {"margin_size": 5, "island_orientation": "AlignWith3DMesh"}}`, then `export_mesh` so the game uses the same UVs.
2. `set_baking_mesh_inputs` with `low_as_high=true` if there is no high-poly mesh, then `start_batch_bake`.
3. Build layers with `create_fill_layer`, `insert_smart_material`, `set_layer_mask` and `insert_mask_effect`. Tune them with `set_fill_parameters` and `set_levels`.
4. Check every side with `capture_turntable`, close-ups with its `focus` and `zoom`, and single channels with `capture_channel`.
5. `export_with_profile` with `profile="roblox"`. Check `omitted_files`: Painter reports Success even when it skips a map.

## Where the other ideas came from

All five projects are MIT licensed. Every file was read except lockfiles, licences and image assets.

| Project | Used |
|---|---|
| [elliezu/SubstancePainterMCP](https://github.com/elliezu/SubstancePainterMCP) | The base of this fork |
| [jwang47/substance-painter-mcp](https://github.com/jwang47/substance-painter-mcp) | Its notes on Painter's quirks, tuning generators, content effects, insert positions, Levels values, one undo step per recipe |
| [parodyband/painter-mcp](https://github.com/parodyband/painter-mcp) | Returning captures as images, channel previews, `export_mesh` |
| [dcc-mcp/dcc-mcp-substance3d-painter](https://github.com/dcc-mcp/dcc-mcp-substance3d-painter) | The idea of a camera orbit, with the rotation order corrected for Painter, and the `postfx` crash in `usages()` |
| [cavi-ai/substance-mcp](https://github.com/cavi-ai/substance-mcp) | Reporting the maps Painter skipped |

Read and left out, because they solve problems a one-person setup doesn't have: leases, receipts and brokers for several clients, installers and updaters, and a sandbox for script files.

`QScreen.grabWindow`, the capture used by jwang47 and parodyband, is not used here. On macOS it returns whatever is on screen at that spot, including other apps.

## Windows capture

Painter has no screenshot API, and Qt can't read its GPU-drawn 3D view. On Windows, `capture_viewport` and `capture_turntable` ask Windows to draw Painter's window into a bitmap with `PrintWindow` and `PW_RENDERFULLCONTENT`, then crop to the 3D view. That works while other windows cover Painter, but not while it is minimized.

Some GPU drivers hand back a black image. Then, with `SP_MCP_CAPTURE_METHOD=auto`, the capture copies the view from the screen instead, but only if Painter's view is the window actually in front at that spot, so another app is never captured. If something covers it, the tool says so; bring Painter to the front. Painter's log notes when the screen copy was used. `print` forces `PrintWindow` only and `screen` forces the screen copy.

Captures are in physical pixels, so display scaling (125%, 150%) is accounted for. `capture_channel` renders the texture itself and needs none of this.

## Limits

- `capture_viewport` and `capture_turntable` need Painter's window not to be minimized. On macOS they also need Screen Recording permission and an awake display; on Windows, a capture that falls back to the screen needs Painter in front. `capture_channel` doesn't need any of these.
- The Windows transport and capture haven't been live-tested in Painter yet; see the top of this file.
- Painter's Python API has no brush strokes, so paint layers can't be drawn by script.
- No tool adds a stack channel such as Opacity. Use `execute_python` for that.
- Exported textures and meshes have not been tested in Roblox yet.
