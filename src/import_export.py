# -*- coding: utf-8 -*-
# REMEMBER: this is python 2.7
import gc
import os
import re
import shutil
import tempfile
import time

from graphical_export import write_rendered_text
from object_type import ObjectType, get_object_type
from util import *

IMPLEMENTATION_DELIMITER_SPLIT = u"// --- BEGIN IMPLEMENTATION ---"
IMPLEMENTATION_DELIMITER_INSERT = u"\n" + IMPLEMENTATION_DELIMITER_SPLIT + u"\n\n"

# Fallback when the codescribe delimiter is absent (e.g. converter .st without marker).
_END_VAR_RE = re.compile(ur"\bEND_VAR\b", re.IGNORECASE)
_POU_HEADER_RE = re.compile(
    ur"(?im)^\s*(?:PROGRAM|FUNCTION_BLOCK|FUNCTION|METHOD)\b[^\n]*"
)


def _consume_trailing_newline(text, pos):
    """Advance past one LF or CRLF at pos (if present)."""
    if pos < len(text) and text[pos] == u"\r":
        pos += 1
    if pos < len(text) and text[pos] == u"\n":
        pos += 1
    return pos


def _split_st_declaration_implementation(content):
    """
    Split combined ST into declaration vs implementation.

    1. codescribe marker ``// --- BEGIN IMPLEMENTATION ---`` (maxsplit=1)
    2. else after the last ``END_VAR``
    3. else after the PROGRAM|FUNCTION_BLOCK|FUNCTION|METHOD header line
    4. else whole file is declaration (empty implementation)
    """
    # maxsplit=1: delimiter may appear in source comments; missing delimiter
    # yields a single part (Python 2: "need more than 1 value to unpack").
    parts = content.split(IMPLEMENTATION_DELIMITER_SPLIT, 1)
    if len(parts) == 2:
        return parts[0], parts[1]

    last = None
    for m in _END_VAR_RE.finditer(content):
        last = m
    if last is not None:
        split_at = _consume_trailing_newline(content, last.end())
        return content[:split_at], content[split_at:]

    header = _POU_HEADER_RE.search(content)
    if header is not None:
        split_at = _consume_trailing_newline(content, header.end())
        return content[:split_at], content[split_at:]

    return content, u""


def write_st(obj, f):
    f.write(obj.textual_declaration.text)
    f.write(IMPLEMENTATION_DELIMITER_INSERT)
    f.write(obj.textual_implementation.text)


def write_st_decl_only(obj, f):
    f.write(obj.textual_declaration.text)


def import_st(f, obj):
    f.seek(0)
    content = f.read()  # уже unicode, если файл открыт с encoding='utf-8'
    declaration, implementation = _split_st_declaration_implementation(content)
    obj.textual_declaration.replace(declaration.strip() + u"\n")
    obj.textual_implementation.replace(implementation.strip() + u"\n")


def import_st_decl_only(f, obj):
    f.seek(0)
    content = f.read()
    obj.textual_declaration.replace(content.strip() + u"\n")


_TIMESTAMP_LINE_RE = re.compile(
    ur'^(?P<prefix>.+<Single Name="(?:Timestamp)" Type="long">).+(?P<suffix></Single>)$',
    re.MULTILINE,
)

# Do not load/unfold WORD→Bit0..Bit15 device XML in the 32-bit host.
# Pl210_01 Modbus ARRAY[0..406] + CreateBitChannels → ~87 MB native export.
_XML_FULL_READ_MAX_BYTES = 8 * 1024 * 1024
_XML_BIT_HEAVY_MIN_SCAN_BYTES = 256 * 1024
_XML_BIT_HEAVY_SCAN_BYTES = 1024 * 1024
_XML_BIT_HEAVY_BIT0_MIN = 128
_XML_BIT_HEAVY_ARRAY_MIN = 100
_XML_CREATE_BIT_TRUE = u'Name="CreateBitChannels" Type="bool">True</'
_XML_ARRAY_WORD_RE = re.compile(
    ur"ARRAY\[0\.\.(\d+)\] OF (?:WORD|DWORD|BYTE)", re.IGNORECASE
)
_PARENT_GUID_LINE_RE = re.compile(
    ur'^(?P<pre>.*<Single Name="ParentGuid" Type="System\.Guid">)'
    ur'[^<]*(?P<suf></Single>.*)$',
    re.IGNORECASE,
)
_PARENT_SV_GUID_LINE_RE = re.compile(
    ur'^(?P<pre>.*<Single Name="ParentSVNodeGuid" Type="System\.Guid">)'
    ur'[^<]*(?P<suf></Single>.*)$',
    re.IGNORECASE,
)
_HOST_GUID_LINE_RE = re.compile(
    ur'^(?P<pre>.*<Single Name="HostObjectGuid" Type="System\.Guid">)'
    ur'[^<]*(?P<suf></Single>.*)$',
    re.IGNORECASE,
)

# path -> (mtime, size, value) caches for repeated peeks during one import/export.
_XML_BIT_HEAVY_CACHE = {}
_EXPORT_ROOT_META_CACHE = {}


def _file_identity(path_bytes):
    try:
        st = os.stat(path_bytes)
        return (st.st_mtime, st.st_size)
    except (OSError, IOError):
        return None


def clear_xml_peek_caches():
    """Drop path peeks (call at start/end of import or export runs)."""
    _XML_BIT_HEAVY_CACHE.clear()
    _EXPORT_ROOT_META_CACHE.clear()


def xml_bit_heavy_reason(path_bytes):
    """Return a short reason if native XML must not be fully loaded, else None."""
    path_bytes = ensure_unicode_path(path_bytes)
    ident = _file_identity(path_bytes)
    if ident is not None:
        cached = _XML_BIT_HEAVY_CACHE.get(path_bytes)
        if cached is not None and cached[0] == ident[0] and cached[1] == ident[1]:
            return cached[2]
    try:
        size = os.path.getsize(path_bytes)
    except OSError:
        return None
    reason = None
    if size > _XML_FULL_READ_MAX_BYTES:
        reason = unicode(size) + u" bytes"
    elif size >= _XML_BIT_HEAVY_MIN_SCAN_BYTES:
        bit0 = 0
        create_bit_true = False
        max_array_hi = -1
        scanned = 0
        overlap = u""
        try:
            with open_utf8(path_bytes, "r") as f:
                while scanned < _XML_BIT_HEAVY_SCAN_BYTES:
                    chunk = f.read(65536)
                    if not chunk:
                        break
                    scanned += len(chunk)
                    data = overlap + chunk
                    overlap = data[-80:]
                    bit0 += data.count(u">Bit0</")
                    if (not create_bit_true) and (_XML_CREATE_BIT_TRUE in data):
                        create_bit_true = True
                    for m in _XML_ARRAY_WORD_RE.finditer(data):
                        hi = int(m.group(1))
                        if hi > max_array_hi:
                            max_array_hi = hi
                    if bit0 >= _XML_BIT_HEAVY_BIT0_MIN:
                        reason = unicode(bit0) + u" Bit0 channels"
                        break
                    if create_bit_true and max_array_hi >= _XML_BIT_HEAVY_ARRAY_MIN:
                        reason = (
                            u"CreateBitChannels ARRAY[0.."
                            + unicode(max_array_hi)
                            + u"]"
                        )
                        break
        except (IOError, OSError, UnicodeError):
            reason = None
    if ident is not None:
        _XML_BIT_HEAVY_CACHE[path_bytes] = (ident[0], ident[1], reason)
    return reason


def xml_is_bit_heavy(path_bytes):
    return xml_bit_heavy_reason(path_bytes) is not None


def skip_bit_heavy_native_import(path_bytes, live_name=None):
    """
    True when an existing live device must be kept (do not remove + reimport).

    Large / bit-expanded XML is still imported when ``live_name`` is None
    (stub create for slave folders), but without Python full-text unfold.
    """
    reason = xml_bit_heavy_reason(path_bytes)
    if reason is None:
        return False
    if not live_name:
        return False
    base = os.path.basename(ensure_unicode_path(path_bytes))
    safe_print(
        u"  Keep live device "
        + live_name
        + u" — skip bit-heavy import "
        + base
        + u" ("
        + reason
        + u")"
    )
    return True


