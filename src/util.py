# -*- coding: utf-8 -*-
# REMEMBER: this is python 2.7
import codecs
import errno
import os
import shutil
import subprocess
import sys
import time
import warnings

try:
    unicode  # noqa: F821 - builtin on Python 2
except NameError:
    unicode = str  # Python 3 (ladder tests / offline tools)

warnings.filterwarnings(
    "ignore",
    category=DeprecationWarning,
    message="sys.exc_clear",
)

import scriptengine  # type: ignore

from object_type import get_object_type


def open_utf8(path, mode="r"):
    """UTF-8 text I/O safe on IronPython ScriptEngine (upstream issue #41).

    io.open(..., encoding=...) can silently fall back to the ANSI code page on
    IronPython 2.7; codecs.open is the reliable UTF-8 path for non-ASCII text.
    """
    return codecs.open(path, mode, encoding="utf-8")


def print_python_version():
    print("Python version: " + sys.version)


def assert_project_open():
    if scriptengine.projects.primary is None:
        raise ValueError("You must have a project open!")


def assert_path_exists(path):
    # Windows Python 2.7: filesystem APIs need unicode (wide WinAPI) or mbcs.
    # Encoding to UTF-8 bytes breaks Cyrillic paths (exists→False, mojibake in errors).
    path = resolve_export_folder(_to_unicode_path(path))
    if not os.path.exists(path):
        raise ValueError(u"Path " + path + u" does not exist")


def first_or_none(lst):
    return next(iter(lst), None)


def first_of_type_or_error(lst, obj_type, err):
    for obj in lst:
        if get_object_type(obj) == obj_type:
            return obj
    raise ValueError(err)


def first_of_type_or_none(lst, obj_type):
    for obj in lst:
        if get_object_type(obj) == obj_type:
            return obj
    return None


def first_or_error(lst, err):
    try:
        return next(iter(lst))
    except StopIteration:
        raise ValueError(err)

def log_elapsed(label, t0):
    """Light timing line for export/import phases (CODESYS Messages)."""
    try:
        elapsed = time.time() - t0
    except Exception:
        return
    safe_print(u"  timing: " + ensure_unicode_path(label) + u" " + (u"%.2fs" % elapsed))


def safe_print(msg):
    """
    Print to XS Studio / CODESYS Messages.

    Do NOT encode unicode paths as UTF-8 bytes — the host treats stdout as
    ANSI/mbcs, so UTF-8 becomes mojibake (ÐœÐ¸Ñ€Ð°Ñ‚Ð¾Ñ€Ð³...). Prefer unicode
    print; fall back to mbcs.
    """
    if msg is None:
        return
    if not isinstance(msg, (unicode, str)):
        try:
            msg = unicode(msg)
        except Exception:
            msg = str(msg)
    if isinstance(msg, unicode):
        try:
            print(msg)
            return
        except Exception:
            pass
        try:
            print(msg.encode("mbcs", "replace"))
            return
        except Exception:
            pass
        try:
            print(msg.encode("utf-8", "replace"))
            return
        except Exception:
            return
    try:
        print(msg)
    except Exception:
        try:
            print(repr(msg))
        except Exception:
            pass

def fix_encoding(name):
    """
    Исправляет Mojibake: если name — это байтовая строка, которая выглядит как
    UTF-8, но ошибочно интерпретируется как Latin-1, преобразует в правильную Unicode.
    """
    if isinstance(name, unicode):
        return name
    # Пытаемся перекодировать из Latin-1 в UTF-8
    try:
        # Сначала декодируем как Latin-1 (получаем искажённые символы), затем кодируем в UTF-8 и декодируем в Unicode
        return name.decode('latin-1').encode('utf-8').decode('utf-8')
    except (UnicodeDecodeError, UnicodeEncodeError):
        # Если не получилось, возвращаем как есть
        return name.decode('utf-8', errors='replace')

def _try_utf8_mojibake_unicode(text):
    """UTF-8 байты, ошибочно прочитанные как Latin-1 (типичный вывод CODESYS в лог)."""
    if not isinstance(text, unicode):
        return text
    try:
        return text.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return text


def _to_unicode_path(path):
    if isinstance(path, unicode):
        return path
    if isinstance(path, str):
        try:
            return path.decode("mbcs")
        except UnicodeDecodeError:
            pass
        return fix_encoding(path)
    return path


def _match_path_entry(parent, name, want_dir=None):
    """
    Return existing unicode entry under parent matching name (exact or mojibake).
    want_dir: True=dirs only, False=files only, None=either.
    """
    if not name:
        return None

    def _ok(full):
        if want_dir is True:
            return os.path.isdir(full)
        if want_dir is False:
            return os.path.isfile(full)
        return os.path.exists(full)

    candidate = os.path.join(parent, name)
    if _ok(candidate):
        return candidate
    fixed = _try_utf8_mojibake_unicode(name)
    candidate = os.path.join(parent, fixed)
    if fixed != name and _ok(candidate):
        return candidate
    try:
        entries = os.listdir(parent)
    except Exception:
        return None
    for entry in entries:
        full = os.path.join(parent, entry)
        if not _ok(full):
            continue
        if entry == name or entry == fixed:
            return full
        if _try_utf8_mojibake_unicode(entry) in (name, fixed):
            return full
    return None


def resolve_export_folder(path):
    """
    Возвращает путь так, как он реально существует на диске.
    Исправляет mojibake и расхождение unicode/str из project.path.
    Walks segments so nested Cyrillic folders resolve even if only some names are wrong.
    """
    path = _to_unicode_path(path)
    if os.path.exists(path):
        return path

    fixed = _try_utf8_mojibake_unicode(path)
    if fixed != path and os.path.exists(fixed):
        return fixed

    drive, tail = os.path.splitdrive(path)
    if drive:
        cur = drive + u"\\"
        rest = tail.lstrip(u"\\/")
    elif path.startswith(u"\\\\"):
        # UNC: keep as-is if we cannot safely rewrite
        return path
    else:
        if hasattr(os, "getcwdu"):
            cur = os.getcwdu()
        else:
            cur = _to_unicode_path(os.getcwd())
        rest = path

    if not rest:
        return path

    segments = [s for s in rest.replace(u"/", u"\\").split(u"\\") if s]
    if not segments:
        return path

    for i, seg in enumerate(segments):
        is_last = i == len(segments) - 1
        matched = _match_path_entry(cur, seg, want_dir=None if is_last else True)
        if matched is None:
            return os.path.join(cur, *segments[i:])
        cur = matched
    return cur


