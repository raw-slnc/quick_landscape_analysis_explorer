# -*- coding: utf-8 -*-
"""Named, portable terrain-analysis ZIP packages."""

import datetime
import json
import os
import re
import shutil
import uuid
import zipfile


ROOT_FOLDER = "quick_landscape_analysis"
ANALYSES_FOLDER = "analyses"
EXPORTS_FOLDER = "exports"
# Written by the Layers export: what the layer panel menu needs to make the
# print layout of the exported group (no link to the ZIP is needed).
LAYOUT_RECORD_NAME = "qlae_layout.json"
MANIFEST_NAME = "analysis.json"
GEOPDF_MEMBER = "data/geopdf.pdf"


class PackageError(Exception):
    pass


def storage_directory(project_directory):
    if not project_directory:
        raise PackageError("project_not_saved")
    return os.path.join(project_directory, ROOT_FOLDER, ANALYSES_FOLDER)


def package_file_name(analysis_name):
    name = " ".join(str(analysis_name).strip().split())
    if not name:
        raise PackageError("analysis_name_required")
    safe = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", name).strip(" .")
    if not safe:
        raise PackageError("analysis_name_required")
    return safe + ".zip"


def export_directory(package_path_value):
    ('Where the Layers export writes an analysis: exports/<name>/ beside '
     'analyses/.')

    absolute = os.path.abspath(package_path_value)
    root = os.path.dirname(os.path.dirname(absolute))
    return os.path.join(
        root, EXPORTS_FOLDER, os.path.splitext(os.path.basename(absolute))[0]
    )


def package_path(project_directory, analysis_name):
    return os.path.join(
        storage_directory(project_directory), package_file_name(analysis_name)
    )


def read_manifest(path):
    try:
        with zipfile.ZipFile(path, "r") as archive:
            payload = archive.read(MANIFEST_NAME)
        manifest = json.loads(payload.decode("utf-8"))
    except (OSError, KeyError, ValueError, zipfile.BadZipFile) as error:
        raise PackageError("invalid_package") from error
    if not isinstance(manifest, dict) or not manifest.get("analysis_name"):
        raise PackageError("invalid_package")
    return manifest


def replace_geopdf(package_path_value, pdf_path, dem_path=None):
    ('Replace the optional GeoPDF in a package without changing its '
     'analysis data.')

    manifest, temporary = stage_geopdf(package_path_value, pdf_path, dem_path)
    try:
        os.replace(temporary, os.path.abspath(package_path_value))
    finally:
        if os.path.exists(temporary):
            os.remove(temporary)
    return manifest


def stage_geopdf(package_path_value, pdf_path, dem_path=None):
    ('Build a replacement ZIP; the caller must swap it after releasing '
     'ZIP layers.')

    manifest = read_manifest(package_path_value)
    outputs = manifest.setdefault("outputs", {})
    previous = outputs.get("geopdf")
    dem_member = outputs.get("dem_geopdf") if dem_path else None
    outputs["geopdf"] = GEOPDF_MEMBER
    path = os.path.abspath(package_path_value)
    temporary = path + ".{}.tmp".format(uuid.uuid4().hex)
    try:
        with (
            zipfile.ZipFile(path) as source,
            zipfile.ZipFile(temporary, "w", allowZip64=True) as target,
        ):
            for info in source.infolist():
                if info.filename in (
                    MANIFEST_NAME,
                    previous,
                    GEOPDF_MEMBER,
                    dem_member,
                ):
                    continue
                if info.is_dir():
                    target.writestr(info, b"")
                else:
                    with (
                        source.open(info) as input_stream,
                        target.open(info, "w") as output_stream,
                    ):
                        shutil.copyfileobj(
                            input_stream, output_stream, 1024 * 1024
                        )
            target.writestr(
                MANIFEST_NAME,
                json.dumps(manifest, ensure_ascii=False, indent=2).encode(
                    "utf-8"
                ),
            )
            target.write(
                pdf_path, GEOPDF_MEMBER, compress_type=zipfile.ZIP_STORED
            )
            if dem_member:
                target.write(
                    dem_path, dem_member, compress_type=zipfile.ZIP_STORED
                )
    except BaseException:
        if os.path.exists(temporary):
            os.remove(temporary)
        raise
    return manifest, temporary


