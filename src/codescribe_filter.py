# -*- coding: utf-8 -*-
# REMEMBER: this is python 2.7
"""
Name filters for Application-tree import/export.

Files (looked up under the export root, then beside the .project):
  .codescribeignore  — skip these on export and import
  .codescribeselect  — if non-empty, only these names/paths are synced

Final set = (all if no select else select) minus ignore.
Match by basename and/or relative path under Application (``Folder/Name``).
Optional ``*`` glob per path segment.
"""
from __future__ import print_function

import io
import os
import shutil

from util import ensure_unicode_path, safe_print, _to_unicode_path

CODESCRIBE_IGNORE_NAME = u".codescribeignore"
CODESCRIBE_SELECT_NAME = u".codescribeselect"

_active_filter = None


def _norm_rel(path):
    if path is None:
        return u""
    path = _to_unicode_path(path)
    return path.replace(u"\\", u"/").strip(u"/")


def _fnmatch_simple(text, pattern):
    """Exact match or simple ``*`` wildcards (no ``**`` / character classes)."""
    text = _to_unicode_path(text)
    pattern = _to_unicode_path(pattern)
    if pattern == u"*":
        return True
    if u"*" not in pattern:
        return text == pattern
    parts = pattern.split(u"*")
    if not parts:
        return text == u""
    if not pattern.startswith(u"*") and not text.startswith(parts[0]):
        return False
    if not pattern.endswith(u"*") and not text.endswith(parts[-1]):
        return False
    pos = 0
    for i, part in enumerate(parts):
        if not part:
            continue
        idx = text.find(part, pos)
        if idx < 0:
            return False
        if i == 0 and not pattern.startswith(u"*") and idx != 0:
            return False
        pos = idx + len(part)
    if not pattern.endswith(u"*") and parts[-1]:
        return text.endswith(parts[-1])
    return True


def _read_pattern_file(path):
    path = ensure_unicode_path(path)
    if not os.path.isfile(path):
        return []
    patterns = []
    try:
        with io.open(path, u"r", encoding=u"utf-8") as f:
            for raw in f:
                line = raw.strip()
                if not line or line.startswith(u"#"):
                    continue
                patterns.append(_norm_rel(line))
    except (IOError, OSError, UnicodeError) as e:
        safe_print(u"Warning: could not read " + path + u": " + unicode(e))
    return patterns


def _find_named_file(export_root, filename):
    """Prefer export root; fall back to parent (folder that holds the .project)."""
    export_root = ensure_unicode_path(export_root)
    candidates = [os.path.join(export_root, filename)]
    parent = os.path.dirname(export_root)
    if parent and parent != export_root:
        candidates.append(os.path.join(parent, filename))
    for path in candidates:
        if os.path.isfile(ensure_unicode_path(path)):
            return ensure_unicode_path(path)
    return None


def object_name_from_import_child(child):
    """Basename of the Application object corresponding to an import file/dir name."""
    child = _to_unicode_path(child)
    if os.path.splitext(child)[1] == u"":
        return child
    filename, ext = os.path.splitext(child)
    if filename.endswith(u".gvl"):
        return filename[: -len(u".gvl")]
    if filename.endswith(u".vis"):
        return filename[: -len(u".vis")]
    if u"." in filename and ext in (u".st", u".xml"):
        # Parent.Method — filter applies to the parent POU name.
        return filename.split(u".", 1)[0]
    return filename