def ensure_unicode_path(path):
    """Преобразует байтовый путь в unicode с исправлением кодировки"""
    return resolve_export_folder(path)


EXPORT_STAGING_SUFFIX = u".codescribe_export_staging"
EXPORT_DISCARD_PREFIX = u".codescribe_discard_"
EXPORT_BACKUP_PREFIX = u".codescribe_backup_"

# Set by begin_export_folder(); used to map staging paths → live export paths.
_active_export_target = None
_active_export_staging = None

# Native export_native empty EntryList stubs are ~311 bytes on XS Studio / CODESYS.
EMPTY_NATIVE_EXPORT_MAX_BYTES = 512


def _export_staging_root_from_env():
    """Optional directory for export staging (see CODESCRIBE_EXPORT_STAGING_ROOT)."""
    env = os.environ.get("CODESCRIBE_EXPORT_STAGING_ROOT", "").strip()
    if not env:
        return None
    return ensure_unicode_path(env)


def export_staging_folder_for_target(target_folder):
    """
    Writable staging path for an export into ``target_folder``.

    Default: ``<target_folder>.codescribe_export_staging`` beside the project.
    With ``CODESCRIBE_EXPORT_STAGING_ROOT``: ``<root>/<basename(target)>.codescribe_export_staging``.
    """
    target = ensure_unicode_path(target_folder)
    root = _export_staging_root_from_env()
    if root:
        base = os.path.basename(os.path.normpath(target))
        if not base:
            base = u"export"
        return ensure_unicode_path(os.path.join(root, base + EXPORT_STAGING_SUFFIX))
    return target + EXPORT_STAGING_SUFFIX


def export_backup_folder_for_target(target_folder, timestamp=None):
    """
    Directory for export backup (full tree or partial PLC Logic subtree).

    Same layout policy as ``export_staging_folder_for_target``: beside the live
    export folder by default, or under ``CODESCRIBE_EXPORT_STAGING_ROOT`` when set.
    """
    target = ensure_unicode_path(target_folder)
    ts = timestamp or _export_dir_timestamp()
    label = EXPORT_BACKUP_PREFIX + ts
    root = _export_staging_root_from_env()
    if root:
        base = os.path.basename(os.path.normpath(target))
        if not base:
            base = u"export"
        return ensure_unicode_path(os.path.join(root, base + label))
    return target + label


def _path_is_under(path, root):
    path = ensure_unicode_path(path)
    root = ensure_unicode_path(root)
    path_n = os.path.normcase(os.path.normpath(path))
    root_n = os.path.normcase(os.path.normpath(root))
    if path_n == root_n:
        return True
    sep = os.sep
    if not root_n.endswith(sep):
        root_n = root_n + sep
    return path_n.startswith(root_n)


def _set_active_export_staging(target_folder, staging_folder):
    global _active_export_target, _active_export_staging
    _active_export_target = ensure_unicode_path(target_folder)
    _active_export_staging = ensure_unicode_path(staging_folder)


def _clear_active_export_staging():
    global _active_export_target, _active_export_staging
    _active_export_target = None
    _active_export_staging = None


def clear_active_export_staging():
    """Сброс пары staging/live после конвертера (begin_export_folder)."""
    _clear_active_export_staging()


def live_export_path_from_staging(path, target_folder=None):
    """
    Map a path under export staging → the same relative path under the live
    export folder (``target_folder``).

    Staging exports start empty; the previous good native XML lives under the
    live export folder. Used to avoid replacing a full Modbus/device dump with
    a hollow EntryList stub when export_native flakes.

    When staging is beside the project (default), stripping ``EXPORT_STAGING_SUFFIX``
    from the path works. When staging is under ``CODESCRIBE_EXPORT_STAGING_ROOT``,
    use the active export pairing from ``begin_export_folder()`` or pass
    ``target_folder`` explicitly.
    """
    path = ensure_unicode_path(path)
    target = target_folder or _active_export_target
    staging = _active_export_staging
    if target is not None and staging is not None and _path_is_under(path, staging):
        target = ensure_unicode_path(target)
        staging = ensure_unicode_path(staging)
        rel = os.path.relpath(path, staging)
        if rel == u".":
            return target
        return ensure_unicode_path(os.path.join(target, rel))

    if target_folder is not None:
        target = ensure_unicode_path(target_folder)
        expected_staging = export_staging_folder_for_target(target)
        if _path_is_under(path, expected_staging):
            rel = os.path.relpath(path, expected_staging)
            if rel == u".":
                return target
            return ensure_unicode_path(os.path.join(target, rel))

    marker = EXPORT_STAGING_SUFFIX
    idx = path.find(marker)
    if idx < 0:
        return path
    return path[:idx] + path[idx + len(marker) :]


class ExportFolderLockedError(EnvironmentError):
    """Target export directory could not be replaced (often locked on Windows)."""


def _rmtree_onerror(func, path, exc_info):
    # Help shutil.rmtree with read-only files (common in git checkouts on Windows).
    import stat

    exc = exc_info[1]
    if isinstance(exc, EnvironmentError) and os.path.exists(path):
        os.chmod(path, stat.S_IWRITE)
        func(path)
        return
    raise exc


def _rmtree_retry(path, retries=3, delay_sec=0.5):
    path = ensure_unicode_path(path)
    last_err = None
    for attempt in range(retries):
        try:
            if os.path.exists(path):
                shutil.rmtree(path, onerror=_rmtree_onerror)
            return
        except (OSError, IOError) as e:
            last_err = e
            if attempt + 1 < retries:
                time.sleep(delay_sec)
    raise last_err


def _export_dir_timestamp():
    return time.strftime("%Y%m%d%H%M%S")


