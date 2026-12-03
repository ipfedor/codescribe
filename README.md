# CODESCRIBE

_/koh-DEH-skribe/_

CODESYS plaintext import and export scripts.

No python installation is required to use the scripts as CODESYS ships with its own copy of Python 2.

CODESCRIBE supplies CODESYS scripts to:

- export a project to plaintext files that can be tracked in source control, as well as edited in other editors
- import plaintext files back into a CODESYS project for uploading / debugging / etc
- generate a "template" project by making a copy of the current project and deleting all exportable objects
- update the current working project from a template by copying the template file and importing plaintext files

![toolbar](docs/toolbar.png)

With CODESCRIBE, a CODESYS project like this:
![example_project_codesys](docs/example_project_codesys.png)

Becomes a plaintext project like this:
![example_project_vscode](docs/example_project_vscode.png)

The following items are exported:

- Folders
- POUs
- EVLs
- EVCs
- Task Configurations
- DUTs
- Methods
- Properties
- Actions
- Transitions
- Communication Devices\*

\*see [Exporting and Importing Communication Devices](#exporting-and-importing-communication-devices)

Items are exported in formatted structured text (`.st`) where possible, and in native CODESYS xml everywhere else.

### Reading graphical POUs (LD / FBD)

Ladder and Function Block Diagram POUs have no textual implementation, so they export as native xml. Alongside that xml, Export also writes a derived read-only `.txt` with the declaration and a diagram of each network (for git diffs / review). Import ignores `.txt`; the native xml remains the only import source. SFC and CFC are not rendered yet (xml only).

To skip `.txt` generation (faster export; no PLCopen re-export / diagram work): set `CODESCRIBE_SKIP_LADDER_TXT=1` in `.env` or the process environment. Default is on. Existing `.txt` files are not deleted.

To render an exported PLCopen file by hand (or ASCII / equivalent ST):

```
python tools/ladder/render.py --charset ascii MyPou.xml
python tools/ladder/render.py --format st MyPou.xml
```

Visualisations export as `<name>.vis.xml` so they cannot collide with a same-named POU’s `.xml`.

## Project Templates

The intention of CODESCRIBE is not to export a complete copy of the project, but to only export the implementation logic of the project, enabling collaboration via git and other source control methods. An empty, but configured, underlying project file should also be committed to the repo to manage any other configuration that CODESYS provides (e.g. project level configuration, device configuration). For example, `Example Project_template_v1.project`:

![example_template_file](docs/example_template_file.png)

_Note, it is recommended to not source control the actual working copy of the project (`Example Project.project`) to avoid duplication._

A template file can be generated from an existing project file by using the `Save As Template` script. This script will copy the project, give it the appropriate name and delete any objects that can be imported by CODESCRIBE. If an existing project following the template naming scheme is found, the new template will use an incremented version number.

To generate a project from a template file, you need two things: the `<project_name>_template_v<X>.project` file and a folder named `<project_name>` with the files exported by the `Export To Files` script. To generate a project, copy the template project in the same location and rename it to `<project_name>.project`. Open the copy with CODESYS and use the `Import From Files` button to import the project files.

## Exporting and Importing Communication Devices

Two layouts are supported:

1. **IFM-style `Communication` node** — top-level devices under `Communication` are exported to `Device/communication/<name>/` (children only, as before).
2. **Device tree siblings of PLC Logic** — Ethernet, Modbus, and other fieldbus devices that sit next to `Plc Logic` / `Application` under the PLC device:
   - Parent **with nested children** (Modbus slaves, bus-expansion modules) → `Device/devices/<parent>/<child>.xml` (recursive native export **per child**, same idea as `communication/`). Parent-only `export_native(recursive=True)` often writes an empty EntryList stub on XS Studio.
   - Leaf top-level device → `Device/devices/<name>.xml`.
   - **Import** accepts both the nested-folder layout and legacy flat `devices/<name>.xml` files.

The Application branch (POUs, GVLs, etc.) is still exported only from `Device/application/`.

### PLC Logic only

**Export PLC Logic To Files** / **Import PLC Logic From Files** sync only `Device/application/` (CODESYS **Plc Logic** → **Application**: POUs, GVLs, DUTs, …). They do not write or import `Device/devices/` or `Device/communication/`. Task Configuration, visualisations, Visualization Manager, RecipeManager and `PersistentVariables.xml` follow the same import skip rules as full **Import From Files**.

Use **Export To Files** / **Import From Files** for a full sync including fieldbus devices.

### Selecting / ignoring Application blocks

CODESYS ScriptEngine cannot read the Devices/POUs tree selection, so filters are file-based. Put them in the export root (`<project_name>/` next to the `.project`) or beside the `.project`:

- `.codescribeignore` — one name or `Folder/Name` per line (`#` comments); skipped on **export and import**. Optional `*` wildcards.
- `.codescribeselect` — if present and non-empty, **only** these blocks are synced; ignore still excludes matches. Final set = (all if no select else select) minus ignore.

Examples to copy/rename: [`.codescribeignore.example`](.codescribeignore.example), [`.codescribeselect.example`](.codescribeselect.example) (repo root → place as `.codescribeignore` / `.codescribeselect` in the export root).

With an active filter, export **merges** into the existing Application folder (does not wipe skipped objects), and import does not remove skipped project objects as orphans. Full **Export/Import To Files** then syncs Application only (devices/communication are left alone while the filter is active).

**To disable fieldbus export for a project**, add a folder named `_NO_EXPORT` as a direct child of the PLC device (same name as used under `Communication` for the legacy path).

**Legacy `Communication`-only disable:** `_NO_EXPORT` directly under `Communication` still skips the IFM communication export only.

## Export folder locked (Windows)

`Export To Files` writes into a staging folder next to the project (`<project_name>.codescribe_export_staging`), then replaces `<project_name>/`. If the target folder is open in Explorer, another IDE, git, or antivirus, replacement may fail — the export is still complete in the staging folder and the script prints its path. Close the lock, then re-run export or rename the staging folder manually.

To keep staging (and `.codescribe_discard_*` / leftover staging renames) **outside** the git/Cursor project tree, set `CODESCRIBE_EXPORT_STAGING_ROOT` (Windows user env or `.env` in the codescribe repo root — see below) to a writable directory, e.g. `C:\Temp\codescribe_staging`. Staging then uses `<root>\<project_folder_name>.codescribe_export_staging`. Unset the variable to restore the default (staging beside the export folder). Changes in `.env` apply on the next export/import without restarting CODESYS; Windows user/system env still requires a restart after you change it outside the IDE.

### `.env` (recommended)

Copy `.env.example` to `.env` in the **codescribe repo root** (same folder as `config.json`, parent of `src/`). After `install.bat`, that file is the same path as `<IDE install>\Script Commands\codescribe\.env` when the installer symlink is used. You can also set Windows env `CODESCRIBE_DOTENV` to point at another file. Script Commands reload `.env` at each export (`begin_export_folder`) and full/changed import; keys already present in the process environment (Windows) are not overridden. Re-run `install.bat` to copy a new repo `.env` into the install tree only if `codescribe\.env` there does not exist yet (existing install `.env` is kept).

## Out of memory in CodeSYS

Large exports no longer delete hundreds of files up front (`rmtree`); old folders are **renamed aside** (`.codescribe_discard_*`, `.codescribe_backup_*`) and can be removed later in Explorer.

If `System.OutOfMemoryException` persists: close other projects, restart CodeSYS, set `CODESCRIBE_SKIP_XML_CONVERTER=1` in `.env` or user env and run `codesys_export_to_st.py` manually in a shell after export. The export log prints each object name (`Device:`, `Exporting:`) so you can see where it stopped.

### XS Studio / XML converter

By default, export in XS Studio runs the external XML→ST converter for **all** diagrams including LD and CFC.

To **skip LD/CFC** conversion only (opt-in): `CODESCRIBE_SKIP_LD_CFC_XS_STUDIO=1` or an empty flag file `skip_ld_cfc_xs_studio` in the codescribe repo root (see `skip_ld_cfc_xs_studio.example`).

To **skip the entire subprocess** on XS Studio (e.g. Kaspersky PDM): `CODESCRIBE_SKIP_XML_CONVERTER_ON_XS_STUDIO=1` or flag file `skip_xml_converter_xs_studio`. A `RUN_XML_CONVERTER.cmd` is still written in the export folder for manual runs outside the IDE.

## Import changed only (git)

**Import Changed From Files** imports only files under `Device/application/` that differ from git `HEAD` (uncommitted + staged changes, new untracked files). Deleted files are removed from the project.

It does **not** import `Device/devices/` (Modbus / expansion modules) or `Device/communication/`. For those, use **Import From Files**.

Compare against another ref (e.g. remote main): set `CODESCRIBE_IMPORT_GIT_BASE=origin/main`.

Requires a git repository containing the export folder. Use **Import From Files** for a full sync (application + devices + communication).

## Status

CODESCRIBE has been tested only on CODESYS V3.5 SP11, using the project structure supplied by the IFM CR711s packages.

## Installing

### Using the install script

Using the install script requires Python 3 to be installed on your system (https://www.python.org/downloads/).

Once the repo is cloned, copy `.env.example` to `.env` and edit values if needed, then run `install.bat` as administrator. This will in turn run `install.py` (symlink to repo and optional first-time copy of `.env`).

Once installed, proceed to [Adding the Script Toolbar to CODESYS](#adding-the-script-toolbar-to-codesys).

### Installing manually

Copy `config.json` to `C:\<CODESYS INSTALL LOCATION>\CODESYS\Script Commands`. The `Script Commands` folder may need to be created.

Open the copy of `config.json` and edit the `"Icon"` and `"Path"` fields to point to their respective locations in cloned repo (under `src` and `icons`). For example, this config:

```json
"Icon": "export_to_files.ico",
"Path": "script_export_to_files.py",
```

Should be changed to:

```json
"Icon": "<PATH TO REPO>\\icons\\export_to_files.ico",
"Path": "<PATH TO REPO>\\src\\script_export_to_files.py",
```

_NOTE: the escaped backslashes (`\\`) are required for windows paths in json_

Once installed, proceed to [Adding the Script Toolbar to CODESYS](#adding-the-script-toolbar-to-codesys).

## Adding the Script Toolbar to CODESYS

1. Select Tools -> Customize

    ![Step 1](docs/step_1.png)

2. Select Toolbars

    ![Step 2](docs/step_2.png)

3. Select the blank toolbar at the bottom of the list and click "Add toolbar". Call it `Scripts`.

    ![Step 3](docs/step_3.png)

4. Expand `Scripts`, select the blank spot and click "Add command"

    ![Step 4](docs/step_4.png)

5. Under Categories, scroll down, select ScriptEngine Commands and pick the script you want to add

    - Scripts supplied by this repo include `Export To Files`, `Export PLC Logic To Files`, `Import From Files`, `Import PLC Logic From Files`, `Save As Template` and `Update From Template`

    ![Step 5](docs/step_5.png)

6. Repeat the process to add the other scripts

    ![Step 6](docs/step_6.png)

7. Click OK to save changes

    ![Step 7](docs/step_7.png)

8. You should now have new icons available in your toolbar

    ![Step 8](docs/step_8.png)

## CODESYS Scripting Docs

- https://help.codesys.com/webapp/idx-scriptingengine;product=ScriptEngine;version=3.5.10.0 (dead link)
- `C:\<CODESYS INSTALL LOCATION>\CODESYS\Online Help\en\ScriptEngine.chm`
- [ScriptEngine V3.5 SP11 API Reference (converted from CHM)](docs/references/codesys_scriptengine_v3.5_sp11_api_reference.md)

## Similar Projects

- https://github.com/18thCentury/CodeSys
