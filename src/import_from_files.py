# -*- coding: utf-8 -*-
# REMEMBER: this is python 2.7
import os
import time

from codescribe_filter import (
    clear_active_filter,
    get_active_filter,
    join_rel_path,
    load_active_filter,
    object_name_from_import_child,
)
from communication_import_export import import_communication
from device_tree_import_export import (
    clear_device_tree_peek_caches,
    import_device_tree_siblings,
)
from entrypoint import (
    APPLICATION_FOLDER_NAME,
    find_application,
    find_communication,
    get_device_entrypoints,
    get_src_folder,
)
from import_export import *
from util import *


def first_word_of_line_iter(f):
    for line in f.readlines():
        # line уже будет unicode, если файл открыт с encoding='utf-8'
        words = line.strip().split()
        if len(words) > 0:
            yield words[0]


def detect_st_object_kind(full_path):
    """
    Peek ST file keywords (TYPE vs PROGRAM/FUNCTION_BLOCK/FUNCTION).

    Must close the file before import_pou_st/import_dut reopen it: on Windows
    Python 2.7 a second open of the same path raises Errno 32 (sharing violation).
    """
    full_path_bytes = ensure_unicode_path(full_path)
    with open_utf8(full_path_bytes, "r") as f:
        for word in first_word_of_line_iter(f):
            if word == u"TYPE":
                return u"dut"
            if word in [u"PROGRAM", u"FUNCTION_BLOCK", u"FUNCTION"]:
                return u"pou"
    return None


def import_directory(dir_path, dir_parent_obj, application_obj=None, rel_path=u""):
    dir_path = ensure_unicode_path(dir_path)
    if application_obj is None:
        application_obj = dir_parent_obj

    def import_dir_fn(dp, dpo, app_obj=None, child_rel=None):
        # import_folder calls import_dir_fn(os.path.join(dir_path, child), folder_obj, ...)
        # Infer nested rel from the folder basename when child_rel is not passed.
        next_rel = child_rel
        if next_rel is None:
            folder_name = os.path.basename(ensure_unicode_path(dp))
            next_rel = join_rel_path(rel_path, folder_name)
        import_directory(dp, dpo, app_obj or application_obj, next_rel)

    children = sorted(os.listdir(dir_path), key=lambda x: x.count("."))
    pending_guids = collect_pending_native_import_guids(dir_path, children)
    deferred = []
    for child in children:
        full_path = ensure_unicode_path(os.path.join(dir_path, child))
        if should_defer_native_import(
            child, full_path, application_obj, pending_guids
        ):
            deferred.append(child)
            continue
        import_directory_child(
            child,
            dir_path,
            dir_parent_obj,
            import_dir_fn,
            application_obj,
            rel_path,
        )
    for child in deferred:
        safe_print(u"Deferred import: " + child)
        import_directory_child(
            child,
            dir_path,
            dir_parent_obj,
            import_dir_fn,
            application_obj,
            rel_path,
        )