def _timestamps_need_normalize(path_bytes, size):
    """True if any Timestamp value is not already 0 (stop at first hit)."""
    with open_utf8(path_bytes, "r") as src:
        if size > 512 * 1024:
            for line in src:
                m = _TIMESTAMP_LINE_RE.match(line.rstrip(u"\r\n"))
                if not m:
                    continue
                inner = line[m.end("prefix") : m.start("suffix")]
                if inner.strip() != u"0":
                    return True
            return False
        text = src.read()
        for m in _TIMESTAMP_LINE_RE.finditer(text):
            inner = text[m.end("prefix") : m.start("suffix")]
            if inner.strip() != u"0":
                return True
        return False


def _normalize_export_timestamps_once(path_bytes):
    try:
        size = os.path.getsize(path_bytes)
    except OSError:
        return

    # Very large native exports: skip post-processing to limit peak memory in CodeSYS.
    if size > _XML_FULL_READ_MAX_BYTES:
        return

    # Skip rewrite+rename when export already has Timestamp=0 (e.g. restored prior XML).
    if not _timestamps_need_normalize(path_bytes, size):
        return

    tmp_path = path_bytes + u".codescribe_ts_tmp"
    with open_utf8(path_bytes, "r") as src:
        with open_utf8(tmp_path, "w") as dst:
            if size > 512 * 1024:
                for line in src:
                    m = _TIMESTAMP_LINE_RE.match(line.rstrip(u"\r\n"))
                    if m:
                        dst.write(m.group("prefix") + u"0" + m.group("suffix") + u"\n")
                    else:
                        dst.write(line)
            else:
                lines = src.read()
                dst.write(
                    _TIMESTAMP_LINE_RE.sub(
                        lambda m: m.group("prefix") + u"0" + m.group("suffix"),
                        lines,
                    )
                )
    os.remove(path_bytes)
    os.rename(tmp_path, path_bytes)


def _normalize_export_timestamps(path_bytes, retries=8, delay_sec=0.15):
    path_bytes = ensure_unicode_path(path_bytes)
    last_err = None
    for attempt in range(retries):
        try:
            _normalize_export_timestamps_once(path_bytes)
            return
        except (IOError, OSError) as e:
            last_err = e
            if attempt + 1 < retries:
                time.sleep(delay_sec)
                gc.collect()
    safe_print(
        u"Warning: could not normalize timestamps for "
        + path_bytes
        + u": "
        + unicode(last_err)
    )


def _native_export_size(path_bytes):
    try:
        return os.path.getsize(path_bytes)
    except (IOError, OSError):
        return -1


def _snapshot_previous_native_export(path_bytes):
    """
    Find a non-hollow previous native XML to restore if export_native returns a stub.

    Returns (restore_path, is_temp). Staging writes have no prior file at path —
    fall back to the live export folder (suffix stripped).
    """
    path_bytes = ensure_unicode_path(path_bytes)
    live = live_export_path_from_staging(path_bytes)
    sources = []
    if os.path.isfile(path_bytes):
        sources.append(path_bytes)
    if live != path_bytes and os.path.isfile(live):
        sources.append(live)
    for src in sources:
        if _native_export_size(src) <= EMPTY_NATIVE_EXPORT_MAX_BYTES:
            continue
        if src == path_bytes:
            fd, tmp = tempfile.mkstemp(prefix=u"codescribe_native_", suffix=u".xml")
            os.close(fd)
            tmp = ensure_unicode_path(tmp)
            shutil.copy2(src, tmp)
            return tmp, True
        return src, False
    return None, False


def _restore_if_hollow_native_export(path_bytes, restore_from):
    """Replace empty EntryList stub with the previous full native export."""
    if not restore_from:
        return False
    path_bytes = ensure_unicode_path(path_bytes)
    new_size = _native_export_size(path_bytes)
    if new_size < 0 or new_size > EMPTY_NATIVE_EXPORT_MAX_BYTES:
        return False
    prev_size = _native_export_size(restore_from)
    if prev_size <= EMPTY_NATIVE_EXPORT_MAX_BYTES:
        return False
    try:
        shutil.copy2(restore_from, path_bytes)
    except (IOError, OSError):
        return False
    safe_print(
        u"  Kept previous native export for "
        + os.path.basename(path_bytes)
        + u" (new export was empty stub "
        + unicode(new_size)
        + u" bytes, previous had "
        + unicode(prev_size)
        + u")"
    )
    return True


def write_native(obj, path, recursive=False):
    # path может быть байтовой строкой или unicode; для export_native нужно передать str в Python 2.7?
    # obj.export_native ожидает, вероятно, байтовую строку. Преобразуем в bytes.
    path_bytes = ensure_unicode_path(path)
    restore_from, restore_is_temp = _snapshot_previous_native_export(path_bytes)
    last_err = None
    try:
        for attempt in range(8):
            try:
                if os.path.exists(path_bytes):
                    try:
                        os.remove(path_bytes)
                    except (IOError, OSError):
                        pass
                obj.export_native(path_bytes, recursive=recursive)
                break
            except (IOError, OSError) as e:
                last_err = e
                if attempt + 1 < 8:
                    # File still locked by export_native / host — wait and free .NET refs.
                    time.sleep(0.15)
                    gc.collect()
                else:
                    raise
        # No sleep/gc on the success path: per-file pause made large exports slow and
        # was not required on XS Studio (checked on Miratorg). Retry above is enough.
        _normalize_export_timestamps(path_bytes)
        _restore_if_hollow_native_export(path_bytes, restore_from)
    finally:
        if restore_is_temp and restore_from:
            try:
                if os.path.isfile(restore_from):
                    os.remove(restore_from)
            except (IOError, OSError):
                pass


_VARIABLE_MAP_RE = re.compile(
    ur'<Single Name="Variable" Type="string">([^<]*)</Single>',
    re.IGNORECASE,
)
_DEFAULT_VAR_RE = re.compile(
    ur'<Single Name="Default" Type="string">((?:i_|o_)[^<]+)</Single>'
)


def count_io_variable_mappings(xml_text):
    if not xml_text:
        return 0
    n = 0
    for m in _VARIABLE_MAP_RE.finditer(xml_text):
        if m.group(1).strip():
            n += 1
    return n


def _nearest_default_io_var(text, pos, lookback=2500):
    start = max(0, pos - lookback)
    chunk = text[start:pos]
    matches = list(_DEFAULT_VAR_RE.finditer(chunk))
    if not matches:
        return None
    return matches[-1].group(1).strip()


def _mapping_list2_block(indent, var):
    return (
        indent
        + u'<List2 Name="Mappings">\n'
        + indent
        + u'  <Single Type="{47edf8ea-3f84-452c-b998-e18f878578d3}" Method="IArchivable">\n'
        + indent
        + u'    <Single Name="Variable" Type="string">'
        + var
        + u"</Single>\n"
        + indent
        + u'    <Single Name="Id" Type="long">-1</Single>\n'
        + indent
        + u'    <Single Name="CreateVariable" Type="bool">True</Single>\n'
        + indent
        + u'    <Single Name="DefaultVariable" Type="string"></Single>\n'
        + indent
        + u'    <Single Name="IoChannelFBInstance" Type="string"></Single>\n'
        + indent
        + u"  </Single>\n"
        + indent
        + u"</List2>"
    )


