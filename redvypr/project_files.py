"""
The files a redvypr instance uses (libraries, databases, background maps, files of the devices), and adding new ones
to it, as a link or as a copy in the folder of the project (redvypr.project). Without a gui, the window is
redvypr.widgets.redvypr_files_widget. Copying everything into the project at once is in redvypr.project_collect.

    for entry in list_files(redvypr):
        print(entry.kind, entry.name, entry.path, entry.state)
"""
import dataclasses
import logging
import os
import shutil
import sqlite3
import typing

import pydantic

from redvypr import item_attachments, item_git, project
from redvypr import items as ritems
from redvypr import metadata_sources as ms
from redvypr.datasource import DataSourceConfig, open_datasource
from redvypr.metadata_sources import LoadCancelled

logger = logging.getLogger('redvypr.project_files')

CONFIGURATION, LIBRARY, DATA, MAP, OTHER = KINDS = 'Configuration', 'Libraries', 'Data', 'Maps', 'Other files'
KIND_OF_FOLDER = {project.LIBRARIES: LIBRARY, project.DATA: DATA, project.MAPS: MAP}
CHUNK = 8 * 1024 * 1024
# files beside a raster which belong to it
SIDECARS = ('.aux.xml', '.ovr', '.msk', '.prj', '.tfw', '.wld', '.tifw', '.source.txt')
# and of other files of a map: the parts of a Shapefile, changes of a GeoPackage
MORE_SIDECARS = {'.shp': ('.shx', '.dbf', '.cpg', '.SHX', '.DBF', '.CPG', '.PRJ'), '.gpkg': ('-wal',)}


@dataclasses.dataclass
class FileEntry:
    kind: str
    name: str
    path: str                       # file or folder, '' for a database server
    used_by: str = ''
    state: str = ''                 # '', 'missing' or what is special
    place: str = ''                 # shown instead of the path
    remove: typing.Optional[typing.Callable] = None         # takes it out of redvypr, the file stays
    set_path: typing.Optional[typing.Callable] = None       # set_path(new path)
    output: bool = False            # redvypr writes there
    folder: str = ''                # for a copy in the project, of a file of a device

    @property
    def missing(self) -> bool:
        return self.state.startswith('missing')


def files_beside(path: str) -> list:
    """[(path, ending, True if it follows the name without its own ending)] of the files which belong to a file of a map."""
    stem, own = os.path.splitext(path)
    found = {}
    for ending in SIDECARS + MORE_SIDECARS.get(own.lower(), ()):
        for start in (path, stem):
            if os.path.isfile(start + ending):
                found.setdefault(os.path.normcase(start + ending), (start + ending, ending, start == stem))
    return list(found.values())


def size_of(path: str, limit: int = 2000) -> typing.Optional[int]:
    """Bytes of a file or a folder, None if there is nothing or a folder has more files than limit."""
    if os.path.isfile(path):
        return os.path.getsize(path)
    if not os.path.isdir(path):
        return None
    total = number = 0
    for folder, _folders, names in os.walk(path):
        for name in names:
            number += 1
            if number > limit:
                return None
            try:
                total += os.path.getsize(os.path.join(folder, name))
            except OSError:
                pass
    return total


def size_text(size: typing.Optional[int]) -> str:
    if size is None:
        return ''
    for unit in ('B', 'kB', 'MB', 'GB'):
        if size < 1000 or unit == 'GB':
            return f'{size:.0f} {unit}' if unit == 'B' or size >= 100 else f'{size:.1f} {unit}'
        size /= 1000


def _state(path: str) -> str:
    return '' if path and os.path.exists(path) else 'missing'


# --- the list ---
def _libraries(redvypr_instance) -> list:
    out = []
    for path in redvypr_instance.metadata_libraries:
        state = [_state(path)] if _state(path) else []
        unsaved = len(redvypr_instance.library_unsaved_of(path))
        state += [f'{unsaved} unsaved'] if unsaved else []
        state += ['git'] if item_git.find_repo(path) else []
        types = ms.library_itemtypes(path)
        out.append(FileEntry(LIBRARY, redvypr_instance.library_label(path), path, ', '.join(types) if types else 'all item types',
                             ', '.join(state), remove=lambda p=path: redvypr_instance.unload_metadata_library(p)))
    for path in redvypr_instance.libraries_not_loaded:
        def set_path(new, old=path):
            redvypr_instance.load_metadata_library(new)
            if old in redvypr_instance.libraries_not_loaded:
                redvypr_instance.libraries_not_loaded.remove(old)
        out.append(FileEntry(LIBRARY, os.path.basename(path), path, '', _state(path) or 'could not be loaded',
                             remove=lambda p=path: redvypr_instance.libraries_not_loaded.remove(p), set_path=set_path))
    for folder, problem in redvypr_instance.item_attachments_folders():
        if os.path.isdir(folder):
            out.append(FileEntry(LIBRARY, 'Attachments', folder, 'files of the items', problem or ''))
    return out