def normalized_name(analysis_name):
    """The analysis name as it is stored: runs of spaces become one."""

    return " ".join(str(analysis_name).strip().split())


def renamed_package_path(path, new_name):
    """Where ``path`` goes when renamed to ``new_name`` (same folder)."""

    return os.path.join(
        os.path.dirname(os.path.abspath(path)), package_file_name(new_name)
    )


def is_same_file_path(first, second):
    return os.path.normcase(os.path.abspath(first)) == os.path.normcase(
        os.path.abspath(second)
    )


def rename_package(path, new_name, retry=None):
    """Rename an analysis: the ZIP file and the name in its manifest.

    The ZIP is written anew beside the old one (a ZIP member cannot be
    replaced in place), then swapped in. When the old ZIP cannot be removed
    (in use, on Windows), the new one is removed again and nothing changes.
    ``retry(operation)`` runs the swap and the removal of the old ZIP, and
    may run them again while the file is still held (on Windows a file let
    go of can stay locked for a moment). Returns the new path.
    """

    def run(operation):
        return retry(operation) if retry is not None else operation()

    path = os.path.abspath(path)
    name = normalized_name(new_name)
    new_path = renamed_package_path(path, name)
    same_file = is_same_file_path(new_path, path)
    if not same_file and os.path.exists(new_path):
        raise PackageError("analysis_name_taken")
    manifest = read_manifest(path)
    manifest["analysis_name"] = name
    payload = json.dumps(manifest, ensure_ascii=False, indent=2).encode(
        "utf-8"
    )
    temporary = new_path + ".{}.tmp".format(uuid.uuid4().hex)
    try:
        with (
            zipfile.ZipFile(path, "r") as source,
            zipfile.ZipFile(
                temporary, "w", compression=zipfile.ZIP_STORED, allowZip64=True
            ) as target,
        ):
            for info in source.infolist():
                copied = zipfile.ZipInfo(info.filename, info.date_time)
                copied.compress_type = zipfile.ZIP_STORED
                copied.external_attr = info.external_attr
                if info.filename == MANIFEST_NAME:
                    target.writestr(copied, payload)
                    continue
                # The size lets zipfile choose ZIP64 for large members.
                copied.file_size = info.file_size
                with (
                    source.open(info) as reader,
                    target.open(copied, "w") as writer,
                ):
                    shutil.copyfileobj(reader, writer, 1024 * 1024)
        if same_file:
            run(lambda: os.replace(temporary, path))
        else:
            run(lambda: os.replace(temporary, new_path))
            try:
                run(lambda: os.remove(path))
            except OSError:
                os.remove(new_path)
                raise
    finally:
        if os.path.exists(temporary):
            os.remove(temporary)
    return new_path


def list_packages(project_directory):
    try:
        folder = storage_directory(project_directory)
    except PackageError:
        return []
    if not os.path.isdir(folder):
        return []
    packages = []
    for file_name in os.listdir(folder):
        if not file_name.lower().endswith(".zip"):
            continue
        path = os.path.join(folder, file_name)
        try:
            manifest = read_manifest(path)
        except PackageError:
            continue
        packages.append((manifest["analysis_name"], path, manifest))
    # Newest analysis first (renaming does not change the order).
    packages.sort(key=lambda package: package[0].casefold())
    packages.sort(
        key=lambda package: _made_at(package[1], package[2]), reverse=True
    )
    return packages


def _made_at(path, manifest):
    """When the analysis was made (seconds since 1970), for sorting."""

    try:
        return datetime.datetime.fromisoformat(
            manifest.get("created_at", "")
        ).timestamp()
    except (TypeError, ValueError):
        # A missing or unreadable time: the file's modification time instead.
        return os.path.getmtime(path)


def vsi_path(package_path_value, member):
    absolute = os.path.abspath(package_path_value).replace("\\", "/")
    return "/vsizip/{}{}".format(absolute, "/" + member.lstrip("/"))