# Word/dword IoMapping sites with i_/o_* vars are aggregate/errcode copies — not real I/O.
# Stay inside one IoMapping: ActualAddr %[IQ][WD] is a sibling of List2. Do not use
# DOTALL .*? — on XF-E16Y ErrCode %IW/%ID sit *before* bits and would eat %QX0.0.
_FILLED_WORD_DWORD_MAP_RE = re.compile(
    ur'(<Single Name="ActualAddr" Type="string">%[IQ][WD]\d+</Single>\s*'
    ur'<Single Name="AutomaticAddress"[^>]*>[^<]*</Single>\s*'
    ur'<Single Name="IecAddress"[^>]*>[^<]*</Single>\s*'
    ur'<Single Name="Mappings"[^>]*>\s*)'
    ur'<List2 Name="Mappings">\s*'
    ur'<Single Type="\{47edf8ea-3f84-452c-b998-e18f878578d3\}" Method="IArchivable">\s*'
    ur'<Single Name="Variable" Type="string">(?:i_|o_)[^<]+</Single>[\s\S]*?'
    ur'</List2>',
    re.IGNORECASE,
)


def strip_unnecessary_word_dword_mappings(xml_text):
    """Clear i_/o_* Variable rows on %IW/%ID/%QW/%QD IoMapping sites."""
    if not xml_text:
        return xml_text, 0

    def _repl(m):
        return m.group(1) + u'<List2 Name="Mappings" />'

    new_text, n = _FILLED_WORD_DWORD_MAP_RE.subn(_repl, xml_text)
    return new_text, n


_EMPTY_BIT_MAP_RE = re.compile(
    ur'(<Single Name="ActualAddr" Type="string">%[IQ]X\d+\.\d+</Single>\s*'
    ur'<Single Name="AutomaticAddress"[^>]*>[^<]*</Single>\s*'
    ur'<Single Name="IecAddress"[^>]*>[^<]*</Single>\s*'
    ur'<Single Name="Mappings"[^>]*>)(\s*)'
    ur'<List2 Name="Mappings"\s*/>',
    re.IGNORECASE,
)


def fill_empty_bit_io_mappings(xml_text):
    """Restore empty %[IQ]X List2 from nearest VisibleName Default (i_*/o_*)."""
    if not xml_text:
        return xml_text, 0

    filled = [0]

    def _repl(m):
        var = _nearest_default_io_var(xml_text, m.start())
        if not var:
            return m.group(0)
        ws = m.group(2)
        indent = ws.rsplit(u"\n", 1)[-1] if u"\n" in ws else ws
        filled[0] += 1
        return m.group(1) + u"\n" + _mapping_list2_block(indent, var)

    new_text = _EMPTY_BIT_MAP_RE.sub(_repl, xml_text)
    return new_text, filled[0]


def prepare_device_io_mapping_xml(xml_text):
    """Strip word/dword copies; refill empty bit %[IQ]X maps from VisibleName."""
    text, stripped = strip_unnecessary_word_dword_mappings(xml_text)
    text, filled = fill_empty_bit_io_mappings(text)
    return text, stripped, filled


def write_native_preserving_io_maps(obj, path, recursive=False):
    """export_native; keep previous bit maps only when new export strips them."""
    path_bytes = ensure_unicode_path(path)
    previous = u""
    # Staging writes land on a fresh path — still reuse live export for I/O maps.
    previous_candidates = [path_bytes]
    live_path = live_export_path_from_staging(path_bytes)
    if live_path != path_bytes:
        previous_candidates.append(live_path)
    for prev_path in previous_candidates:
        if not os.path.isfile(prev_path):
            continue
        prev_reason = xml_bit_heavy_reason(prev_path)
        if prev_reason:
            safe_print(
                u"  Skip unfolding bit-heavy I/O XML: "
                + os.path.basename(prev_path)
                + u" ("
                + prev_reason
                + u")"
            )
            previous = u""
            break
        try:
            with open_utf8(prev_path, "r") as f:
                previous = f.read()
            break
        except (IOError, OSError):
            previous = u""
    write_native(obj, path_bytes, recursive=recursive)
    new_reason = xml_bit_heavy_reason(path_bytes)
    if new_reason:
        safe_print(
            u"  Skip I/O mapping post-process for bit-heavy export: "
            + os.path.basename(path_bytes)
            + u" ("
            + new_reason
            + u")"
        )
        return False
    try:
        with open_utf8(path_bytes, "r") as f:
            new_text = f.read()
    except (IOError, OSError):
        return False
    new_count = count_io_variable_mappings(new_text)
    prev_count = count_io_variable_mappings(previous)
    text = new_text
    if new_count == 0 and prev_count > 0:
        text = previous
        safe_print(
            u"  Kept previous I/O Variable mappings in "
            + os.path.basename(path_bytes)
            + u" (new export had 0, previous had "
            + unicode(prev_count)
            + u")"
        )
    text, stripped, filled = prepare_device_io_mapping_xml(text)
    if stripped:
        safe_print(
            u"  Cleared "
            + unicode(stripped)
            + u" word/dword IoMapping copies in "
            + os.path.basename(path_bytes)
        )
    if filled:
        safe_print(
            u"  Filled "
            + unicode(filled)
            + u" empty bit IoMappings in "
            + os.path.basename(path_bytes)
        )
    if text != new_text:
        with open_utf8(path_bytes, "w") as f:
            f.write(text)
    return count_io_variable_mappings(text) > 0


def read_native(f, obj):
    # f - это путь (строка) или файловый объект? По контексту - путь.
    # В вызовах read_native(os.path.join(...), dir_parent_obj) - передаётся путь.
    # Преобразуем в байтовую строку для import_native.
    path_bytes = ensure_unicode_path(f)
    obj.import_native(path_bytes)


def read_native_many(paths, parent_obj):
    """
    Batch import_native under parent_obj (one ScriptEngine round-trip).

    ``paths`` must already be prepared (Guid rewrite / I/O fill temps).
    Falls back to sequential import_native on failure.
    """
    prepared = [ensure_unicode_path(p) for p in paths]
    if not prepared:
        return
    if len(prepared) == 1:
        parent_obj.import_native(prepared[0])
        return
    try:
        parent_obj.import_native(prepared)
    except Exception as e:
        safe_print(
            u"Warning: batch import_native failed ("
            + unicode(e)
            + u"); falling back to per-file"
        )
        for p in prepared:
            parent_obj.import_native(p)


def prepare_native_under_parent(path, parent_obj, host_obj=None):
    """
    Prepare device/communication XML for import_native (I/O maps + Guid rewrite).

    Returns ``(import_path, temp_paths)``. Caller must delete ``temp_paths``.
    """
    original_path = ensure_unicode_path(path)
    live_parent = _object_guid(parent_obj)
    live_host = _object_guid(host_obj) if host_obj is not None else None
    if host_obj is not None and not live_host:
        safe_print(
            u"Warning: cannot read HostObjectGuid for "
            + os.path.basename(original_path)
            + u" — I/O Variable mappings may be dropped"
        )
    if parent_obj is not None and not live_parent:
        safe_print(
            u"Warning: cannot read ParentGuid for "
            + os.path.basename(original_path)
            + u" — device import may fail or lose mappings"
        )

    temps = []
    work_path = original_path
    heavy = xml_bit_heavy_reason(original_path)
    if heavy:
        safe_print(
            u"  Import without unfold (bit-heavy): "
            + os.path.basename(original_path)
            + u" ("
            + heavy
            + u")"
        )
        import_path = original_path
        if live_parent or live_host:
            guid_tmp = original_path + u".codescribe_device_guid.tmp"
            if _rewrite_native_device_import_guids(
                original_path,
                live_parent,
                guid_tmp,
                live_host_guid=live_host,
                stream=True,
            ):
                temps.append(guid_tmp)
                import_path = guid_tmp
        return import_path, temps

    try:
        with open_utf8(original_path, "r") as f:
            src_text = f.read()
        prepared, n_stripped, n_filled = prepare_device_io_mapping_xml(src_text)
        if n_stripped or n_filled:
            fill_tmp = original_path + u".codescribe_iomap_fill.tmp"
            with open_utf8(fill_tmp, "w") as f:
                f.write(prepared)
            temps.append(fill_tmp)
            work_path = fill_tmp
            if n_stripped:
                safe_print(
                    u"Cleared "
                    + unicode(n_stripped)
                    + u" word/dword IoMapping copies before import: "
                    + os.path.basename(original_path)
                )
            if n_filled:
                safe_print(
                    u"Filled "
                    + unicode(n_filled)
                    + u" empty bit IoMappings before import: "
                    + os.path.basename(original_path)
                )
    except (IOError, OSError):
        pass

    import_path = work_path
    if live_parent or live_host:
        guid_tmp = original_path + u".codescribe_device_guid.tmp"
        if _rewrite_native_device_import_guids(
            work_path, live_parent, guid_tmp, live_host_guid=live_host
        ):
            temps.append(guid_tmp)
            import_path = guid_tmp
            safe_print(
                u"Rewrote device import Guids for "
                + os.path.basename(original_path)
                + (u" (host=" + live_host + u")" if live_host else u"")
            )
        elif live_host:
            safe_print(
                u"Guid rewrite skipped (already matched) for "
                + os.path.basename(original_path)
            )
    return import_path, temps