def _datasources(redvypr_instance) -> list:
    out = []
    for config in redvypr_instance.datasources:
        entry = FileEntry(DATA, config.name, '', 'reading (plots)', folder=project.DATA,
                          remove=lambda n=config.name: redvypr_instance.remove_datasource(n))
        if config.dbtype == 'sqlite':
            entry.path, entry.state = config.filepath, _state(config.filepath)
            entry.set_path = lambda new, c=config: redvypr_instance.add_datasource(c.model_copy(update={'filepath': new}))
        else:
            entry.place = f'{config.user}@{config.host}:{config.port}/{config.dbname}'
        out.append(entry)
    return out


def _of_device(device) -> list:
    """The paths in the configuration of a device, as far as its fields are marked (redvypr.project)."""
    out = []
    for model, name, folder, _default in project.marked_fields(device.custom_config, project.PROJECT_FOLDER):
        path = getattr(model, name)
        if isinstance(path, str) and path:
            path = os.path.abspath(path)
            there = os.path.isdir(path) or os.path.isdir(os.path.dirname(path))
            out.append(FileEntry(KIND_OF_FOLDER.get(folder, OTHER), os.path.basename(path), path, f'{device.name} writes',
                                 '' if there else 'missing folder', output=True, folder=folder))
    for model, name, folder, _default in project.marked_fields(device.custom_config, project.PROJECT_FILE):
        value = getattr(model, name)
        for index, path in enumerate(value if isinstance(value, list) else [value]):
            if not isinstance(path, str) or not path:
                continue

            def set_path(new, model=model, name=name, index=index):
                if isinstance(getattr(model, name), list):
                    getattr(model, name)[index] = new
                else:
                    setattr(model, name, new)
                config_changed(device)
            path_now = os.path.abspath(path)
            entry = FileEntry(KIND_OF_FOLDER.get(folder, OTHER), getattr(model, 'name', '') or os.path.basename(path_now),
                              path_now, f'{device.name} reads', _state(path_now), set_path=set_path, folder=folder)
            layers = next((c.layers for c in _map_configs(device) if any(x is model for x in c.layers)), None)
            if layers is not None:
                def remove(model=model, layers=layers):
                    layers[:] = [x for x in layers if x is not model]
                    config_changed(device)
                entry.remove = remove
            out.append(entry)
    return out


def list_files(redvypr_instance) -> typing.List[FileEntry]:
    """All files and folders redvypr_instance uses, sorted by KINDS."""
    out = []
    if redvypr_instance.project is not None:
        current = redvypr_instance.project
        out.append(FileEntry(CONFIGURATION, current.name, current.file, 'the project', _state(current.file)))
    out += _libraries(redvypr_instance) + _datasources(redvypr_instance)
    for devicedict in redvypr_instance.devices:
        out += _of_device(devicedict['device'])
    return sorted(out, key=lambda e: KINDS.index(e.kind))


# --- maps ---
def _map_configs(device) -> list:
    """The configurations of the maps of a device (a map or a dashboard)."""
    def find(value):
        if isinstance(value, pydantic.BaseModel):
            if {'layers', 'projection'} <= set(type(value).model_fields):
                yield value
            else:
                for name in type(value).model_fields:
                    yield from find(getattr(value, name, None))
        elif isinstance(value, (list, tuple, dict)):
            for entry in value.values() if isinstance(value, dict) else value:
                yield from find(entry)
    return list(find(device.custom_config))


def maps_of(redvypr_instance) -> list:
    """[(name to show, device, configuration)] of all maps."""
    out = []
    for devicedict in redvypr_instance.devices:
        device = devicedict['device']
        configs = _map_configs(device)
        out += [(device.name if len(configs) == 1 else f'{device.name}, map {n}', device, c) for n, c in enumerate(configs, 1)]
    return out