def _rename_aside_existing_dir(path, label_prefix, allow_rmtree_fallback=True):
    """
    Move an existing directory aside instead of deleting it.

    Mass delete (shutil.rmtree) on large exports from inside CodeSYS often triggers
    System.OutOfMemoryException in the .NET host.
    """
    path = ensure_unicode_path(path)
    if not os.path.exists(path):
        return None
    aside = path + label_prefix + _export_dir_timestamp()
    try:
        os.rename(path, aside)
        safe_print(u"Moved aside: " + aside)
        return aside
    except (OSError, IOError):
        if not allow_rmtree_fallback:
            raise
        safe_print(u"Warning: rename failed, falling back to rmtree for: " + path)
        _rmtree_retry(path)
        return None


def _move_existing_dir_to_aside(path, aside_path, allow_rmtree_fallback=True):
    """
    Move an existing directory to ``aside_path`` (rename, or copy+delete cross-volume).

    Unlike ``_rename_aside_existing_dir``, the destination path is explicit (e.g. under
    ``CODESCRIBE_EXPORT_STAGING_ROOT``).
    """
    path = ensure_unicode_path(path)
    aside_path = ensure_unicode_path(aside_path)
    if not os.path.exists(path):
        return None
    aside_parent = os.path.dirname(aside_path)
    if aside_parent and (not os.path.isdir(aside_parent)):
        os.makedirs(aside_parent)
    try:
        os.rename(path, aside_path)
        safe_print(u"Moved aside: " + aside_path)
        return aside_path
    except (OSError, IOError) as rename_err:
        try:
            safe_print(u"Warning: rename aside failed, attempting copy+delete")
            shutil.copytree(path, aside_path)
            _rmtree_retry(path)
            safe_print(u"Moved aside (copy): " + aside_path)
            return aside_path
        except (OSError, IOError):
            if not allow_rmtree_fallback:
                raise rename_err
            safe_print(u"Warning: move aside failed, falling back to rmtree for: " + path)
            _rmtree_retry(path)
            return None


def begin_export_folder(target_folder):
    """
    Prepare a writable staging directory for export.

    Export scripts write here first; finalize_export_folder() swaps it into
    target_folder when possible. This avoids losing the whole export when the
    destination folder is locked (Explorer, IDE, git, antivirus, etc.).

    Optional env ``CODESCRIBE_EXPORT_STAGING_ROOT``: staging and discard folders
    live under that directory instead of next to the project tree.
    """
    load_dotenv_if_present()
    target = ensure_unicode_path(target_folder)
    staging = export_staging_folder_for_target(target)
    root = _export_staging_root_from_env()
    if root:
        if not os.path.isdir(root):
            os.makedirs(root)
    _rename_aside_existing_dir(staging, EXPORT_DISCARD_PREFIX)
    os.mkdir(staging)
    _set_active_export_staging(target, staging)
    return staging


def _export_locked_message(target, staging, err):
    return (
        u"Cannot replace export folder (it may be locked by another program):\n"
        u"  Target: " + target + u"\n"
        u"  Completed export saved at: " + staging + u"\n"
        u"  Error: " + unicode(err) + u"\n\n"
        u"Close programs using the target folder (Explorer window, IDE, git client, "
        u"antivirus scan), then either re-run export or manually replace the target "
        u"folder with the staging folder above."
    )


def _copy_file(src, dst):
    # Copy with overwrite. Keep simple to reduce memory pressure.
    src = ensure_unicode_path(src)
    dst = ensure_unicode_path(dst)
    parent = os.path.dirname(dst)
    if parent and (not os.path.exists(parent)):
        os.makedirs(parent)
    with open(src, "rb") as rf:
        with open(dst, "wb") as wf:
            while True:
                chunk = rf.read(1024 * 1024)
                if not chunk:
                    break
                wf.write(chunk)


def _sync_tree_overwrite(src_root, dst_root):
    """
    Best-effort sync: overwrite/create files from src_root into dst_root.
    Does NOT delete files that disappeared from src_root.
    """
    src_root = ensure_unicode_path(src_root)
    dst_root = ensure_unicode_path(dst_root)
    for root, _dirs, files in os.walk(src_root):
        rel = os.path.relpath(root, src_root)
        dst_dir = dst_root if rel == "." else os.path.join(dst_root, rel)
        if not os.path.exists(dst_dir):
            os.makedirs(dst_dir)
        for fn in files:
            _copy_file(os.path.join(root, fn), os.path.join(dst_dir, fn))


def _replace_dir_with_staging(
    live_path, staging_path, export_target=None, backup_root=None
):
    """
    Replace one live directory with a staging directory (rename-aside, then rename).

    If the live folder is locked, fall back to file sync overwrite (same as
    finalize_export_folder): new/changed files are copied; vanished files may remain.

    When ``backup_root`` and ``export_target`` are set (PLC Logic finalize), the
    previous live tree is moved under ``backup_root`` preserving relative paths
    from ``export_target`` — not renamed beside the live folder as
    ``application.codescribe_backup_*``.
    """
    live_path = ensure_unicode_path(live_path)
    staging_path = ensure_unicode_path(staging_path)
    if not os.path.isdir(staging_path):
        return
    parent = os.path.dirname(live_path)
    if parent and (not os.path.isdir(parent)):
        os.makedirs(parent)
    if os.path.exists(live_path):
        try:
            if backup_root is not None and export_target is not None:
                export_target = ensure_unicode_path(export_target)
                backup_root = ensure_unicode_path(backup_root)
                rel = os.path.relpath(live_path, export_target)
                aside = ensure_unicode_path(os.path.join(backup_root, rel))
                _move_existing_dir_to_aside(
                    live_path, aside, allow_rmtree_fallback=False
                )
            else:
                _rename_aside_existing_dir(
                    live_path, EXPORT_BACKUP_PREFIX, allow_rmtree_fallback=False
                )
        except (OSError, IOError) as e:
            try:
                safe_print(u"Warning: folder locked, attempting file sync overwrite")
                _sync_tree_overwrite(staging_path, live_path)
                safe_print(u"Export synced into locked folder: " + live_path)
                return
            except Exception:
                raise ExportFolderLockedError(
                    _export_locked_message(live_path, staging_path, e)
                )
    try:
        os.rename(staging_path, live_path)
        return
    except (OSError, IOError) as e:
        try:
            safe_print(u"Warning: rename failed, attempting file sync overwrite")
            if not os.path.exists(live_path):
                os.makedirs(live_path)
            _sync_tree_overwrite(staging_path, live_path)
            safe_print(u"Export synced into: " + live_path)
            return
        except Exception:
            raise ExportFolderLockedError(
                _export_locked_message(live_path, staging_path, e)
            )