def read_native_under_parent(path, parent_obj, host_obj=None):
    """
    import_native under parent_obj, rewriting stale Guids from another session.

    Strips word/dword IoMapping copies before import.
    Always inserts a new child — never an in-place update.
    """
    original_path = ensure_unicode_path(path)
    temps = []
    try:
        import_path, temps = prepare_native_under_parent(
            original_path, parent_obj, host_obj
        )
        try:
            read_native(import_path, parent_obj)
        except Exception as e:
            if import_path == original_path:
                raise
            safe_print(
                u"Warning: prepared import failed for "
                + os.path.basename(original_path)
                + u" ("
                + unicode(e)
                + u"); retrying original XML"
            )
            read_native(original_path, parent_obj)
        return True
    finally:
        for tmp in temps:
            try:
                os.remove(ensure_unicode_path(tmp))
            except (OSError, IOError):
                pass


def export_folder(child_obj, parent_obj, parent_folder_path, export_child_fn):
    child_obj_folder = os.path.join(parent_folder_path, child_obj.get_name())
    child_obj_folder_bytes = ensure_unicode_path(child_obj_folder)
    os.mkdir(child_obj_folder_bytes)
    for c in child_obj.get_children():
        export_child_fn(c, child_obj, child_obj_folder)


def import_folder(child, dir_path, dir_parent_obj, import_dir_fn, application_obj=None):
    dir_parent_obj.create_folder(child)
    folder_obj = first_of_type_or_error(
        dir_parent_obj.find(child),
        ObjectType.FOLDER,
        u"Folder of name " + child + u" should have been created, but cannot be found",
    )
    if application_obj is None:
        application_obj = dir_parent_obj
    import_dir_fn(os.path.join(dir_path, child), folder_obj, application_obj)


def ensure_folder(dir_parent_obj, folder_name):
    folder_obj = first_of_type_or_none(dir_parent_obj.find(folder_name), ObjectType.FOLDER)
    if folder_obj is not None:
        return folder_obj
    dir_parent_obj.create_folder(folder_name)
    return first_of_type_or_error(
        dir_parent_obj.find(folder_name),
        ObjectType.FOLDER,
        u"Folder of name " + folder_name + u" should have been created, but cannot be found",
    )


def export_pou(child_obj, parent_obj, parent_folder_path, export_child_fn):
    if child_obj.has_textual_implementation:
        file_path = os.path.join(parent_folder_path, child_obj.get_name() + u".st")
        file_path_bytes = ensure_unicode_path(file_path)
        with open_utf8(file_path_bytes, "w") as f:
            write_st(child_obj, f)
    else:
        export_native(child_obj, parent_obj, parent_folder_path, export_child_fn)
        # Derived, review-only. The native xml above stays the import source.
        write_rendered_text(child_obj, os.path.join(parent_folder_path, child_obj.get_name()))

    for c in child_obj.get_children():
        export_child_fn(c, child_obj, parent_folder_path)


def import_pou_st(child, dir_path, dir_parent_obj, import_dir_fn):
    filename, _ = os.path.splitext(child)
    pou_obj = first_of_type_or_none(dir_parent_obj.find(filename), ObjectType.POU)
    if pou_obj is None:
        pou_obj = dir_parent_obj.create_pou(filename)
    full_path = os.path.join(dir_path, child)
    full_path_bytes = ensure_unicode_path(full_path)
    with open_utf8(full_path_bytes, "r") as f:
        import_st(f, pou_obj)


def find_gvl_or_error(parent_obj, name, err):
    for gvl_type in (ObjectType.GVL, ObjectType.GVL_PERSISTENT):
        found = first_of_type_or_none(parent_obj.find(name), gvl_type)
        if found is not None:
            return found
    raise ValueError(err)


def export_gvl(child_obj, parent_obj, parent_folder_path, export_child_fn):
    """
    Exports native xml and structured text representation.
    This is because we need to support EVL, NVL and persistent GVL as well, using this function.
    """
    write_native(child_obj, os.path.join(parent_folder_path, child_obj.get_name() + u".gvl.xml"), recursive=False)
    file_path = os.path.join(parent_folder_path, child_obj.get_name() + u".gvl.st")
    file_path_bytes = ensure_unicode_path(file_path)
    with open_utf8(file_path_bytes, "w") as f:
        write_st_decl_only(child_obj, f)


def import_gvl(child, dir_path, dir_parent_obj, import_dir_fn):
    """
    Import GVL from structured text; optional native .gvl.xml sidecar for non-persistent GVL.

    GVL_PERSISTENT (RETAIN): only .gvl.st is applied; .gvl.xml is kept for export/diff only.
    """
    name, ext = os.path.splitext(child)

    if u".gvl" not in name:
        raise ValueError(u".gvl not in file name!")

    name = name.replace(u".gvl", u"")

    if ext != u".st":
        raise ValueError(u"Expected GVL st file!")

    gvl_xml_path = os.path.join(dir_path, name + u".gvl.xml")
    gvl_xml_path_bytes = ensure_unicode_path(gvl_xml_path)
    persistent_st_only = (
        os.path.exists(gvl_xml_path_bytes)
        and _gvl_sidecar_is_persistent(gvl_xml_path_bytes)
    )
    if persistent_st_only:
        imported_obj = first_of_type_or_none(
            dir_parent_obj.find(name), ObjectType.GVL_PERSISTENT
        )
        if imported_obj is None:
            imported_obj = find_gvl_or_error(
                dir_parent_obj,
                name,
                name
                + u" persistent GVL must exist in project (ST-only import, .gvl.xml skipped)",
            )
        safe_print(u"Persistent GVL ST-only import (skip .gvl.xml): " + name)
    elif os.path.exists(gvl_xml_path_bytes):
        import_native(gvl_xml_path, dir_path, dir_parent_obj, import_dir_fn)  # import_native ожидает путь
        imported_obj = find_gvl_or_error(
            dir_parent_obj,
            name,
            name + u" GVL should have been created, but cannot be found",
        )
    else:
        imported_obj = dir_parent_obj.create_gvl(name)

    full_path = os.path.join(dir_path, child)
    full_path_bytes = ensure_unicode_path(full_path)
    with open_utf8(full_path_bytes, "r") as f:
        import_st_decl_only(f, imported_obj)


def export_native(child_obj, parent_obj, parent_folder_path, export_child_fn):
    write_native(child_obj, os.path.join(parent_folder_path, child_obj.get_name() + u".xml"), recursive=False)


def export_visualisation(child_obj, parent_obj, parent_folder_path, export_child_fn):
    """
    Visualisations often share names with POUs (e.g. Main program + Main visualisation).
    Use a dedicated suffix to avoid overwriting `Name.xml` from other object types.
    """
    write_native(child_obj, os.path.join(parent_folder_path, child_obj.get_name() + u".vis.xml"), recursive=False)


def export_native_recursive(child_obj, parent_obj, parent_folder_path, export_child_fn):
    write_native(child_obj, os.path.join(parent_folder_path, child_obj.get_name() + u".xml"), recursive=True)