def config_changed(device):
    """Shows a changed configuration of a device."""
    device.config_changed_signal.emit()
    from PyQt6 import QtWidgets
    if isinstance(QtWidgets.QApplication.instance(), QtWidgets.QApplication):
        configs = _map_configs(device)          # the maps in a dashboard do not get the signal
        if configs:
            from redvypr.devices.plot.map_plot import MapPlotWidget
            for widget in QtWidgets.QApplication.allWidgets():
                if isinstance(widget, MapPlotWidget) and any(widget.config is c for c in configs):
                    widget.applyConfig()


# --- copies ---
def is_outside(redvypr_instance, path: str) -> bool:
    """True if a project is open and the path is not in its folder, so it can be copied into it."""
    current = redvypr_instance.project
    return current is not None and project.inside(os.path.abspath(path), current.folder) is None


def target_of(redvypr_instance, path: str, folder: str) -> str:
    """Where a copy of the path goes in the project. FileExistsError if there is something already."""
    if redvypr_instance.project is None:
        raise ValueError('There is no project to copy it to')
    target = os.path.join(redvypr_instance.project.folder, folder, os.path.basename(os.path.normpath(path)))
    if os.path.exists(target):
        raise FileExistsError(f'{target} exists already')
    os.makedirs(os.path.dirname(target), exist_ok=True)
    return target


def _copy_plain(source: str, target: str, report):
    with open(source, 'rb') as fin, open(target, 'xb') as fout:
        while chunk := fin.read(CHUNK):
            fout.write(chunk)
            report(len(chunk))
    shutil.copystat(source, target)


def _is_sqlite(path: str) -> bool:
    with open(path, 'rb') as f:
        return f.read(16) == b'SQLite format 3\0'