def finalize_export_named_subfolders(target_folder, staging_folder, subfolder_name):
    """
    Replace only ``<device>/<subfolder_name>/`` under the live export folder.

    Leaves siblings such as ``devices/`` and ``communication/`` untouched.
    Returns the live subfolder paths that were replaced.
    """
    target = ensure_unicode_path(target_folder)
    staging = ensure_unicode_path(staging_folder)
    subfolder_name = _to_unicode_path(subfolder_name)
    try:
        if not os.path.isdir(staging):
            raise ValueError(u"Staging export folder does not exist: " + staging)
        if not os.path.isdir(target):
            os.makedirs(target)

        replaced = []
        backup_ts = _export_dir_timestamp()
        backup_root = None
        for device_name in os.listdir(staging):
            staging_device = ensure_unicode_path(os.path.join(staging, device_name))
            if not os.path.isdir(staging_device):
                continue
            staging_sub = ensure_unicode_path(
                os.path.join(staging_device, subfolder_name)
            )
            if not os.path.isdir(staging_sub):
                continue
            live_sub = ensure_unicode_path(
                os.path.join(target, device_name, subfolder_name)
            )
            if os.path.exists(live_sub):
                if backup_root is None:
                    backup_root = export_backup_folder_for_target(target, backup_ts)
            _replace_dir_with_staging(
                live_sub,
                staging_sub,
                export_target=target,
                backup_root=backup_root,
            )
            replaced.append(live_sub)

        _rename_aside_existing_dir(staging, EXPORT_DISCARD_PREFIX)
        return replaced
    finally:
        pass


def finalize_export_folder(target_folder, staging_folder):
    """Move a finished staging export into the target folder."""
    target = ensure_unicode_path(target_folder)
    staging = ensure_unicode_path(staging_folder)
    try:
        if not os.path.isdir(staging):
            raise ValueError(u"Staging export folder does not exist: " + staging)
        if os.path.exists(target):
            try:
                staging_root = _export_staging_root_from_env()
                if staging_root:
                    backup_path = export_backup_folder_for_target(target)
                    _move_existing_dir_to_aside(
                        target, backup_path, allow_rmtree_fallback=False
                    )
                else:
                    _rename_aside_existing_dir(
                        target, EXPORT_BACKUP_PREFIX, allow_rmtree_fallback=False
                    )
            except (OSError, IOError) as e:
                # Target folder is likely locked. Fallback: sync files into it.
                try:
                    safe_print(u"Warning: target locked, attempting file sync overwrite")
                    _sync_tree_overwrite(staging, target)
                    safe_print(u"Export synced into locked target: " + target)
                    return
                except Exception:
                    raise ExportFolderLockedError(
                        _export_locked_message(target, staging, e)
                    )

        try:
            os.rename(staging, target)
            return
        except (OSError, IOError) as e:
            # Rename denied can still allow file writes (Explorer open, indexers, etc.)
            try:
                safe_print(u"Warning: rename failed, attempting file sync overwrite")
                if not os.path.exists(target):
                    os.makedirs(target)
                _sync_tree_overwrite(staging, target)
                safe_print(u"Export synced into target: " + target)
                return
            except Exception:
                raise ExportFolderLockedError(_export_locked_message(target, staging, e))
    finally:
        pass


def finalize_export_folder_merge(target_folder, staging_folder):
    """
    Copy staging into the live export folder without deleting untouched files.

    Used when .codescribeselect / .codescribeignore limits the Application tree
    so a full folder replace would wipe objects that were intentionally skipped.
    """
    target = ensure_unicode_path(target_folder)
    staging = ensure_unicode_path(staging_folder)
    if not os.path.isdir(staging):
        raise ValueError(u"Staging export folder does not exist: " + staging)
    if not os.path.isdir(target):
        os.makedirs(target)
    safe_print(u"Merging filtered export into: " + target)
    _sync_tree_overwrite(staging, target)
    _rename_aside_existing_dir(staging, EXPORT_DISCARD_PREFIX)
    return target


def finalize_export_named_subfolders_merge(target_folder, staging_folder, subfolder_name):
    """
    Merge only ``<device>/<subfolder_name>/`` from staging into the live export.

    Leaves siblings and skipped Application objects on disk untouched.
    """
    target = ensure_unicode_path(target_folder)
    staging = ensure_unicode_path(staging_folder)
    subfolder_name = _to_unicode_path(subfolder_name)
    if not os.path.isdir(staging):
        raise ValueError(u"Staging export folder does not exist: " + staging)
    if not os.path.isdir(target):
        os.makedirs(target)

    merged = []
    for device_name in os.listdir(staging):
        staging_device = ensure_unicode_path(os.path.join(staging, device_name))
        if not os.path.isdir(staging_device):
            continue
        staging_sub = ensure_unicode_path(os.path.join(staging_device, subfolder_name))
        if not os.path.isdir(staging_sub):
            continue
        live_sub = ensure_unicode_path(
            os.path.join(target, device_name, subfolder_name)
        )
        live_parent = os.path.dirname(live_sub)
        if live_parent and (not os.path.isdir(live_parent)):
            os.makedirs(live_parent)
        if not os.path.isdir(live_sub):
            os.makedirs(live_sub)
        safe_print(u"Merging filtered PLC Logic into: " + live_sub)
        _sync_tree_overwrite(staging_sub, live_sub)
        merged.append(live_sub)

    _rename_aside_existing_dir(staging, EXPORT_DISCARD_PREFIX)
    return merged


def _codescribe_repo_roots():
    """
    Корни репозитория codescribe. realpath нужен, когда CODESYS запускает скрипт
    через symlink в Program Files (abspath остаётся в C:\\Program Files\\...).
    """
    here = os.path.dirname(os.path.abspath(__file__))
    roots = []
    for candidate in (os.path.dirname(here),):
        if candidate and candidate not in roots:
            roots.append(candidate)
    try:
        real_here = os.path.dirname(os.path.realpath(__file__))
        real_root = os.path.dirname(real_here)
        if real_root and real_root not in roots:
            roots.append(real_root)
    except Exception:
        pass
    return roots