def import_native(child, dir_path, dir_parent_obj, import_dir_fn, application_obj=None):
    full_path = os.path.join(dir_path, child)
    if application_obj is None:
        application_obj = dir_parent_obj
    parent_obj = resolve_native_import_parent(application_obj, dir_parent_obj, full_path)
    if parent_obj is not dir_parent_obj:
        try:
            safe_print(
                u"Importing " + child + u" under " + parent_obj.get_name()
            )
        except Exception:
            pass

    import_path = full_path
    tmp_path = None
    live_parent_guid = _object_guid(parent_obj)
    meta = _peek_export_root_meta(full_path)
    if (
        live_parent_guid
        and meta
        and meta.get(u"parent_guid")
        and meta[u"parent_guid"] != live_parent_guid
    ):
        tmp_path = full_path + u".codescribe_parent_guid.tmp"
        if _rewrite_native_parent_guids(full_path, live_parent_guid, tmp_path):
            safe_print(
                u"Rewrote ParentGuid in " + child + u" -> " + live_parent_guid
            )
            import_path = tmp_path
        else:
            tmp_path = None

    try:
        read_native(import_path, parent_obj)
    finally:
        if tmp_path is not None:
            try:
                os.remove(ensure_unicode_path(tmp_path))
            except (OSError, IOError):
                pass


def export_dut(child_obj, parent_obj, parent_folder_path, export_child_fn):
    file_path = os.path.join(parent_folder_path, child_obj.get_name() + u".st")
    file_path_bytes = ensure_unicode_path(file_path)
    with open_utf8(file_path_bytes, "w") as f:
        f.write(child_obj.textual_declaration.text)


def import_dut(child, dir_path, dir_parent_obj, import_dir_fn):
    filename, _ = os.path.splitext(child)
    dut_obj = first_of_type_or_none(dir_parent_obj.find(filename), ObjectType.DUT)
    if dut_obj is None:
        dut_obj = dir_parent_obj.create_dut(filename)
    full_path = os.path.join(dir_path, child)
    full_path_bytes = ensure_unicode_path(full_path)
    with open_utf8(full_path_bytes, "r") as f:
        content = f.read()
        dut_obj.textual_declaration.replace(content.strip() + u"\n")


def export_method(child_obj, parent_obj, parent_folder_path, export_child_fn):
    if child_obj.has_textual_implementation:
        file_path = os.path.join(parent_folder_path, parent_obj.get_name() + u"." + child_obj.get_name() + u".st")
        file_path_bytes = ensure_unicode_path(file_path)
        with open_utf8(file_path_bytes, "w") as f:
            write_st(child_obj, f)
    else:
        base = os.path.join(parent_folder_path, parent_obj.get_name() + u"." + child_obj.get_name())
        write_native(child_obj, base + u".xml", recursive=False)
        # member_name: PLCopen wraps a sub-POU in its parent; without the name
        # the rendering would draw the parent's networks under this file.
        write_rendered_text(child_obj, base, member_name=child_obj.get_name())


def import_method_st(child, dir_path, dir_parent_obj, import_dir_fn):
    full_path = os.path.join(dir_path, child)
    full_path_bytes = ensure_unicode_path(full_path)
    filename, _ = os.path.splitext(child)
    # maxsplit=1: method names may contain extra dots (same as remove_object path).
    parent_name, method_name = filename.split(u".", 1)
    parent_obj = first_of_type_or_error(
        dir_parent_obj.find(parent_name),
        ObjectType.POU,
        parent_name + u" should have been created, but cannot be found",
    )

    method_obj = None
    for sub in parent_obj.get_children():
        if sub.get_name() != method_name:
            continue
        if get_object_type(sub) in (ObjectType.METHOD, ObjectType.METHOD_NORET):
            method_obj = sub
            break
    if method_obj is None:
        method_obj = parent_obj.create_method(method_name)
    with open_utf8(full_path_bytes, "r") as f:
        import_st(f, method_obj)


def export_sub_pou(child_obj, parent_obj, parent_folder_path, export_child_fn):
    write_native(
        child_obj,
        os.path.join(parent_folder_path, parent_obj.get_name() + u"." + child_obj.get_name() + u".xml"),
        recursive=True,
    )


def export_action_or_transition(child_obj, parent_obj, parent_folder_path, export_child_fn):
    """Native xml (local recursive layout) plus optional LD/FBD .txt sidecar."""
    base = os.path.join(parent_folder_path, parent_obj.get_name() + u"." + child_obj.get_name())
    write_native(child_obj, base + u".xml", recursive=True)
    if not child_obj.has_textual_implementation:
        write_rendered_text(child_obj, base, member_name=child_obj.get_name())


def import_sub_pou(child, dir_path, dir_parent_obj, import_dir_fn):
    full_path = os.path.join(dir_path, child)
    full_path_bytes = ensure_unicode_path(full_path)
    filename, _ = os.path.splitext(child)
    parent_name = filename.split(u".")[0]
    parent_obj = first_of_type_or_error(
        dir_parent_obj.find(parent_name),
        ObjectType.POU,
        parent_name + u" should have been created, but cannot be found",
    )

    parent_obj.import_native(full_path_bytes)


OBJECT_TYPE_TO_EXPORT_FUNCTION = {
    ObjectType.FOLDER: export_folder,
    ObjectType.POU: export_pou,
    ObjectType.GVL: export_gvl,  # EVL, NVL are "special types" of GVL which show up with the same UUID
    ObjectType.GVL_PERSISTENT: export_gvl,  # e.g. PersistentVars (RETAIN)
    ObjectType.EVC: export_native,
    ObjectType.VISUALISATION: export_visualisation,
    ObjectType.TASK_CONFIGURATION: export_native_recursive,
    ObjectType.DUT: export_dut,
    ObjectType.METHOD: export_method,
    ObjectType.METHOD_NORET: export_method,
    ObjectType.PROPERTY: export_sub_pou,
    ObjectType.ACTION: export_action_or_transition,
    ObjectType.TRANSITION: export_action_or_transition,
}


def export_application_child(child_obj, parent_obj, parent_folder_path, rel_path=u""):
    """
    Export one Application-tree object, honouring ``.codescribeselect`` /
    ``.codescribeignore`` via ``codescribe_filter.get_active_filter()``.
    """
    from codescribe_filter import get_active_filter, join_rel_path

    name = child_obj.get_name()
    if isinstance(name, str) and not isinstance(name, unicode):
        name = fix_encoding(name)
    rel = join_rel_path(rel_path, name)
    filt = get_active_filter()
    child_obj_type = get_object_type(child_obj)

    def continue_child(c, p, folder):
        export_application_child(c, p, folder, rel)

    if child_obj_type == ObjectType.FOLDER:
        if not filt.should_visit_folder(name, rel):
            return
        child_folder = ensure_unicode_path(os.path.join(parent_folder_path, name))
        if not os.path.isdir(child_folder):
            os.mkdir(child_folder)
        for c in child_obj.get_children():
            export_application_child(c, child_obj, child_folder, rel)
        try:
            if not os.listdir(child_folder):
                os.rmdir(child_folder)
        except (OSError, IOError):
            pass
        return

    if not filt.allows(name, rel):
        return

    export_fn = OBJECT_TYPE_TO_EXPORT_FUNCTION.get(child_obj_type)
    if export_fn is not None:
        export_fn(child_obj, parent_obj, parent_folder_path, continue_child)
        return

    if child_obj_type == ObjectType.UNKNOWN:
        try:
            export_path = os.path.join(parent_folder_path, name + u".xml")
            write_native(child_obj, export_path, recursive=False)
        except Exception:
            pass

    for c in child_obj.get_children():
        export_application_child(c, child_obj, parent_folder_path, rel)


SUB_POU_MEMBER_TYPES = (
    ObjectType.METHOD,
    ObjectType.METHOD_NORET,
    ObjectType.PROPERTY,
    ObjectType.ACTION,
    ObjectType.TRANSITION,
)

RECIPE_MANAGER_TYPE_GUID = u"09ecc42e-586d-4a08-932f-5bdcac20bb55"
PERSISTENT_VARIABLES_TYPE_GUID = u"6b3dfb6a-1865-4356-a39b-1fe0ef89651c"
GVL_PERSISTENT_TYPE_GUID = u"261bd6e6-249c-4232-bb6f-84c2fbeef430"