def _copy_sqlite(source: str, target: str, report):
    """A consistent copy, also of a database which is written at the moment."""
    done = 0
    uri = 'file:' + os.path.abspath(source).replace('\\', '/').replace('%', '%25').replace('?', '%3f').replace('#', '%23')
    origin = sqlite3.connect(uri + '?mode=ro', uri=True)
    try:
        size = origin.execute('PRAGMA page_size').fetchone()[0]

        def progress(_status, remaining, total):
            nonlocal done
            report((total - remaining - done) * size)
            done = total - remaining
        copy = sqlite3.connect(target)
        try:
            origin.backup(copy, pages=max(CHUNK // size, 1), progress=progress)
        finally:
            copy.close()
    finally:
        origin.close()


def _files_to_copy(source: str) -> list:
    """The files of a folder relative to it, without .git. [''] for a file."""
    if not os.path.isdir(source):
        return ['']
    files = []
    for folder, folders, names in os.walk(source):
        folders[:] = [f for f in folders if f != '.git']
        files += [os.path.relpath(os.path.join(folder, n), source) for n in names if n != '.git']
    return files


def copy_size(source: str) -> int:
    """Bytes copy_path() copies."""
    return sum(os.path.getsize(os.path.join(source, f) if f else source) for f in _files_to_copy(source))


def copy_path(source: str, target: str, progress=None):
    """
    Copies a file or a folder (without .git) to a target which does not exist. progress(text, done, total) may raise
    LoadCancelled. Nothing is left behind if it does not get to the end.
    """
    if os.path.exists(target):
        raise FileExistsError(f'{target} exists already')
    files = _files_to_copy(source)
    size = copy_size(source)
    copied = 0

    def report(number):
        nonlocal copied
        copied += number
        if progress is not None:
            progress(f'Copying {os.path.basename(source)} [MB]', round(copied / 1e6), round(size / 1e6))
    part = target + '.part'
    delete_copy(part)
    try:
        if os.path.isdir(source):
            os.makedirs(part)
        for file in files:
            a, b = (os.path.join(source, file), os.path.join(part, file)) if file else (source, part)
            os.makedirs(os.path.dirname(b), exist_ok=True)
            (_copy_sqlite if _is_sqlite(a) else _copy_plain)(a, b, report)
        os.rename(part, target)
    except BaseException:
        delete_copy(part)
        raise


def delete_copy(path: str):
    """Only for what was written by redvypr."""
    if os.path.isdir(path):
        shutil.rmtree(path, ignore_errors=True)
    elif os.path.exists(path):
        os.remove(path)


# --- adding ---
def add_library(redvypr_instance, path: str, copy: bool = False, progress=None) -> str:
    """Loads a library, or a copy of it in the project with the attachments of its items. Returns its path."""
    path = os.path.abspath(path)
    if any(os.path.normcase(os.path.abspath(p)) == os.path.normcase(path) for p in redvypr_instance.metadata_libraries):
        raise ValueError(f'{path} is loaded already')
    if not copy:
        redvypr_instance.load_metadata_library(path, progress=progress)
        return path
    target = target_of(redvypr_instance, path, project.LIBRARIES)
    storage = ms.read_library_storage(path, progress=progress)         # fails if it is no library
    copy_path(path, target, progress)
    redvypr_instance.load_metadata_library(target, progress=progress)
    _copy_attachments(redvypr_instance, storage, path, target, progress)
    return target


def _attachments_of(library: str) -> str:
    """Folder of the attachments of a library which is not loaded, as Redvypr.item_attachments_folder() finds it."""
    inventory = ms.inventory_id(library)
    found = ms.find_attachments_folder(library, inventory) if inventory else None
    inside = os.path.join(library, ms.ATTACHMENTS_FOLDER)
    return found or (inside if os.path.isdir(inside) else os.path.join(os.path.dirname(library), ms.ATTACHMENTS_FOLDER))


def _copy_attachments(redvypr_instance, storage: dict, source: str, target: str, progress=None):
    """The attachments of the items of a library to where redvypr_instance looks for them."""
    from redvypr.item_copy import _item_of
    base, target_base = _attachments_of(source), redvypr_instance.item_attachments_folder(library=target)
    for address, (kind, _entries) in ms.library_entries(storage).items():
        if kind != 'item':
            continue
        item = _item_of(storage, address)
        for attachment in item_attachments.attachments_of(item):
            a, b = (item_attachments.attachment_dir(x, item, attachment.attachment_uuid) for x in (base, target_base))
            if os.path.isdir(a) and not os.path.exists(b):
                os.makedirs(os.path.dirname(b), exist_ok=True)
                copy_path(a, b, progress)


def add_database(redvypr_instance, path: str, copy: bool = False, progress=None) -> DataSourceConfig:
    """A SQLite database as a data source to read from, or a copy of it in the project."""
    path = os.path.abspath(path)
    reader = open_datasource(DataSourceConfig(filepath=path))
    try:
        reader.datastreams()
    except sqlite3.DatabaseError as e:
        raise ValueError(f'{path} is no database of redvypr: {e}')
    finally:
        reader.close()
    if copy:
        target = target_of(redvypr_instance, path, project.DATA)
        copy_path(path, target, progress)
        path = target
    names = {d.name for d in redvypr_instance.datasources}
    for config in redvypr_instance.datasources:
        if config.dbtype == 'sqlite' and os.path.normcase(os.path.abspath(config.filepath)) == os.path.normcase(path):
            raise ValueError(f'{path} is there already as "{config.name}"')
    stem = name = os.path.splitext(os.path.basename(path))[0]
    number = 2
    while name in names:
        name, number = f'{stem} {number}', number + 1
    config = DataSourceConfig(name=name, filepath=path)
    redvypr_instance.add_datasource(config)
    return config


def add_map(path: str, device, config, redvypr_instance=None, copy: bool = False, progress=None):
    """
    A raster file or one with lines and points as a layer of a map (device and configuration of maps_of()), or a copy of it
    in the project.
    """
    from redvypr.devices.plot import map_raster
    from redvypr.devices.plot.map_plot import ConfigMapRaster
    from redvypr.devices.plot.map_vector import ConfigMapVector
    path = os.path.abspath(path)
    vector = os.path.splitext(path)[1].lower() in ('.geojson', '.json', '.shp', '.gpkg')
    if not vector and not map_raster.available():
        raise ValueError('Raster layers need the package rasterio: pip install redvypr[map]')
    if copy:
        target = target_of(redvypr_instance, path, project.MAPS)
        copy_path(path, target, progress)
        for beside, ending, of_stem in files_beside(path):
            beside_target = (os.path.splitext(target)[0] if of_stem else target) + ending
            if not os.path.exists(beside_target):
                copy_path(beside, beside_target, progress)
        path = target
    layer = (ConfigMapVector if vector else ConfigMapRaster)(filename=path, name=os.path.splitext(os.path.basename(path))[0])
    config.add_layer(layer)
    config_changed(device)
    return layer
