"""
"Collect files": copies everything a project uses from outside of its folder into it, so the folder is complete, e.g.
for the archive or another computer. The originals stay where they are. Without a gui, the window is
redvypr.widgets.redvypr_collect_widget.

    plan = make_plan(redvypr)
    for entry in plan:
        print(entry.name, entry.path, entry.size, entry.note)
    collect(redvypr, [e for e in plan if e.possible])
"""
import dataclasses
import logging
import os
import shutil
import typing

import pydantic

from redvypr import item_attachments, item_git, item_types, project, project_files
from redvypr import metadata_sources as ms
from redvypr.item_copy import _item_of
from redvypr.project_files import DATA, LIBRARY, MAP, OTHER

logger = logging.getLogger('redvypr.project_collect')

FILE, LIBRARY_FILE, ATTACHMENTS, OUTPUT, STAYS = 'file', 'library', 'attachments', 'output', 'stays'


@dataclasses.dataclass
class CollectEntry:
    what: str                       # FILE, LIBRARY_FILE, ATTACHMENTS, OUTPUT (a writer) or STAYS (cannot be copied)
    kind: str                       # as in project_files.KINDS
    name: str
    path: str
    folder: str = ''                # within the project
    used_by: list = dataclasses.field(default_factory=list)
    size: int = 0                   # bytes to copy
    note: str = ''
    possible: bool = True
    more: list = dataclasses.field(default_factory=list)        # files which belong to it
    attachments: list = dataclasses.field(default_factory=list)     # [(folder of an attachment, its path in the new one)]
    library: str = ''               # ATTACHMENTS: of this library, '': the folder set in the configuration


@dataclasses.dataclass
class Collected:
    copies: list                    # new files and folders
    size: int
    restart: list                   # names of running devices, which still use the old paths


def _is_folder(path: str) -> bool:
    """Also of a path which does not exist."""
    return os.path.isdir(path) or not (os.path.exists(path) or os.path.splitext(path)[1])


def _key(path: str) -> str:
    return os.path.normcase(os.path.abspath(path))


def _files_beside(path: str) -> list:
    """The files which belong to a raster."""
    stem = os.path.splitext(path)[0]
    found = [p + ending for ending in project_files.SIDECARS for p in (path, stem)]
    return [p for p in dict.fromkeys(found) if os.path.isfile(p)]


def _items(redvypr, library: str) -> list:
    storage = redvypr._copy_metadata()
    return [_item_of(storage, a) for a, (kind, _e) in ms.library_entries(storage).items()
            if kind == 'item' and redvypr.library_of(a) == library]


def _attachments(redvypr, items: list) -> list:
    """[(folder, path in a folder of attachments)] of the attachments of items which are outside of the project."""
    out = []
    for item in items:
        for attachment in item_attachments.attachments_of(item):
            base = redvypr.item_attachments_folder(item)
            path = item_attachments.attachment_dir(base, item, attachment.attachment_uuid)
            if os.path.isdir(path) and project_files.is_outside(redvypr, path):
                out.append((path, os.path.relpath(path, base)))
    return out


def _type_files(redvypr, items: list) -> list:
    """The files with the definitions of the item types, as far as they are in no library and outside of the project."""
    libraries = [os.path.abspath(p) for p in redvypr.metadata_libraries]
    found = (item_types.TYPE_SOURCES.get(t) for t in sorted({i.itemtype for i in items}) if t in item_types.DATA_TYPES)
    return [p for p in dict.fromkeys(os.path.abspath(f) for f in found if f) if os.path.isfile(p)
            and project_files.is_outside(redvypr, p) and not any(project.inside(p, lib) for lib in libraries)]


def _library_entry(redvypr, path: str) -> CollectEntry:
    entry = CollectEntry(LIBRARY_FILE, LIBRARY, redvypr.library_label(path), path,
                         project.DATA if ms.is_sqlite_library(path) else project.LIBRARIES)
    items = _items(redvypr, path)
    entry.more = _type_files(redvypr, items)
    notes = []
    if not redvypr.item_attachments_path:
        # the ones in the folder of the library are copied with it
        entry.attachments = [a for a in _attachments(redvypr, items) if project.inside(a[0], os.path.abspath(path)) is None]
        if entry.attachments:
            n = len(entry.attachments)
            notes.append(f'with {n} attachment{"s" if n > 1 else ""}')
    if item_git.find_repo(path):
        notes.append('the copy is not connected to its git repository')
    unsaved = len(redvypr.library_unsaved_of(path))
    if unsaved:
        entry.possible = False
        notes = [f'changes not saved: {unsaved}, save the library first']
    entry.note = ', '.join(notes)
    return entry