# Native exports kept for reference / diff only — live in .project template, not round-trip import.
# RecipeManager: LMGuids are project-local. PersistentVariables: recipe default-value
# arrays vs VarName lists often desync after GVL edits; importing that XML causes
# "Index was outside the bounds of the array" on Online comparison / unpack context.
# RETAIN content is applied via PersistentVars.gvl.st only.
IMPORT_SKIP_NATIVE_TYPE_GUIDS = frozenset([
    u"ae1de277-a207-4a28-9efb-456c06bd52f3",  # Task configuration
    u"f18bec89-9fef-401d-9953-2f11739a6808",  # Visualisation
    u"4d3fdb8f-ab50-4c35-9d3a-d4bb9bb9a628",  # Visualization manager
    RECIPE_MANAGER_TYPE_GUID,  # LMGuids / bindings are project-local
    PERSISTENT_VARIABLES_TYPE_GUID,  # recipe defaults / VarName ids — sync in IDE only
])

_EXPORT_ROOT_TYPE_GUID_RE = re.compile(
    ur'<Single Name="TypeGuid" Type="System\.Guid">([^<]+)</Single>',
    re.IGNORECASE,
)
_EXPORT_ROOT_GUID_RE = re.compile(
    ur'<Single Name="Guid" Type="System\.Guid">([^<]+)</Single>',
    re.IGNORECASE,
)
_EXPORT_ROOT_PARENT_GUID_RE = re.compile(
    ur'<Single Name="ParentGuid" Type="System\.Guid">([^<]+)</Single>',
    re.IGNORECASE,
)
_EXPORT_ROOT_OBJECT_NAME_RE = re.compile(
    ur'<Single Name="MetaObject"[^>]*>.*?<Single Name="Name" Type="string">([^<]*)</Single>',
    re.IGNORECASE | re.DOTALL,
)


def _normalize_object_guid(guid):
    if guid is None:
        return None
    if isinstance(guid, unicode):
        g = guid
    else:
        g = unicode(guid)
    return g.strip().strip(u"{}").lower()


def _read_export_head(full_path, size=8192):
    path_bytes = ensure_unicode_path(full_path)
    try:
        with open_utf8(path_bytes, "r") as f:
            return f.read(size)
    except (IOError, OSError):
        return u""


def _peek_export_root_meta(full_path):
    path_bytes = ensure_unicode_path(full_path)
    ident = _file_identity(path_bytes)
    if ident is not None:
        cached = _EXPORT_ROOT_META_CACHE.get(path_bytes)
        if cached is not None and cached[0] == ident[0] and cached[1] == ident[1]:
            return cached[2]
    head = _read_export_head(path_bytes)
    meta = None
    if head:
        type_m = _EXPORT_ROOT_TYPE_GUID_RE.search(head)
        guid_m = _EXPORT_ROOT_GUID_RE.search(head)
        parent_m = _EXPORT_ROOT_PARENT_GUID_RE.search(head)
        name_m = _EXPORT_ROOT_OBJECT_NAME_RE.search(head)
        if type_m or guid_m or parent_m or name_m:
            meta = {}
            if type_m:
                meta[u"type_guid"] = _normalize_object_guid(type_m.group(1))
            if guid_m:
                meta[u"guid"] = _normalize_object_guid(guid_m.group(1))
            if parent_m:
                meta[u"parent_guid"] = _normalize_object_guid(parent_m.group(1))
            if name_m:
                meta[u"name"] = name_m.group(1)
    if ident is not None:
        _EXPORT_ROOT_META_CACHE[path_bytes] = (ident[0], ident[1], meta)
    return meta


def _peek_export_root_type_guid(full_path):
    meta = _peek_export_root_meta(full_path)
    if not meta:
        return None
    return meta.get(u"type_guid")


def _gvl_sidecar_is_persistent(gvl_xml_path):
    """True if a *.gvl.xml sidecar is a RETAIN / GVL_PERSISTENT export."""
    meta = _peek_export_root_meta(gvl_xml_path)
    return (
        meta is not None
        and meta.get(u"type_guid") == _normalize_object_guid(GVL_PERSISTENT_TYPE_GUID)
    )


def _object_guid(obj):
    """
    Best-effort object Guid for native XML rewrite.

    XS Studio / ScriptEngine may expose ``guid``, ``Guid``, or only stringify
    via ``unicode(obj.guid)`` / ``str``; missing Guid → HostObjectGuid not
    rewritten → I/O Variable mappings dropped on import.
    """
    if obj is None:
        return None
    candidates = []
    for attr in (u"guid", u"Guid", u"handle"):
        try:
            candidates.append(getattr(obj, attr))
        except Exception:
            pass
    try:
        get_guid = getattr(obj, u"get_guid", None)
        if get_guid is not None and hasattr(get_guid, u"__call__"):
            candidates.append(get_guid())
    except Exception:
        pass
    for raw in candidates:
        if raw is None:
            continue
        try:
            g = _normalize_object_guid(raw)
        except Exception:
            g = None
        if g and g != u"00000000-0000-0000-0000-000000000000":
            return g
    return None


def _find_object_by_guid_subtree(root_obj, guid):
    target = _normalize_object_guid(guid)
    if not target:
        return None
    queue = [root_obj]
    while queue:
        obj = queue.pop(0)
        if _object_guid(obj) == target:
            return obj
        try:
            queue.extend(obj.get_children())
        except Exception:
            pass
    return None


def _find_object_by_name_subtree(root_obj, name):
    queue = [root_obj]
    while queue:
        obj = queue.pop(0)
        if obj.get_name() == name:
            return obj
        try:
            queue.extend(obj.get_children())
        except Exception:
            pass
    return None


def _find_recipe_manager(application_obj):
    queue = list(application_obj.get_children())
    while queue:
        obj = queue.pop(0)
        if _normalize_object_guid(getattr(obj, "type", None)) == RECIPE_MANAGER_TYPE_GUID:
            return obj
        if obj.get_name() in (u"RecipeManager", u"Recipe Manager", u"Rezeptmanager"):
            return obj
        try:
            queue.extend(obj.get_children())
        except Exception:
            pass
    return None


def resolve_native_import_parent(application_obj, dir_parent_obj, full_path):
    """
    Native exports of RecipeManager children (e.g. PersistentVariables with recipe
    data) are written flat into application/ but must be imported under their
    real parent in the project tree.

    For application/Equipment/, Libs/, Cycle/, Route/, … the filesystem folder is
    the source of truth. CODESYS exports often set MetaObject ParentGuid to the
    Application Guid while ParentSVNodeGuid / Path point at the folder — if we
    follow ParentGuid, POUs land under Application and remove_orphans deletes
    them (not listed as root-level files).
    """
    if (
        dir_parent_obj is not None
        and application_obj is not None
        and dir_parent_obj is not application_obj
    ):
        return dir_parent_obj

    meta = _peek_export_root_meta(full_path)
    if meta is None:
        return dir_parent_obj

    # Recipe PersistentVariables always belongs under live RecipeManager — do not
    # trust stale ParentGuid (may point at Application or another session).
    if meta.get(u"type_guid") == _normalize_object_guid(PERSISTENT_VARIABLES_TYPE_GUID):
        recipe_manager = _find_recipe_manager(application_obj)
        if recipe_manager is not None:
            return recipe_manager
        safe_print(
            u"Warning: RecipeManager not found; cannot place PersistentVariables"
        )
        return dir_parent_obj

    parent_guid = meta.get(u"parent_guid")
    if parent_guid:
        found = _find_object_by_guid_subtree(application_obj, parent_guid)
        if found is not None:
            return found

    if _object_guid(dir_parent_obj) == parent_guid:
        return dir_parent_obj

    return dir_parent_obj


