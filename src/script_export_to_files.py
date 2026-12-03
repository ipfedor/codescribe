# -*- coding: utf-8 -*-
# REMEMBER: this is python 2.7
from __future__ import print_function

import gc
import os
import time

import scriptengine  # type: ignore

from codescribe_filter import (
    clear_active_filter,
    copy_filter_files_to_staging,
    join_rel_path,
    load_active_filter,
)
from communication_import_export import export_communication
from device_tree_import_export import (
    clear_device_tree_peek_caches,
    export_device_tree_siblings,
)
from entrypoint import find_application, find_communication, get_device_entrypoints, get_src_folder
import graphical_export
from import_export import (
    clear_xml_peek_caches,
    export_application_child,
)
from object_type import ObjectType, get_object_type
from util import *


try:
    print_python_version()
    assert_project_open()
    clear_xml_peek_caches()
    clear_device_tree_peek_caches()
    graphical_export.reset_stats()

    src_folder = get_src_folder(scriptengine.projects.primary)
    object_filter = load_active_filter(src_folder)
    staging_folder = begin_export_folder(src_folder)
    if not object_filter.is_active():
        copy_filter_files_to_staging(src_folder, staging_folder)
    safe_print("Writing to: " + staging_folder)
    t_all = time.time()

    for device_obj in get_device_entrypoints(scriptengine.projects.primary):
        device_name = device_obj.get_name()
        safe_print(u"Device: " + device_name)
        # device_name может быть unicode
        device_folder = ensure_unicode_path(os.path.join(staging_folder, device_name))
        os.mkdir(device_folder)

        application = find_application(device_obj)
        application_folder = ensure_unicode_path(os.path.join(device_folder, "application"))
        os.mkdir(application_folder)

        t0 = time.time()
        for child_obj in application.get_children():
            # No per-child gc.collect(): was slowing export; one collect at end is enough.
            child_name = child_obj.get_name()
            if object_filter.is_active():
                rel = join_rel_path(u"", child_name)
                obj_type = get_object_type(child_obj)
                if obj_type == ObjectType.FOLDER:
                    if not object_filter.should_visit_folder(child_name, rel):
                        continue
                elif not object_filter.allows(child_name, rel):
                    continue
            safe_print(u"  Exporting: " + child_name)
            export_application_child(child_obj, application, application_folder)
        log_elapsed(u"application export " + device_name, t0)

        # Device tree / Communication are full-sync only when no Application filter.
        if object_filter.is_active():
            safe_print(
                u"  Skipping devices/communication export "
                u"(object filter active — Application merge only)"
            )
        else:
            communication = find_communication(device_obj)
            if communication is not None:
                t0 = time.time()
                export_communication(communication, device_folder)
                log_elapsed(u"communication export " + device_name, t0)

            t0 = time.time()
            device_tree_exported = export_device_tree_siblings(
                device_obj, device_folder, application, communication
            )
            log_elapsed(u"device-tree export " + device_name, t0)

            if communication is None and not device_tree_exported:
                print(
                    "Warning: No Communication object and no exportable device-tree siblings "
                    "(Ethernet/Modbus/...) for device " + device_obj.get_name()
                )

    # Дополнительная обработка XML (если подключён внешний конвертер).
    # Важно: запускать после того, как все XML уже записаны на диск.
    t0 = time.time()
    if object_filter.is_active():
        finalize_export_folder_merge(src_folder, staging_folder)
    else:
        finalize_export_folder(src_folder, staging_folder)
    log_elapsed(u"finalize export folder", t0)
    # Single GC after all native exports (not after every object).
    gc.collect()
    t0 = time.time()
    try_run_codesys_export_converter(src_folder, target_folder=src_folder)
    log_elapsed(u"XML converter", t0)
    clear_active_export_staging()
    clear_active_filter()
    clear_xml_peek_caches()
    clear_device_tree_peek_caches()
    log_elapsed(u"export total", t_all)
    safe_print("Export folder: " + src_folder)
    rendering_summary = graphical_export.summary()
    if rendering_summary is not None:
        safe_print(rendering_summary)
except ExportFolderLockedError:
    clear_active_filter()
    raise
except Exception as e:
    clear_active_filter()
    # Безопасный вывод исключения
    try:
        print(e)
    except UnicodeEncodeError:
        print(unicode(e).encode('utf-8'))
    raise e

safe_print("Done!")
