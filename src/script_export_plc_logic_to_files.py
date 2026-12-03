# -*- coding: utf-8 -*-
# REMEMBER: this is python 2.7
from __future__ import print_function

import gc
import os
import time

import scriptengine  # type: ignore

from codescribe_filter import clear_active_filter, join_rel_path, load_active_filter
from entrypoint import (
    APPLICATION_FOLDER_NAME,
    find_application,
    get_device_entrypoints,
    get_src_folder,
)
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
    graphical_export.reset_stats()

    src_folder = get_src_folder(scriptengine.projects.primary)
    object_filter = load_active_filter(src_folder)
    staging_folder = begin_export_folder(src_folder)
    safe_print(u"Writing PLC Logic to: " + staging_folder)
    t_all = time.time()

    for device_obj in get_device_entrypoints(scriptengine.projects.primary):
        device_name = device_obj.get_name()
        safe_print(u"Device: " + device_name)
        device_folder = ensure_unicode_path(os.path.join(staging_folder, device_name))
        os.mkdir(device_folder)

        application = find_application(device_obj)
        application_folder = ensure_unicode_path(
            os.path.join(device_folder, APPLICATION_FOLDER_NAME)
        )
        os.mkdir(application_folder)

        t0 = time.time()
        for child_obj in application.get_children():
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

    # Replace only Device/application/; leave devices/ and communication/ on disk.
    # With a name filter, merge so skipped POUs are not wiped from disk.
    t0 = time.time()
    if object_filter.is_active():
        live_app_folders = finalize_export_named_subfolders_merge(
            src_folder, staging_folder, APPLICATION_FOLDER_NAME
        )
    else:
        live_app_folders = finalize_export_named_subfolders(
            src_folder, staging_folder, APPLICATION_FOLDER_NAME
        )
    log_elapsed(u"finalize PLC Logic folders", t0)
    gc.collect()
    t0 = time.time()
    for app_folder in live_app_folders:
        try_run_codesys_export_converter(app_folder, target_folder=src_folder)
        safe_print(u"  " + app_folder)
    log_elapsed(u"XML converter", t0)
    clear_active_export_staging()
    clear_active_filter()
    clear_xml_peek_caches()
    log_elapsed(u"PLC Logic export total", t_all)
    safe_print(u"PLC Logic export folder: " + src_folder)
    rendering_summary = graphical_export.summary()
    if rendering_summary is not None:
        safe_print(rendering_summary)
except ExportFolderLockedError:
    clear_active_filter()
    raise
except Exception as e:
    clear_active_filter()
    try:
        print(e)
    except UnicodeEncodeError:
        print(unicode(e).encode("utf-8"))
    raise e

safe_print("Done!")