def collect_pending_native_import_guids(dir_path, child_names=None):
    """
    Object Guids of native XML files about to be (re)imported in this directory.

    Used so children (e.g. PersistentVariables) are deferred until their parent
    file (e.g. RecipeManager.xml) has been removed and re-imported — otherwise
    alphabetically-earlier children are wiped when the parent is replaced.
    """
    guids = set()
    try:
        names = child_names if child_names is not None else os.listdir(dir_path)
    except (OSError, IOError):
        return guids
    for child in names:
        try:
            if child.lower().endswith(u".xml.st"):
                continue
        except Exception:
            pass
        filename, ext = os.path.splitext(child)
        if ext != u".xml" or u"." in filename:
            continue
        full_path = os.path.join(dir_path, child)
        if should_skip_application_import_file(child, full_path):
            continue
        if not os.path.isfile(ensure_unicode_path(full_path)):
            continue
        meta = _peek_export_root_meta(full_path)
        if meta and meta.get(u"guid"):
            guids.add(meta[u"guid"])
    return guids


def should_defer_native_import(
    child, full_path, application_obj, pending_import_guids=None
):
    filename, ext = os.path.splitext(child)
    if ext != u".xml" or u"." in filename:
        return False
    if should_skip_application_import_file(child, full_path):
        return False
    meta = _peek_export_root_meta(full_path)
    if meta is None:
        return False

    # After PersistentVars.gvl.st (more dots → later in first pass). Dot-sort alone
    # would import PersistentVariables.xml before the RETAIN GVL ST update.
    if (
        filename == u"PersistentVariables"
        or meta.get(u"type_guid")
        == _normalize_object_guid(PERSISTENT_VARIABLES_TYPE_GUID)
    ):
        return True

    if not meta.get(u"parent_guid"):
        return False
    parent_guid = meta[u"parent_guid"]
    if _object_guid(application_obj) == parent_guid:
        return False
    # Parent XML is in this import batch — wait until it is re-created.
    if pending_import_guids and parent_guid in pending_import_guids:
        return True
    return _find_object_by_guid_subtree(application_obj, parent_guid) is None


def _rewrite_native_parent_guids(src_path, live_parent_guid, dest_path):
    """
    Rewrite root ParentGuid / ParentSVNodeGuid to the live parent object Guid.

    CODESYS import_native validates these against the project tree; a stale Guid
    from another project/session makes recipe XML import silently fail.
    """
    return _rewrite_native_device_import_guids(
        src_path, live_parent_guid, dest_path, live_host_guid=None
    )


def _rewrite_native_device_import_guids_stream(
    src_bytes, dest_bytes, live_parent, live_host
):
    """Line-stream Guid rewrite — no full-file unicode load."""
    changed = False
    parent_done = False
    parent_sv_done = False
    with open_utf8(src_bytes, "r") as src:
        with open_utf8(dest_bytes, "w") as dst:
            for line in src:
                out = line
                if live_parent and (not parent_done):
                    m = _PARENT_GUID_LINE_RE.match(line.rstrip(u"\r\n"))
                    if m:
                        out = m.group(u"pre") + live_parent + m.group(u"suf") + u"\n"
                        parent_done = True
                        changed = True
                if live_parent and (not parent_sv_done):
                    m = _PARENT_SV_GUID_LINE_RE.match(out.rstrip(u"\r\n"))
                    if m:
                        out = m.group(u"pre") + live_parent + m.group(u"suf") + u"\n"
                        parent_sv_done = True
                        changed = True
                if live_host:
                    m = _HOST_GUID_LINE_RE.match(out.rstrip(u"\r\n"))
                    if m:
                        out = m.group(u"pre") + live_host + m.group(u"suf") + u"\n"
                        changed = True
                dst.write(out)
    return changed


def _native_import_guids_already_match(src_path, live_parent_guid, live_host_guid=None):
    """
    Cheap head peek: skip full Guid rewrite when ParentGuid / first HostObjectGuid
    already match the live project.
    """
    live_parent = _normalize_object_guid(live_parent_guid)
    live_host = _normalize_object_guid(live_host_guid)
    if not live_parent and not live_host:
        return True
    head = _read_export_head(src_path, size=16384)
    if not head:
        return False
    if live_parent:
        m = _EXPORT_ROOT_PARENT_GUID_RE.search(head)
        if not m or _normalize_object_guid(m.group(1)) != live_parent:
            return False
    if live_host:
        m = re.search(
            ur'<Single Name="HostObjectGuid" Type="System\.Guid">([^<]+)</Single>',
            head,
            re.IGNORECASE,
        )
        if not m or _normalize_object_guid(m.group(1)) != live_host:
            return False
    return True


def _rewrite_native_device_import_guids(
    src_path, live_parent_guid, dest_path, live_host_guid=None, stream=False
):
    """
    Rewrite Guids so native device XML imports under the live project tree.

    - First ParentGuid / ParentSVNodeGuid → live parent (only root entry;
      nested IsRoot=False rows keep their exported parent chain).
    - All HostObjectGuid → live PLC device (I/O mapping host).

    ``stream=True`` rewrites line-by-line (for bit-heavy / >8MB XML).
    """
    src_bytes = ensure_unicode_path(src_path)
    dest_bytes = ensure_unicode_path(dest_path)
    live_parent = _normalize_object_guid(live_parent_guid)
    live_host = _normalize_object_guid(live_host_guid)
    if not live_parent and not live_host:
        return False
    if _native_import_guids_already_match(src_bytes, live_parent, live_host):
        return False
    if stream or xml_is_bit_heavy(src_bytes):
        changed = _rewrite_native_device_import_guids_stream(
            src_bytes, dest_bytes, live_parent, live_host
        )
        if changed:
            safe_print(
                u"  Stream-rewrote device import Guids for "
                + os.path.basename(src_bytes)
            )
        return changed
    with open_utf8(src_bytes, "r") as f:
        text = f.read()

    def _sub_first(pattern, repl, s):
        return re.sub(pattern, repl, s, count=1, flags=re.IGNORECASE)

    new_text = text
    if live_parent:
        new_text = _sub_first(
            ur'(<Single Name="ParentGuid" Type="System\.Guid">)[^<]*(</Single>)',
            ur"\g<1>" + live_parent + ur"\g<2>",
            new_text,
        )
        new_text = _sub_first(
            ur'(<Single Name="ParentSVNodeGuid" Type="System\.Guid">)[^<]*(</Single>)',
            ur"\g<1>" + live_parent + ur"\g<2>",
            new_text,
        )
    if live_host:
        new_text = re.sub(
            ur'(<Single Name="HostObjectGuid" Type="System\.Guid">)[^<]*(</Single>)',
            ur"\g<1>" + live_host + ur"\g<2>",
            new_text,
            flags=re.IGNORECASE,
        )
    if new_text == text:
        return False
    with open_utf8(dest_bytes, "w") as f:
        f.write(new_text)
    return True


def should_skip_application_import_file(child, full_path):
    """
    Task config, visualisations, vis manager, RecipeManager and recipe
    PersistentVariables are exported for diff/reference but must not be imported.

    Mismatched recipe default-value vs VarName counts in PersistentVariables.xml
    trigger IndexOutOfRange during Online comparison (unpack project context).
    RETAIN GVL is applied via .gvl.st only; its .gvl.xml is also skipped.
    """
    filename, ext = os.path.splitext(child)
    if filename.endswith(u".vis") and ext == u".xml":
        return True
    if ext == u".xml" and filename in (
        u"RecipeManager",
        u"PersistentVariables",
    ):
        return True
    if ext != u".xml":
        return False
    if not os.path.isfile(ensure_unicode_path(full_path)):
        return False
    type_guid = _peek_export_root_type_guid(full_path)
    return type_guid in IMPORT_SKIP_NATIVE_TYPE_GUIDS


def is_template_managed_application_object(obj):
    obj_type = get_object_type(obj)
    if obj_type in (ObjectType.TASK_CONFIGURATION, ObjectType.VISUALISATION):
        return True
    return _normalize_object_guid(getattr(obj, "type", None)) in IMPORT_SKIP_NATIVE_TYPE_GUIDS