def _strip_dotenv_value(val):
    val = val.strip()
    if len(val) >= 2 and val[0] == val[-1] and val[0] in (u'"', u"'"):
        return val[1:-1]
    return val


def _dotenv_env_key(key):
    key = key.strip()
    if not key:
        return None
    if isinstance(key, unicode):
        try:
            key = key.encode("ascii")
        except UnicodeEncodeError:
            return None
    return key


def _dotenv_env_value(val):
    if isinstance(val, unicode):
        return val.encode("utf-8")
    return val


def _apply_dotenv_line(line):
    stripped = line.strip()
    if not stripped or stripped.startswith(u"#"):
        return
    if u"=" not in line:
        return
    key_part, _, val_part = line.partition(u"=")
    env_key = _dotenv_env_key(key_part)
    if env_key is None:
        return
    if env_key in os.environ:
        return
    val = _strip_dotenv_value(val_part)
    os.environ[env_key] = _dotenv_env_value(val)


def _load_dotenv_file(path):
    path = _to_unicode_path(path)
    if not os.path.isfile(path):
        return
    try:
        with open_utf8(path, "r") as f:
            for line in f:
                _apply_dotenv_line(line.rstrip(u"\r\n"))
    except Exception:
        pass


def _dotenv_candidate_paths():
    paths = []
    seen = set()
    explicit = os.environ.get("CODESCRIBE_DOTENV", "").strip()
    if explicit:
        p = _to_unicode_path(explicit)
        if p not in seen:
            seen.add(p)
            paths.append(p)
    for root in _codescribe_repo_roots():
        p = os.path.join(_to_unicode_path(root), u".env")
        if p not in seen:
            seen.add(p)
            paths.append(p)
    return paths


def load_dotenv_if_present():
    """
    Load KEY=VALUE pairs from .env into os.environ.

    Windows / process env wins: existing keys are never overwritten.
    Reload-safe: call again after editing .env (e.g. each export/import).
    Search order: CODESCRIBE_DOTENV, then .env in each codescribe repo root
    (abspath and realpath when installed via symlink).

    Public (no leading ``_``): callers use ``from util import *``, which skips private names.
    """
    for path in _dotenv_candidate_paths():
        if os.path.isfile(path):
            _load_dotenv_file(path)


load_dotenv_if_present()


def _read_converter_path_file(repo_root):
    path_file = os.path.join(repo_root, "converter.path")
    if not os.path.isfile(path_file):
        return None
    try:
        with open_utf8(path_file, "r") as f:
            line = f.read().strip()
        if line and os.path.isfile(line):
            return ensure_unicode_path(line)
    except Exception:
        pass
    return None


def _converter_script_candidates(repo_root):
    return [
        os.path.normpath(os.path.join(repo_root, "..", "codesys-export-converter", "codesys_export_to_st.py")),
        os.path.normpath(os.path.join(repo_root, "codesys-export-converter", "codesys_export_to_st.py")),
        os.path.normpath(os.path.join(repo_root, "vendor", "codesys-export-converter", "codesys_export_to_st.py")),
        os.path.normpath(os.path.join(repo_root, "external", "codesys-export-converter", "codesys_export_to_st.py")),
    ]


def _find_codesys_export_converter_script():
    """
    Возвращает путь до `codesys_export_to_st.py`, если репозиторий/модуль подключён рядом с codescribe.
    Если не найден — возвращает None.
    """
    env_script = os.environ.get("CODESCRIBE_CONVERTER_SCRIPT", "").strip()
    if env_script:
        try:
            if os.path.isfile(env_script):
                return ensure_unicode_path(env_script)
        except Exception:
            pass

    for repo_root in _codescribe_repo_roots():
        from_file = _read_converter_path_file(repo_root)
        if from_file is not None:
            return from_file

        for p in _converter_script_candidates(repo_root):
            try:
                if os.path.exists(p):
                    return ensure_unicode_path(p)
            except Exception:
                pass
    return None


def _find_converter_launcher_cmd():
    for repo_root in _codescribe_repo_roots():
        bat = os.path.join(repo_root, "run_xml_converter.cmd")
        try:
            if os.path.isfile(bat):
                return ensure_unicode_path(bat)
        except Exception:
            pass
    return None


def _converter_diag_log_path(xml_root_folder):
    return os.path.join(ensure_unicode_path(xml_root_folder), u".codescribe-converter.log")


def _converter_diag_log(xml_root_folder, msg):
    try:
        with open_utf8(_converter_diag_log_path(xml_root_folder), "a") as f:
            f.write(ensure_unicode_path(msg) + u"\n")
    except Exception:
        pass


def _argv_for_subprocess(argv):
    """
    Python 2.7 on Windows: subprocess requires byte/str args, not unicode (EINVAL / errno 22).
    """
    out = []
    for arg in argv:
        if isinstance(arg, unicode):
            # Windows CreateProcess/shell need mbcs (ANSI), never utf-8 path bytes.
            try:
                arg = arg.encode("mbcs")
            except UnicodeEncodeError:
                arg = arg.encode("mbcs", "replace")
        elif not isinstance(arg, str):
            arg = str(arg)
        out.append(arg)
    return out


def _cmdline_for_shell(argv):
    parts = []
    for arg in _argv_for_subprocess(argv):
        if " " in arg or '"' in arg:
            parts.append('"' + arg.replace('"', '""') + '"')
        else:
            parts.append(arg)
    return " ".join(parts)


def _subprocess_env():
    """PATH у GUI-приложений (CODESYS) часто урезан — добавляем типичные пути Python."""
    env = dict(os.environ)
    extra = []
    windir = env.get("WINDIR", r"C:\Windows")
    extra.append(windir)
    for env_name in ("LOCALAPPDATA", "ProgramFiles", "ProgramFiles(x86)"):
        base = env.get(env_name)
        if not base:
            continue
        py_root = os.path.join(base, "Programs", "Python")
        if os.path.isdir(py_root):
            try:
                for ver in os.listdir(py_root):
                    extra.append(os.path.join(py_root, ver))
                    extra.append(os.path.join(py_root, ver, "Scripts"))
            except Exception:
                pass
    path = env.get("PATH", "")
    env["PATH"] = os.pathsep.join(extra) + os.pathsep + path
    return env