class ObjectNameFilter(object):
    def __init__(self, select_patterns=None, ignore_patterns=None, sources=None):
        self.select = list(select_patterns or [])
        self.ignore = list(ignore_patterns or [])
        self.sources = list(sources or [])

    @classmethod
    def empty(cls):
        return cls()

    @classmethod
    def load(cls, export_root):
        export_root = ensure_unicode_path(export_root)
        sources = []
        ignore_path = _find_named_file(export_root, CODESCRIBE_IGNORE_NAME)
        select_path = _find_named_file(export_root, CODESCRIBE_SELECT_NAME)
        ignore = _read_pattern_file(ignore_path) if ignore_path else []
        select = _read_pattern_file(select_path) if select_path else []
        if ignore_path:
            sources.append(ignore_path)
        if select_path:
            sources.append(select_path)
        filt = cls(select_patterns=select, ignore_patterns=ignore, sources=sources)
        if filt.is_active():
            safe_print(u"Object filter active:")
            if select:
                safe_print(u"  select (" + unicode(len(select)) + u"): " + u", ".join(select))
            if ignore:
                safe_print(u"  ignore (" + unicode(len(ignore)) + u"): " + u", ".join(ignore))
            for src in sources:
                safe_print(u"  file: " + src)
        return filt

    def is_active(self):
        return bool(self.select) or bool(self.ignore)

    def uses_whitelist(self):
        return bool(self.select)

    def _pattern_matches(self, pattern, name, rel_path):
        pattern = _norm_rel(pattern)
        name = _to_unicode_path(name)
        rel_path = _norm_rel(rel_path)
        if not pattern:
            return False
        if u"/" in pattern:
            return _fnmatch_simple(rel_path, pattern)
        # Basename pattern: match object name or last path segment.
        if _fnmatch_simple(name, pattern):
            return True
        if rel_path:
            base = rel_path.rsplit(u"/", 1)[-1]
            if _fnmatch_simple(base, pattern):
                return True
        return False

    def _matches_any(self, patterns, name, rel_path):
        for pattern in patterns:
            if self._pattern_matches(pattern, name, rel_path):
                return True
        return False

    def _ancestor_selected(self, rel_path):
        rel_path = _norm_rel(rel_path)
        if not rel_path or not self.select:
            return False
        parts = rel_path.split(u"/")
        for i in range(1, len(parts)):
            ancestor = u"/".join(parts[:i])
            if self._matches_any(self.select, parts[i - 1], ancestor):
                return True
        return False

    def is_ignored(self, name, rel_path=None):
        return self._matches_any(self.ignore, name, _norm_rel(rel_path) or name)

    def is_selected(self, name, rel_path=None):
        rel_path = _norm_rel(rel_path) or _to_unicode_path(name)
        if not self.select:
            return True
        if self._matches_any(self.select, name, rel_path):
            return True
        if self._ancestor_selected(rel_path):
            return True
        return False

    def allows(self, name, rel_path=None):
        """True when this object should be exported or imported."""
        rel_path = _norm_rel(rel_path) or _to_unicode_path(name)
        if self.is_ignored(name, rel_path):
            return False
        return self.is_selected(name, rel_path)

    def _select_could_match_under(self, rel_path):
        rel_path = _norm_rel(rel_path)
        prefix = (rel_path + u"/") if rel_path else u""
        for pattern in self.select:
            pat = _norm_rel(pattern)
            if u"/" not in pat:
                # Basename-only select may match a nested object — keep walking.
                return True
            if prefix and (pat.startswith(prefix) or _fnmatch_simple(rel_path, pat.split(u"/")[0])):
                return True
            if not prefix:
                return True
            # Pattern ``Folder/Child`` while at ``Folder``
            if pat.startswith(prefix):
                return True
            first = pat.split(u"/", 1)[0]
            if rel_path == first or _fnmatch_simple(rel_path.rsplit(u"/", 1)[-1], first):
                return True
        return False

    def should_visit_folder(self, name, rel_path=None):
        """Enter a folder when it is allowed, or a descendant might be selected."""
        rel_path = _norm_rel(rel_path) or _to_unicode_path(name)
        if self.is_ignored(name, rel_path):
            return False
        if not self.select:
            return True
        if self.allows(name, rel_path):
            return True
        return self._select_could_match_under(rel_path)

    def allows_import_child(self, child, rel_dir=None):
        """
        Filter an application import file or directory name.

        ``rel_dir`` is the path under Application/ to the parent folder
        (empty at application root).
        """
        name = object_name_from_import_child(child)
        rel_dir = _norm_rel(rel_dir)
        rel_path = u"/".join([p for p in (rel_dir, name) if p])
        return self.allows(name, rel_path)


def get_active_filter():
    global _active_filter
    if _active_filter is None:
        return ObjectNameFilter.empty()
    return _active_filter


def set_active_filter(filt):
    global _active_filter
    _active_filter = filt


def clear_active_filter():
    global _active_filter
    _active_filter = None


def load_active_filter(export_root):
    filt = ObjectNameFilter.load(export_root)
    set_active_filter(filt)
    return filt


def copy_filter_files_to_staging(export_root, staging_folder):
    """Keep ignore/select files across a full staging replace."""
    export_root = ensure_unicode_path(export_root)
    staging_folder = ensure_unicode_path(staging_folder)
    for filename in (CODESCRIBE_IGNORE_NAME, CODESCRIBE_SELECT_NAME):
        src = os.path.join(export_root, filename)
        if os.path.isfile(ensure_unicode_path(src)):
            dst = os.path.join(staging_folder, filename)
            try:
                shutil.copy2(ensure_unicode_path(src), ensure_unicode_path(dst))
            except (IOError, OSError) as e:
                safe_print(
                    u"Warning: could not copy "
                    + filename
                    + u" into staging: "
                    + unicode(e)
                )


def join_rel_path(parent_rel, name):
    parent_rel = _norm_rel(parent_rel)
    name = _to_unicode_path(name)
    if not parent_rel:
        return name
    return parent_rel + u"/" + name