def make_plan(redvypr, progress=None) -> typing.List[CollectEntry]:
    """
    Everything which is used and not in the folder of the project, with the sizes. Files used several times are there
    once. Entries which are not possible say why in their note. progress(text, done, total) may raise LoadCancelled.
    """
    if redvypr.project is None:
        raise ValueError('No project is open')
    plan, files = [], {}

    def outside(path):
        return bool(path) and project_files.is_outside(redvypr, path)

    for path in redvypr.metadata_libraries:
        if outside(path):
            plan.append(_library_entry(redvypr, path))
            if ms.is_sqlite_library(path):      # can also be the file of a writer or a data source
                files[_key(path)] = plan[-1]
        elif not redvypr.item_attachments_path:
            found = _attachments(redvypr, _items(redvypr, path))
            if found:
                label = redvypr.library_label(path)
                plan.append(CollectEntry(ATTACHMENTS, LIBRARY, f'Attachments of {label}', os.path.commonpath([a for a, _r in found]),
                                         project.LIBRARIES, [label], attachments=found, library=path))
    if redvypr.item_attachments_path and outside(redvypr.item_attachments_path):
        found = _attachments(redvypr, [i for p in redvypr.metadata_libraries for i in _items(redvypr, p)])
        plan.append(CollectEntry(ATTACHMENTS, LIBRARY, 'Attachments', os.path.abspath(redvypr.item_attachments_path),
                                 project.LIBRARIES, ['all libraries'], note=f'files of the items: {len(found)}',
                                 attachments=found))
    for path in redvypr.libraries_not_loaded:
        if outside(path):
            plan.append(CollectEntry(STAYS, LIBRARY, os.path.basename(path), path, possible=False, note='could not be loaded'))

    def add(kind, name, path, used_by, folder):
        entry = files.get(_key(path))
        if entry is None:
            entry = files[_key(path)] = CollectEntry(FILE, kind, name, os.path.abspath(path), folder)
            plan.append(entry)
            if not os.path.exists(path):
                entry.what, entry.possible, entry.note = STAYS, False, 'missing'
            elif kind == MAP:
                entry.more = _files_beside(path)
        if used_by not in entry.used_by:
            entry.used_by.append(used_by)

    for found in project_files.list_files(redvypr):
        if found.kind in (project_files.CONFIGURATION, LIBRARY):
            continue
        if not found.path:
            plan.append(CollectEntry(STAYS, found.kind, found.name, found.place, used_by=[found.used_by], possible=False,
                                     note='stays on the server'))
        elif not outside(found.path):
            continue
        elif found.output and _key(found.path) in files and files[_key(found.path)].what == LIBRARY_FILE:
            files[_key(found.path)].used_by.append(found.used_by)       # the writer continues the copy
        elif found.output:
            entry = files.setdefault(('output', _key(found.path)), CollectEntry(
                OUTPUT, found.kind, found.name, found.path, found.folder, note='new data go into the project, files there stay'))
            if not entry.used_by:
                plan.append(entry)
            entry.used_by.append(found.used_by)
        else:
            add(found.kind, os.path.basename(found.path), found.path, found.used_by, found.folder or OTHER.lower())
    from redvypr.measurement_data import files_of_writer
    for devicedict in redvypr.devices:
        device = devicedict['device']
        running = f'is being written, stop {device.name} first' if device.thread_running() else ''
        for model, name, _folder, _default in project.marked_fields(device.custom_config, project.PROJECT_FOLDER):
            entry = files.get(('output', _key(getattr(model, name) or '')))
            if entry is not None and running:
                entry.possible, entry.note = False, running
        # what the SQLite writers have recorded
        database = getattr(device.custom_config, 'database', None)
        if getattr(database, 'dbtype', None) == 'sqlite' and hasattr(database, 'file_format'):
            for path in files_of_writer(database):
                if outside(path) and os.path.isfile(path):
                    add(DATA, os.path.basename(path), path, f'{device.name} has recorded it', project.DATA)
                    if running:
                        files[_key(path)].possible, files[_key(path)].note = False, running
    package = os.path.dirname(os.path.abspath(project.__file__))
    for path in redvypr.device_paths:
        path = os.path.abspath(path)
        if outside(path) and project.inside(path, package) is None:
            plan.append(CollectEntry(STAYS, OTHER, os.path.basename(path), path, used_by=['device modules'], possible=False,
                                     note='a folder with programs is not copied'))
    for number, entry in enumerate(plan):
        if progress is not None:
            progress('Looking for the sizes', number, len(plan))
        if entry.what in (FILE, LIBRARY_FILE, ATTACHMENTS):
            paths = [] if entry.what == ATTACHMENTS else [entry.path, *entry.more]
            entry.size = sum(project_files.copy_size(p) for p in paths + [a for a, _r in entry.attachments])
    return plan