def _remove_named_child(parent_obj, name, allowed_types):
    for obj in list(parent_obj.get_children()):
        if obj.get_name() != name:
            continue
        if get_object_type(obj) not in allowed_types:
            continue
        safe_print(u"Removing " + name)
        obj.remove()
        return


def remove_object_for_import_child(child, dir_path, dir_parent_obj, application_obj=None):
    """
    Remove only the project object that corresponds to a single import file.

    Used immediately before importing that file so unrelated objects (e.g. GVL,
    PLC_PRG, Libs) are not deleted up front and lost when import aborts midway.

    Textual ST POU/DUT/method files update in place (no remove) to avoid
    create_* round-trips and preserve Guids; orphan members are cleaned after
    the directory pass.
    """
    try:
        if child.lower().endswith(u".xml.st"):
            return
    except Exception:
        pass

    full_path = os.path.join(dir_path, child)
    filename, ext = os.path.splitext(child)

    if os.path.isdir(full_path):
        _remove_named_child(dir_parent_obj, child, (ObjectType.FOLDER,))
        return

    # Ladder/FBD `.txt` renderings and any other non-source files must not
    # remove project objects. The sub-POU branch below used to run on
    # `Parent.Child.txt` before this check and could delete the member.
    if ext not in (u".xml", u".st"):
        return

    if filename.endswith(u".gvl"):
        if ext != u".st":
            return
        name = filename.replace(u".gvl", u"")
        gvl_xml_path = os.path.join(dir_path, name + u".gvl.xml")
        if os.path.isfile(ensure_unicode_path(gvl_xml_path)) and _gvl_sidecar_is_persistent(
            gvl_xml_path
        ):
            safe_print(u"Keeping persistent GVL (ST-only import): " + name)
            return
        _remove_named_child(
            dir_parent_obj, name, (ObjectType.GVL, ObjectType.GVL_PERSISTENT)
        )
        return

    if filename.endswith(u".vis"):
        if ext != u".xml":
            return
        name = filename.replace(u".vis", u"")
        _remove_named_child(dir_parent_obj, name, (ObjectType.VISUALISATION,))
        return

    # ST POU / DUT / method: import_* updates textual declaration in place.
    # Still remove a same-named object of the wrong type so create_* can succeed.
    if ext == u".st":
        if u"." in filename:
            return
        for obj in list(dir_parent_obj.get_children()):
            if obj.get_name() != filename:
                continue
            obj_type = get_object_type(obj)
            if obj_type in (ObjectType.POU, ObjectType.DUT):
                return
            safe_print(u"Removing " + filename)
            obj.remove()
            return
        return

    if u"." in filename:
        parent_name, member_name = filename.split(u".", 1)
        parent_obj = first_of_type_or_none(
            dir_parent_obj.find(parent_name), ObjectType.POU
        )
        if parent_obj is None:
            return
        for sub in list(parent_obj.get_children()):
            if sub.get_name() != member_name:
                continue
            if get_object_type(sub) not in SUB_POU_MEMBER_TYPES:
                continue
            safe_print(u"Removing " + parent_name + u"." + member_name)
            sub.remove()
            return
        return

    if application_obj is None:
        application_obj = dir_parent_obj

    meta = _peek_export_root_meta(full_path) if ext == u".xml" else None
    name = meta.get(u"name") if meta and meta.get(u"name") else filename
    parent_obj = (
        resolve_native_import_parent(application_obj, dir_parent_obj, full_path)
        if ext == u".xml"
        else dir_parent_obj
    )

    for obj in list(parent_obj.get_children()):
        if obj.get_name() != name:
            continue
        obj_type = get_object_type(obj)
        if obj_type in OBJECT_TYPE_TO_EXPORT_FUNCTION or obj_type == ObjectType.UNKNOWN:
            safe_print(u"Removing " + name)
            obj.remove()
        return


def remove_orphan_sub_pou_members(parent_obj, dir_path):
    """
    Remove METHOD/ACTION/… under POUs with no matching Parent.Child file.

    Needed because textual ST POUs are updated in place (parent Guid kept) and
    no longer wipe children via remove+recreate.
    """
    dir_path = ensure_unicode_path(dir_path)
    expected_members = set()
    try:
        names = os.listdir(dir_path)
    except (OSError, IOError):
        return
    for child in names:
        try:
            if child.lower().endswith(u".xml.st"):
                continue
        except Exception:
            pass
        filename, ext = os.path.splitext(child)
        if ext not in (u".st", u".xml") or u"." not in filename:
            continue
        parent_name, member_name = filename.split(u".", 1)
        expected_members.add((parent_name, member_name))

    for obj in list(parent_obj.get_children()):
        if get_object_type(obj) != ObjectType.POU:
            continue
        pou_name = obj.get_name()
        for sub in list(obj.get_children()):
            if get_object_type(sub) not in SUB_POU_MEMBER_TYPES:
                continue
            if (pou_name, sub.get_name()) in expected_members:
                continue
            safe_print(u"Removing orphan " + pou_name + u"." + sub.get_name())
            sub.remove()


def remove_orphans_in_parent(parent_obj, dir_path, rel_path=u""):
    """Remove application objects with no matching file on disk (after full import)."""
    from codescribe_filter import get_active_filter, join_rel_path

    dir_path_bytes = ensure_unicode_path(dir_path)
    if not os.path.isdir(dir_path_bytes):
        return

    filt = get_active_filter()
    expected = collect_application_import_object_names(dir_path)
    remove_orphan_sub_pou_members(parent_obj, dir_path)
    for obj in list(parent_obj.get_children()):
        name = obj.get_name()
        obj_type = get_object_type(obj)
        obj_rel = join_rel_path(rel_path, name)

        # Skipped by ignore/select: leave the live project object alone.
        if filt.is_active() and not filt.allows(name, obj_rel):
            continue

        if name in expected:
            if obj_type == ObjectType.FOLDER:
                subdir = os.path.join(dir_path, name)
                child_folder = first_of_type_or_none(
                    parent_obj.find(name), ObjectType.FOLDER
                )
                if child_folder is not None:
                    remove_orphans_in_parent(child_folder, subdir, obj_rel)
            continue

        if is_template_managed_application_object(obj):
            continue

        if obj_type in OBJECT_TYPE_TO_EXPORT_FUNCTION or obj_type == ObjectType.UNKNOWN:
            safe_print(u"Removing orphan " + name)
            obj.remove()


def collect_application_import_object_names(dir_path):
    """
    Top-level application object names that import_from_files will recreate.

    Includes native-xml objects (e.g. DifferentialMonitor, Symbols) whose type
    is not in OBJECT_TYPE_TO_EXPORT_FUNCTION and were therefore not removed
    by the older import cleanup logic.
    """
    names = set()
    for child in os.listdir(dir_path):
        try:
            if child.lower().endswith(u".xml.st"):
                continue
        except Exception:
            pass

        full_path = os.path.join(dir_path, child)
        filename, ext = os.path.splitext(child)

        if should_skip_application_import_file(child, full_path):
            continue

        if os.path.isdir(full_path):
            names.add(child)
            continue

        if filename.endswith(u".gvl"):
            if ext == u".st":
                names.add(filename.replace(u".gvl", u""))
            continue
        if filename.endswith(u".vis"):
            if ext == u".xml":
                names.add(filename.replace(u".vis", u""))
            continue
        if u"." in filename:
            # Parent.Child.xml / Parent.Method.st — sub-POU; parent is removed only
            # when Parent.xml or Parent.st is present in the application folder.
            continue
        if ext == u".xml":
            names.add(filename)
        elif ext == u".st":
            names.add(filename)
    return names


def remove_tracked_objects(obj_list, import_dir_path=None):
    import_names = None
    if import_dir_path is not None:
        import_names = collect_application_import_object_names(import_dir_path)

    for obj in obj_list:
        name = obj.get_name()
        obj_type = get_object_type(obj)
        if obj_type in OBJECT_TYPE_TO_EXPORT_FUNCTION:
            safe_print(u"Removing " + name)
            obj.remove()
        elif import_names is not None and name in import_names:
            safe_print(u"Removing " + name)
            obj.remove()