def import_directory_child(
    child,
    dir_path,
    dir_parent_obj,
    import_dir_fn=None,
    application_obj=None,
    rel_path=u"",
):
    # Extra converter artifacts (sidecar ST for exported XML) must not be imported into CODESYS.
    # Example: `Something.xml.st`
    # Ladder/FBD readable renderings (`Something.txt`, `Parent.Action.txt`) are
    # export-only sidecars; native `.xml` is the only import source for them.
    try:
        lower = child.lower()
        if lower.endswith(".xml.st") or lower.endswith(".txt"):
            return
    except Exception:
        pass

    if import_dir_fn is None:
        import_dir_fn = import_directory

    if application_obj is None:
        application_obj = dir_parent_obj

    dir_path = ensure_unicode_path(dir_path)
    full_path = ensure_unicode_path(os.path.join(dir_path, child))
    filt = get_active_filter()
    obj_name = object_name_from_import_child(child)
    obj_rel = join_rel_path(rel_path, obj_name)
    if filt.is_active():
        if os.path.isdir(full_path):
            if not filt.should_visit_folder(obj_name, obj_rel):
                safe_print(u"Skipping import (filter): " + child)
                return
            # Do not remove+recreate the folder: siblings outside the filter must stay.
            folder_obj = ensure_folder(dir_parent_obj, child)
            import_directory(full_path, folder_obj, application_obj, obj_rel)
            return
        if not filt.allows(obj_name, obj_rel):
            safe_print(u"Skipping import (filter): " + child)
            return

    if should_skip_application_import_file(child, full_path):
        safe_print(u"Skipping import (template object): " + child)
        return

    filename, ext = os.path.splitext(child)
    if ext == u".xml" and xml_is_bit_heavy(full_path):
        live_name = None
        for obj in list(dir_parent_obj.get_children()):
            name = obj.get_name()
            if name == filename:
                live_name = name
                break
            if filename.endswith(u".gvl") and name == filename[: -len(u".gvl")]:
                live_name = name
                break
            if filename.endswith(u".vis") and name == filename[: -len(u".vis")]:
                live_name = name
                break
        if skip_bit_heavy_native_import(full_path, live_name=live_name):
            return

    remove_object_for_import_child(
        child, dir_path, dir_parent_obj, application_obj
    )

    if os.path.isdir(full_path):
        import_folder(
            child, dir_path, dir_parent_obj, import_dir_fn, application_obj
        )

    if filename.endswith(".gvl"):
        if ext == ".xml":
            # this is just here to point out that the xml is imported alongside the st file
            pass
        if ext == ".st":
            import_gvl(child, dir_path, dir_parent_obj, import_dir_fn)
    elif filename.endswith(".vis"):
        if ext == ".xml":
            import_native(
                child, dir_path, dir_parent_obj, import_dir_fn, application_obj
            )
    elif "." in filename:
        # . means some sort of sub POU
        if ext == ".xml":
            import_sub_pou(child, dir_path, dir_parent_obj, import_dir_fn)
        if ext == ".st":
            # currently only methods are exported as ST if possible
            import_method_st(child, dir_path, dir_parent_obj, import_dir_fn)
    else:
        if ext == ".xml":
            import_native(
                child, dir_path, dir_parent_obj, import_dir_fn, application_obj
            )
        if ext == ".st":
            kind = detect_st_object_kind(full_path)
            if kind == u"dut":
                import_dut(child, dir_path, dir_parent_obj, import_dir_fn)
            elif kind == u"pou":
                import_pou_st(child, dir_path, dir_parent_obj, import_dir_fn)


def import_application_from_device(device_obj, device_folder):
    """Import Device/application/ (Plc Logic) only — not devices/ or communication/."""
    application = find_application(device_obj)
    application_folder = ensure_unicode_path(
        os.path.join(device_folder, APPLICATION_FOLDER_NAME)
    )
    t0 = time.time()
    import_directory(application_folder, application, application)
    remove_orphans_in_parent(application, application_folder)
    log_elapsed(u"application import " + device_obj.get_name(), t0)
    return application


def import_plc_logic_from_files(project):
    # Keep unicode paths end-to-end (Windows Python 2.7; never utf-8 bytes).
    clear_xml_peek_caches()
    clear_device_tree_peek_caches()
    src_folder = ensure_unicode_path(get_src_folder(project))
    safe_print(u"Reading PLC Logic from: " + src_folder)
    assert_path_exists(src_folder)
    load_active_filter(src_folder)

    try:
        t_all = time.time()
        for device_obj in get_device_entrypoints(project):
            device_folder = ensure_unicode_path(
                os.path.join(src_folder, device_obj.get_name())
            )
            assert_path_exists(device_folder)
            import_application_from_device(device_obj, device_folder)
        log_elapsed(u"PLC Logic import total", t_all)
    finally:
        clear_active_filter()
        clear_xml_peek_caches()
        clear_device_tree_peek_caches()


def import_from_files(project):
    load_dotenv_if_present()
    clear_xml_peek_caches()
    clear_device_tree_peek_caches()
    # Keep unicode paths end-to-end (Windows Python 2.7; never utf-8 bytes).
    src_folder = ensure_unicode_path(get_src_folder(project))
    safe_print(u"Reading from: " + src_folder)
    assert_path_exists(src_folder)
    object_filter = load_active_filter(src_folder)

    try:
        t_all = time.time()
        for device_obj in get_device_entrypoints(project):
            device_folder = ensure_unicode_path(
                os.path.join(src_folder, device_obj.get_name())
            )
            assert_path_exists(device_folder)

            application = import_application_from_device(device_obj, device_folder)

            if object_filter.is_active():
                safe_print(
                    u"  Skipping devices/communication import "
                    u"(object filter active — Application only)"
                )
                continue

            communication = find_communication(device_obj)
            if communication is not None:
                t0 = time.time()
                import_communication(communication, device_folder, device_obj)
                log_elapsed(u"communication import " + device_obj.get_name(), t0)

            t0 = time.time()
            import_device_tree_siblings(device_obj, device_folder, application)
            log_elapsed(u"device-tree import " + device_obj.get_name(), t0)
        log_elapsed(u"import total", t_all)
    finally:
        clear_active_filter()
        clear_xml_peek_caches()
        clear_device_tree_peek_caches()