def free_space(redvypr) -> int:
    return shutil.disk_usage(redvypr.project.folder).free


class _Copies:
    """Makes the copies. What was made here can be deleted again."""

    def __init__(self, folder: str, total: int, progress=None):
        self.folder, self.total, self.progress = folder, total, progress
        self.made, self.copied, self.size = [], [], 0       # made: also new folders

    def target(self, folder: str, name: str) -> str:
        """A path in the project which does not exist, name with a number if necessary."""
        parent = os.path.join(self.folder, folder)
        self.folders(parent)
        stem, extension = os.path.splitext(name)
        path, number = os.path.join(parent, name), 2
        while os.path.exists(path):
            path, number = os.path.join(parent, f'{stem}_{number}{extension}'), number + 1
        return path

    def folders(self, path: str):
        """Makes a folder and the ones above it."""
        if not os.path.isdir(path):
            self.folders(os.path.dirname(path))
            os.mkdir(path)
            self.made.append(path)

    def copy(self, source: str, target: str):
        def report(text, done, total):
            self.progress(f'{text.split(" [")[0]} [MB]', round(self.size / 1e6) + done, max(round(self.total / 1e6), done))
        self.folders(os.path.dirname(target))
        size = project_files.copy_size(source)
        project_files.copy_path(source, target, report if self.progress is not None else None)
        self.made.append(target)
        self.copied.append(target)
        self.size += size

    def undo(self):
        for path in reversed(self.made):
            project_files.delete_copy(path)


def _attachments_target(copies: _Copies, library: str) -> str:
    """Folder in the project for the attachments of a library which is in the project."""
    inventory = ms.inventory_id(library)
    if inventory:
        found = ms.find_attachments_folder(library, inventory)
        if found and project.inside(found, copies.folder):
            return found
    inside = os.path.join(library, ms.ATTACHMENTS_FOLDER)
    if os.path.isdir(inside):
        return inside
    beside = os.path.dirname(os.path.abspath(library))          # they are searched near their library
    folder = os.path.join(beside, ms.ATTACHMENTS_FOLDER)
    if inventory:           # only found with its id, and the folder of the project can have another one
        if os.path.exists(folder):
            folder = copies.target(beside, os.path.splitext(os.path.basename(library))[0] + '_attachments')
        copies.folders(folder)
        ms.create_attachments_folder(folder, inventory)
    return folder


def _copy_attachments(copies: _Copies, attachments: list, base: str):
    for source, relative in attachments:
        target = os.path.join(base, relative)
        if not os.path.exists(target):
            copies.copy(source, target)


def _repoint(value, paths: dict) -> tuple:
    """(value, True if it changed): a configuration in which absolute paths are replaced, paths: {_key(old): new}."""
    if type(value) is str:
        new = paths.get(_key(value)) if value and len(value) < 1000 and os.path.isabs(value) else None
        return (value, False) if new is None else (new, True)
    changed = False
    if isinstance(value, pydantic.BaseModel):
        for name in type(value).model_fields:
            new, different = _repoint(getattr(value, name, None), paths)
            if different:
                changed = True
                if new is not getattr(value, name):
                    setattr(value, name, new)
    elif isinstance(value, (list, dict)):       # changed in place, the window of the device can have it as well
        for key, entry in list(enumerate(value) if isinstance(value, list) else value.items()):
            new, different = _repoint(entry, paths)
            if different:
                changed, value[key] = True, new
    elif type(value) is tuple:
        entries = [_repoint(entry, paths) for entry in value]
        changed = any(different for _new, different in entries)
        value = tuple(new for new, _different in entries) if changed else value
    return value, changed