def _run_external_command(argv, use_shell=False, via_cmd=False):
    """
    Run a child process from CodeSYS (Py2.7). Tries argv list first, then shell fallback.
  via_cmd: запуск .cmd через cmd.exe /c (надёжнее, чем shell=True из IronPython).
    """
    env = _subprocess_env()
    if via_cmd:
        comspec = env.get("COMSPEC", r"C:\Windows\System32\cmd.exe")
        cmd_argv = [comspec, "/c"] + list(argv)
        argv_bytes = _argv_for_subprocess(cmd_argv)
        return subprocess.call(argv_bytes, shell=False, env=env)

    argv_bytes = _argv_for_subprocess(argv)
    if use_shell:
        return subprocess.call(_cmdline_for_shell(argv), shell=True, env=env)
    try:
        return subprocess.call(argv_bytes, shell=False, env=env)
    except (OSError, IOError) as e:
        if getattr(e, "errno", None) != 22:
            raise
    return subprocess.call(_cmdline_for_shell(argv), shell=True, env=env)


def _discover_python3_executables():
    found = []
    seen = set()

    def add(exe):
        exe = ensure_unicode_path(exe)
        key = exe.lower()
        if key in seen:
            return
        if os.path.isfile(exe):
            seen.add(key)
            found.append(exe)

    windir = os.environ.get("WINDIR", r"C:\Windows")
    add(os.path.join(windir, "py.exe"))

    for env_name in ("LOCALAPPDATA", "ProgramFiles", "ProgramFiles(x86)"):
        base = os.environ.get(env_name)
        if not base:
            continue
        py_root = os.path.join(base, "Programs", "Python")
        if not os.path.isdir(py_root):
            continue
        try:
            versions = sorted(os.listdir(py_root), reverse=True)
        except Exception:
            continue
        for ver in versions:
            add(os.path.join(py_root, ver, "python.exe"))

    return found


def _is_ascii_path(path):
    try:
        _to_unicode_path(path).encode("ascii")
        return True
    except UnicodeEncodeError:
        return False


def _ensure_dir(path):
    path = _to_unicode_path(path)
    if not os.path.isdir(path):
        os.makedirs(path)
    return path


def _converter_sidecar_dir():
    """
    Writable ASCII-only directory for converter sidecar files.
    Avoids tempfile.mkstemp on drive roots (e.g. D:\\) which fails in IronPython.
    """
    env = os.environ.get("CODESCRIBE_TEMP", "").strip()
    if env and _is_ascii_path(env):
        try:
            return _ensure_dir(env)
        except (OSError, IOError):
            pass

    for repo in _codescribe_repo_roots():
        if _is_ascii_path(repo):
            try:
                return _ensure_dir(os.path.join(repo, ".codescribe_tmp"))
            except (OSError, IOError):
                pass

    for env_name in ("TEMP", "TMP"):
        base = os.environ.get(env_name, "")
        if base and _is_ascii_path(base):
            try:
                return _ensure_dir(os.path.join(base, "codescribe"))
            except (OSError, IOError):
                pass

    windir = os.environ.get("WINDIR", r"C:\Windows")
    return _ensure_dir(os.path.join(windir, "Temp", "codescribe"))


def _write_converter_sidecar_path(path_value):
    """
    Записывает unicode-путь в UTF-8 sidecar-файл в ASCII-каталоге (без BOM).
    """
    path_value = ensure_unicode_path(path_value)
    sidecar_dir = _converter_sidecar_dir()
    base = os.path.join(
        sidecar_dir,
        "codescribe_xml_in_%d_%d" % (os.getpid(), int(time.time() * 1000000)),
    )
    for i in range(100):
        path = base + ("" if i == 0 else "_%d" % i) + ".path"
        if os.path.exists(path):
            continue
        with open_utf8(path, "w") as f:
            f.write(path_value)
        return path
    raise IOError(errno.EEXIST, "No usable temporary filename found")


def _write_converter_input_path_file(folder_path):
    """Sidecar with live export folder for ``--input-path-file``."""
    return _write_converter_sidecar_path(folder_path)


def _path_looks_like_export_staging(path, live_root=None):
    path = ensure_unicode_path(path)
    if EXPORT_STAGING_SUFFIX in path:
        return True
    if EXPORT_DISCARD_PREFIX in path:
        return True
    staging = _active_export_staging
    if staging is not None and _path_is_under(path, staging):
        return True
    root = live_root if live_root is not None else _active_export_target
    if root is not None:
        expected = export_staging_folder_for_target(root)
        if _path_is_under(path, expected):
            return True
    return False


def _resolve_converter_export_folder(xml_root_folder, target_folder=None):
    """
    Live absolute folder for XML->ST ``--inplace`` (never staging/discarded tree).
    """
    xml_root_folder = ensure_unicode_path(xml_root_folder)
    live_root = target_folder if target_folder is not None else _active_export_target
    if live_root is not None:
        live_root = ensure_unicode_path(live_root)

    folder = live_export_path_from_staging(xml_root_folder, target_folder=live_root)
    if live_root is not None:
        folder = live_export_path_from_staging(folder, target_folder=live_root)

    if live_root is not None and _path_is_under(xml_root_folder, live_root):
        if os.path.isdir(xml_root_folder) and not _path_looks_like_export_staging(
            xml_root_folder, live_root=live_root
        ):
            folder = xml_root_folder

    folder = ensure_unicode_path(os.path.normpath(os.path.abspath(folder)))

    if os.path.isdir(folder):
        return folder

    if live_root is not None and _path_is_under(xml_root_folder, live_root):
        candidate = ensure_unicode_path(
            os.path.normpath(os.path.abspath(xml_root_folder))
        )
        if os.path.isdir(candidate) and not _path_looks_like_export_staging(
            candidate, live_root=live_root
        ):
            return candidate

    return folder


def _env_truthy(name):
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes")


def _codescribe_flag_file(filename):
    for root in _codescribe_repo_roots():
        flag = os.path.join(root, filename)
        try:
            if os.path.isfile(flag):
                return True, flag
        except Exception:
            pass
    return False, None


def _converter_extra_args():
    extra = []
    if _should_skip_ld_cfc_in_converter():
        extra.append(u"--skip-ld-cfc")
    return extra