def _output_target(copies: _Copies, entry: CollectEntry, outputs) -> str:
    """New path of a writer. Writers with folders of their own keep them apart."""
    folder = os.path.join(copies.folder, entry.folder)
    name = os.path.basename(os.path.normpath(entry.path))
    if _is_folder(entry.path):
        if name.lower() == entry.folder.lower():
            return folder
        extension = ''
    else:
        name, extension = os.path.splitext(name)
    path, number = os.path.join(folder, name + extension), 2
    while _key(path) in map(_key, outputs):
        path, number = os.path.join(folder, f'{name}_{number}{extension}'), number + 1
    return path


def collect(redvypr, entries: typing.Iterable[CollectEntry], progress=None) -> Collected:
    """
    Copies the entries of a plan into the project and uses the copies from then on. First everything is copied, if that
    fails or is cancelled the copies are deleted and nothing has changed. The configuration is not saved here.
    """
    entries = list(entries)
    for entry in entries:
        if not entry.possible:
            raise ValueError(f'{entry.name}: {entry.note}')
        if entry.what == LIBRARY_FILE and redvypr.library_unsaved_of(entry.path):
            raise ValueError(f'The changes of {entry.name} are not saved')
    total = sum(e.size for e in entries)
    if total > free_space(redvypr):
        raise OSError(f'{project_files.size_text(total)} are needed, there are only '
                      f'{project_files.size_text(free_space(redvypr))} free')
    copies = _Copies(redvypr.project.folder, total, progress)
    paths, outputs, libraries, attachments_path = {}, {}, [], None
    try:
        for entry in entries:
            if entry.what == ATTACHMENTS:
                if entry.library:
                    base = _attachments_target(copies, entry.library)
                else:
                    base = attachments_path = os.path.join(copies.folder, *project.ATTACHMENTS.split('/'))
                    copies.folders(base)
                _copy_attachments(copies, entry.attachments, base)
            elif entry.what == OUTPUT:
                new = _output_target(copies, entry, outputs.values())
                copies.folders(new if _is_folder(entry.path) else os.path.dirname(new))
                outputs[_key(entry.path)] = new
            else:
                target = copies.target(entry.folder, os.path.basename(os.path.normpath(entry.path)))
                copies.copy(entry.path, target)
                paths[_key(entry.path)] = target
                if entry.what == LIBRARY_FILE:
                    if ms.is_sqlite_library(target):
                        outputs[_key(entry.path)] = target
                    libraries.append((entry.path, target))
                    for path in entry.more:         # definitions of item types are found beside the library
                        copies.copy(path, copies.target(entry.folder, os.path.basename(path)))
                    _copy_attachments(copies, entry.attachments, _attachments_target(copies, target)
                                      if entry.attachments else '')
                else:
                    stem, new_stem = os.path.splitext(entry.path)[0], os.path.splitext(target)[0]
                    for path in entry.more:         # depth.tif.ovr and depth.tfw
                        new = target + path[len(entry.path):] if path.startswith(entry.path) else new_stem + path[len(stem):]
                        if not os.path.exists(new):
                            copies.copy(path, new)
    except BaseException:
        copies.undo()
        raise
    return Collected(copies.copied, copies.size, _use(redvypr, paths, outputs, libraries, attachments_path))


def _use(redvypr, paths: dict, outputs: dict, libraries: list, attachments_path) -> list:
    """The copies instead of the originals. Returns the names of the running devices which had them."""
    for old, new in libraries:
        redvypr.move_metadata_library(old, new)
    if attachments_path:
        redvypr.item_attachments_path = attachments_path
    for config in redvypr.datasources:
        new = paths.get(_key(config.filepath)) if config.dbtype == 'sqlite' and config.filepath else None
        if new:
            redvypr.add_datasource(config.model_copy(update={'filepath': new}))
    restart = []
    for devicedict in redvypr.devices:
        device = devicedict['device']
        written = [(model, name, getattr(model, name)) for model, name, _f, _d
                   in project.marked_fields(device.custom_config, project.PROJECT_FOLDER)]
        changed = _repoint(device.custom_config, paths)[1]
        for model, name, old in written:        # where a writer writes is an entry of its own
            new = outputs.get(_key(old)) if isinstance(old, str) and old else None
            setattr(model, name, new or old)
            changed = changed or new is not None
        if changed:
            project_files.config_changed(device)
            if device.thread_running():
                restart.append(device.name)
    redvypr.metadata_changed_signal.emit()          # the windows show the libraries with their paths
    return restart