def _converter_command_candidates(
    script_path,
    input_path_file,
    launcher_cmd=None,
    extra_args=None,
    log_file_path=None,
    log_path_sidecar=None,
):
    if extra_args is None:
        extra_args = []
    if script_path is None:
        if launcher_cmd is not None:
            cmd = [launcher_cmd, input_path_file]
            if log_path_sidecar:
                cmd.append(log_path_sidecar)
            elif log_file_path:
                cmd.append(log_file_path)
            yield cmd, "cmd"
        return

    tail = (
        [script_path, "--input-path-file", input_path_file, "--inplace", "--dst-suffix", ".xml.st"]
        + list(extra_args)
    )
    if log_path_sidecar:
        tail = tail + [u"--log-path-file", ensure_unicode_path(log_path_sidecar)]
    elif log_file_path:
        tail = tail + [u"--log-file", ensure_unicode_path(log_file_path)]
    prefixes = []
    for exe in _discover_python3_executables():
        exe_l = exe.lower()
        if exe_l.endswith(os.path.sep + "py.exe"):
            prefixes.append([exe, "-3"])
        else:
            prefixes.append([exe])
    prefixes.extend([["py", "-3"], ["python3"], ["python"]])

    seen = set()
    for prefix in prefixes:
        key = tuple(prefix)
        if key in seen:
            continue
        seen.add(key)
        yield prefix + tail, "exe"

    if launcher_cmd is not None:
        cmd = [launcher_cmd, input_path_file]
        if log_path_sidecar:
            cmd.append(log_path_sidecar)
        elif log_file_path:
            cmd.append(log_file_path)
        yield cmd, "cmd"


def _converter_output_log_path(xml_root_folder):
    return os.path.join(ensure_unicode_path(xml_root_folder), u".codesys-export-converter.log")


def _is_xs_studio_host():
    """
    XS Studio — OEM CODESYS; PDM Kaspersky часто блокирует subprocess из IDE.
    """
    try:
        exe = sys.executable
        if isinstance(exe, str) and not isinstance(exe, unicode):
            try:
                exe = exe.decode("mbcs")
            except UnicodeDecodeError:
                exe = exe.decode("utf-8", "replace")
        if u"xs studio" in exe.lower():
            return True
    except Exception:
        pass
    try:
        for root in _codescribe_repo_roots():
            if u"xs studio" in root.lower():
                return True
    except Exception:
        pass
    return False


def _should_skip_external_converter():
    if _env_truthy("CODESCRIBE_SKIP_XML_CONVERTER"):
        return True, u"CODESCRIBE_SKIP_XML_CONVERTER is set"
    if _env_truthy("CODESCRIBE_FORCE_XML_CONVERTER"):
        return False, u""
    found, path = _codescribe_flag_file(u"skip_external_converter")
    if found:
        return True, u"skip_external_converter flag in " + path
    if _is_xs_studio_host():
        if _env_truthy("CODESCRIBE_SKIP_XML_CONVERTER_ON_XS_STUDIO"):
            return True, u"CODESCRIBE_SKIP_XML_CONVERTER_ON_XS_STUDIO is set (full converter skip)"
        found, path = _codescribe_flag_file(u"skip_xml_converter_xs_studio")
        if found:
            return True, u"skip_xml_converter_xs_studio flag in " + path
    return False, u""


def _should_skip_ld_cfc_in_converter():
    """
    Opt-in: skip XML->ST only for LD/CFC diagrams when export runs inside XS Studio.
    Disabled by default; enable with CODESCRIBE_SKIP_LD_CFC_XS_STUDIO=1 or
    skip_ld_cfc_xs_studio flag file in the codescribe repo root.
    """
    if not _is_xs_studio_host():
        return False
    if _env_truthy("CODESCRIBE_SKIP_LD_CFC_XS_STUDIO"):
        return True
    found, _ = _codescribe_flag_file(u"skip_ld_cfc_xs_studio")
    return found


def _write_manual_converter_launcher(xml_root_folder, script_path, log_file_path=None):
    """
    Создаёт RUN_XML_CONVERTER.cmd в папке экспорта — запускать вручную вне IDE.
    """
    xml_root_folder = ensure_unicode_path(xml_root_folder)
    path_marker = os.path.join(xml_root_folder, u".codescribe_export_path.txt")
    with open_utf8(path_marker, "w") as f:
        f.write(xml_root_folder)

    bat_path = os.path.join(xml_root_folder, u"RUN_XML_CONVERTER.cmd")
    script_path = ensure_unicode_path(script_path)
    log_arg = u""
    if log_file_path:
        log_arg = u' --log-file "' + ensure_unicode_path(log_file_path) + u'"'
    lines = [
        u"@echo off",
        u"setlocal",
        u'cd /d "%~dp0"',
        u'set "PF=%~dp0.codescribe_export_path.txt"',
        u'if not exist "%PF%" (echo Missing .codescribe_export_path.txt & pause & exit /b 1)',
    ]
    if script_path:
        lines.extend(
            [
                u'if exist "%WINDIR%\\py.exe" (',
                u'  "%WINDIR%\\py.exe" -3 "' + script_path + u'" --input-path-file "%PF%" --inplace --dst-suffix .xml.st' + log_arg,
                u"  goto :done",
                u")",
                u'python "' + script_path + u'" --input-path-file "%PF%" --inplace --dst-suffix .xml.st' + log_arg,
                u":done",
            ]
        )
    else:
        lines.append(u"echo Converter script not found. Set converter.path in codescribe.")
    lines.extend([u"echo.", u"pause"])
    with open_utf8(bat_path, "w") as f:
        f.write(u"\r\n".join(lines) + u"\r\n")
    return bat_path


def _verify_converter_output(xml_root_folder, log_root_folder=None):
    log_dir = log_root_folder if log_root_folder is not None else xml_root_folder
    log_path = _converter_output_log_path(log_dir)
    if not os.path.isfile(log_path):
        return False, u"missing .codesys-export-converter.log (converter did not run)"

    xml_st_count = 0
    try:
        for dp, _, files in os.walk(xml_root_folder):
            for fn in files:
                name = fn if isinstance(fn, unicode) else _to_unicode_path(fn)
                if name.lower().endswith(u".xml.st"):
                    xml_st_count += 1
    except Exception as e:
        return False, u"walk failed: " + unicode(e)

    if xml_st_count < 1:
        return False, u"no .xml.st files produced"
    return True, u"xml.st count: " + unicode(xml_st_count)


def try_run_codesys_export_converter(xml_root_folder, target_folder=None):
    """
    Пытается запустить внешний конвертер XML->ST (Python 3) по папке экспорта.
    Если репозиторий конвертера не подключён/не найден — ничего не делает.

    ``xml_root_folder`` — каталог с XML для конвертера (весь экспорт или
    например ``Device\\application``).

    ``target_folder`` — live export root (``get_src_folder``): сюда пишется
    ``.codescribe-converter.log``; также нужен для маппинга staging → live при
    ``CODESCRIBE_EXPORT_STAGING_ROOT``.
    """
    xml_root_folder = ensure_unicode_path(xml_root_folder)
    convert_folder = _resolve_converter_export_folder(
        xml_root_folder, target_folder=target_folder
    )

    live_root = target_folder if target_folder is not None else _active_export_target
    if live_root is not None:
        log_folder = live_export_path_from_staging(
            ensure_unicode_path(live_root), target_folder=live_root
        )
    else:
        log_folder = convert_folder
    converter_output_log = _converter_output_log_path(log_folder)
    try:
        with open_utf8(_converter_diag_log_path(log_folder), "w") as f:
            f.write(u"codescribe XML converter log\n")
    except Exception:
        pass

    skip_external, skip_reason = _should_skip_external_converter()
    script_path = _find_codesys_export_converter_script()
    launcher_cmd = _find_converter_launcher_cmd()

    if skip_external:
        msg = u"Info: external XML converter skipped — " + skip_reason
        safe_print(msg)
        _converter_diag_log(log_folder, msg)
        if script_path is not None:
            bat = _write_manual_converter_launcher(
                convert_folder, script_path, log_file_path=converter_output_log
            )
            hint = u"Run manually outside XS Studio: " + bat
            safe_print(hint)
            _converter_diag_log(log_folder, hint)
        return

    if script_path is None and launcher_cmd is None:
        msg = u"Info: codesys-export-converter not connected; skipping extra XML processing"
        safe_print(msg)
        _converter_diag_log(log_folder, msg)
        _converter_diag_log(log_folder, u"repo roots: " + u", ".join(_codescribe_repo_roots()))
        return

    _converter_diag_log(log_folder, u"export folder: " + convert_folder)
    _converter_diag_log(log_folder, u"converter output log: " + converter_output_log)
    if log_folder != convert_folder:
        _converter_diag_log(log_folder, u"requested path: " + xml_root_folder)
    if not os.path.isdir(convert_folder):
        msg = u"ERROR: converter input folder missing: " + convert_folder
        safe_print(u"Warning: " + msg)
        _converter_diag_log(log_folder, msg)
        return
    if script_path is not None:
        _converter_diag_log(log_folder, u"converter script: " + script_path)
    if launcher_cmd is not None:
        _converter_diag_log(log_folder, u"launcher cmd: " + launcher_cmd)

    input_path_file = None
    log_path_sidecar = None
    converter_extra = _converter_extra_args()
    if converter_extra:
        _converter_diag_log(
            log_folder,
            u"converter args: " + u" ".join(converter_extra),
        )
    try:
        try:
            input_path_file = _write_converter_input_path_file(convert_folder)
            _converter_diag_log(
                log_folder, u"converter input path: " + convert_folder
            )
        except (OSError, IOError) as e:
            err = unicode(e)
            safe_print(u"Warning: could not create converter input path file: " + err)
            _converter_diag_log(log_folder, u"ERROR: " + err)
            return
        _converter_diag_log(log_folder, u"input path file: " + ensure_unicode_path(input_path_file))

        if converter_output_log and not _is_ascii_path(converter_output_log):
            try:
                log_path_sidecar = _write_converter_sidecar_path(converter_output_log)
            except (OSError, IOError) as e:
                err = unicode(e)
                safe_print(u"Warning: could not create converter log path sidecar: " + err)
                _converter_diag_log(log_folder, u"ERROR: log sidecar: " + err)

        for cmd, launch_mode in _converter_command_candidates(
            script_path,
            input_path_file,
            launcher_cmd,
            converter_extra,
            log_file_path=converter_output_log if not log_path_sidecar else None,
            log_path_sidecar=log_path_sidecar,
        ):
            try:
                cmd_line = u" ".join([unicode(c) for c in cmd])
                safe_print(u"Running extra XML converter: " + cmd_line)
                _converter_diag_log(log_folder, u"RUN: " + cmd_line)
                if launch_mode == "cmd":
                    rc = _run_external_command(cmd, via_cmd=True)
                else:
                    rc = _run_external_command(cmd, use_shell=False)
                    if rc != 0:
                        _converter_diag_log(log_folder, u"retry via shell")
                        rc = _run_external_command(cmd, use_shell=True)
                _converter_diag_log(log_folder, u"exit code: " + unicode(rc))
                if rc != 0:
                    safe_print(u"Warning: converter returned non-zero code: " + unicode(rc))
                    continue
                ok, detail = _verify_converter_output(
                    convert_folder, log_root_folder=log_folder
                )
                _converter_diag_log(log_folder, detail)
                if ok:
                    safe_print(u"Extra XML conversion done (" + detail + u")")
                    _converter_diag_log(log_folder, u"OK")
                    return
                safe_print(u"Warning: converter reported success but " + detail)
                _converter_diag_log(log_folder, u"VERIFY FAILED: " + detail)
            except Exception as e:
                try:
                    err = unicode(e)
                except Exception:
                    err = u"unknown error"
                safe_print(u"Warning: failed to run converter: " + err)
                _converter_diag_log(log_folder, u"ERROR: " + err)
    finally:
        for sidecar in (input_path_file, log_path_sidecar):
            if not sidecar:
                continue
            try:
                os.remove(sidecar)
            except Exception:
                pass

    safe_print(
        u"Warning: could not run codesys-export-converter. "
        u"See .codescribe-converter.log in the export folder."
    )
    _converter_diag_log(log_folder, u"FAILED: all launch attempts exhausted")
