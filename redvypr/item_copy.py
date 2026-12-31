"""
Copying and moving items between item libraries.

copy_to() exports items into a library that is *not* loaded (a new or existing folder, YAML or
SQLite library), move_to_library() moves them into another loaded library. Both take the
calibrations of the items and the item type definitions along; the attached files and the
items mounted on them are optional. Copying into a loaded library is not offered, as the
entries would be in two libraries then.
"""
import copy
import dataclasses
import os
import shutil
import typing

import redvypr.item_attachments as ia
import redvypr.item_types as ritem_types
import redvypr.items as ritems
import redvypr.metadata_sources as ms


@dataclasses.dataclass
class CopyResult:
    items: int = 0
    calibrations: int = 0
    types: int = 0
    files: int = 0                  # attachments
    notes: list = dataclasses.field(default_factory=list)   # things the user should know

    def text(self) -> str:
        text = f'{self.items} items, {self.calibrations} calibrations, {self.types} item types, ' \
               f'{self.files} attached files'
        return text + ''.join(f'; {n}' for n in self.notes)


def _same_path(a, b) -> bool:
    return os.path.normcase(os.path.abspath(str(a))) == os.path.normcase(os.path.abspath(str(b)))


def _item_of(storage: dict, address: str):
    """The item of an address as it is now (ended values left out)."""
    itemtype, item_id = ritems.parse_item_address(address)
    values = {e['key']: e['value'] for e in storage.get(address, []) if isinstance(e, dict) and 'key' in e}
    values.update(itemtype=itemtype, id=item_id)
    return ritems.get_item_type(itemtype).model_construct(**values)


def with_mounted(redvypr_instance, refs: typing.Iterable[str]) -> list:
    """The references and those of the items mounted on them (and on these)."""
    items = redvypr_instance.list_items()
    out = list(dict.fromkeys(refs))
    for ref in out:     # grows while iterating
        out.extend(i.ref for i in items if i.parent == ref and i.ref not in out)
    return out


def collect(redvypr_instance, refs: typing.Iterable[str], storage: dict) -> dict:
    """
    {'item': [addresses], 'calibration': [...], 'itemtype': [...]} belonging to the items:
    their calibrations and the definitions of their types (with the base types).
    """
    from redvypr.devices.sensors.calibration import item_calibration as ic
    entries = ms.library_entries(storage)
    items, itemtypes, keys = [], [], set()
    for ref in refs:
        itemtype, item_id = ritems.parse_ref(ref)
        address = ritems.item_address(itemtype, item_id)
        if address not in entries:
            raise ValueError(f'{ref} is not in the metadata')
        items.append(address)
        keys.add((itemtype, item_id))
    definitions = {ritem_types.parse_itemtype_address(a): a for a, (kind, _e) in entries.items()
                   if kind == 'itemtype'}
    for itemtype in dict.fromkeys(k[0] for k in keys):
        name, seen = itemtype, set()
        while name in definitions and name not in seen:
            seen.add(name)
            itemtypes.append(definitions[name])
            base = [e['value'] for e in storage[definitions[name]] if e.get('key') == 'base']
            name = base[-1] if base else None
    calibrations = []
    all_calibrations = ic.calibration_entries(storage)
    for address in items:
        item = _item_of(storage, address)
        sn = ic.item_sn(item)
        calibrations += [c.address for c in all_calibrations
                         if getattr(c.calibration, 'sn', None) == sn
                         and ic.calibration_fits_type(c.calibration, item.itemtype)]
    return {'item': items, 'calibration': list(dict.fromkeys(calibrations)),
            'itemtype': list(dict.fromkeys(itemtypes))}


def check_target(redvypr_instance, target: str):
    """Raises ValueError if target cannot take a copy (loaded library, or something else)."""
    target = str(target)
    if any(_same_path(target, p) for p in redvypr_instance.metadata_libraries):
        raise ValueError(f'{target} is loaded: the items would be in two libraries. '
                         'Use "Move to library" or choose another target.')
    if os.path.isdir(target):
        if os.listdir(target) and not os.path.exists(os.path.join(target, ms.LIBRARY_MARKER)):
            raise ValueError(f'{target} is not empty and no library folder')
    elif os.path.isfile(target):
        if not ms.is_sqlite_library(target):
            with open(target, 'r', encoding='utf-8') as f:
                if f.readline().rstrip('\r\n') != ms.LIBRARY_HEADER:
                    raise ValueError(f'{target} is no item library, it is not overwritten')
    elif os.path.splitext(target)[1].lower() not in ('', '.yaml', '.yml', '.sqlite', '.sqlite3', '.db'):
        raise ValueError(f'{target}: a folder, .yaml or .sqlite is expected')


def _target_attachments(target: str) -> str:
    """Folder of the attachments of a library that is not loaded."""
    if ms.is_directory_library(target):
        inventory = ms.inventory_id(target)
        if inventory:
            found = ms.find_attachments_folder(target, inventory)
            if found:
                return found
        return os.path.join(target, ms.ATTACHMENTS_FOLDER)
    return os.path.join(os.path.dirname(os.path.abspath(target)), ms.ATTACHMENTS_FOLDER)


def _copy_files(redvypr_instance, address: str, storage: dict, target_base: str, result: CopyResult) -> list:
    """Copies the attached files of an item; returns the source folders."""
    item = _item_of(storage, address)
    base = redvypr_instance.item_attachments_folder(item)
    folders = []
    for att in ia.attachments_of(item):
        source = ia.attachment_dir(base, item, att.attachment_uuid)
        if not os.path.isfile(ia.attachment_path(base, item, att)):
            result.notes.append(f'{item.ref}: file {att.file_name} is missing')
            continue
        destination = ia.attachment_dir(target_base, item, att.attachment_uuid)
        if not _same_path(source, destination):
            shutil.copytree(source, destination, dirs_exist_ok=True)
            folders.append(source)
            result.files += 1
    return folders


def copy_to(redvypr_instance, refs: typing.Iterable[str], target: str, attachments: bool = True,
            mounted: bool = False, addresses: typing.Optional[dict] = None, progress=None) -> CopyResult:
    """
    Writes the items into the library target, which is not loaded; entries already there with
    the same address are replaced, others stay. addresses: {kind: [...]} instead of refs
    (copy_library_to()). Without attachments the items are written without their file list.
    """
    target = str(target)
    check_target(redvypr_instance, target)
    storage = redvypr_instance._copy_metadata()
    if addresses is None:
        refs = with_mounted(redvypr_instance, refs) if mounted else list(refs)
        addresses = collect(redvypr_instance, refs, storage)
    result = CopyResult(items=len(addresses['item']), calibrations=len(addresses['calibration']),
                        types=len(addresses['itemtype']))
    content = ms.read_library_storage(target) if os.path.exists(target) else {}
    for kind in ms.LIBRARY_KINDS:
        for address in addresses[kind]:
            content[address] = copy.deepcopy(storage[address])
    if attachments:
        base = _target_attachments(target)
        for address in addresses['item']:
            _copy_files(redvypr_instance, address, storage, base, result)
    else:
        for address in addresses['item']:
            content[address] = [e for e in content[address] if e.get('key') != 'attachments']
    if os.path.splitext(target)[1] == '':
        os.makedirs(target, exist_ok=True)
    ms.save_metadata_library(target, content, progress=progress)
    return result


def library_addresses(redvypr_instance, library: str) -> dict:
    """{kind: [addresses]} saved into a loaded library."""
    entries = ms.library_entries(redvypr_instance._copy_metadata())
    out = {kind: [] for kind in ms.LIBRARY_KINDS}
    for address, path in redvypr_instance.entry_libraries().items():
        if path == library and address in entries:
            out[entries[address][0]].append(address)
    return out


def copy_library_to(redvypr_instance, library: str, target: str, attachments: bool = True,
                    progress=None) -> CopyResult:
    """copy_to() with all entries of a loaded library."""
    return copy_to(redvypr_instance, [], target, attachments=attachments, progress=progress,
                   addresses=library_addresses(redvypr_instance, library))


def move_to_library(redvypr_instance, refs: typing.Iterable[str], library: str, attachments: bool = True,
                    mounted: bool = False, progress=None) -> CopyResult:
    """
    Moves the items with their calibrations into another loaded library and saves the
    libraries. An item type definition moves along if no item of the type stays behind, else
    it stays where it is. attachments False: the files stay in their folder (the list of the
    item remains, it has to find them there).
    """
    if library not in redvypr_instance.metadata_libraries:
        raise ValueError(f'{library} is not loaded')
    duplicates = redvypr_instance.library_duplicates()
    storage = redvypr_instance._copy_metadata()
    refs = with_mounted(redvypr_instance, refs) if mounted else list(refs)
    found = collect(redvypr_instance, refs, storage)
    both = [a for a in found['item'] + found['calibration'] if a in duplicates]
    if both:
        raise ValueError(f'{len(both)} of these entries are in several libraries, remove the copies first')
    owners = redvypr_instance.entry_libraries()
    moving = [a for a in found['item'] + found['calibration'] if owners.get(a) != library]
    result = CopyResult(items=sum(a in found['item'] for a in moving),
                        calibrations=sum(a in found['calibration'] for a in moving))
    if not moving:
        result.notes.append('all of them are in this library already')
        return result
    staying = {ritems.parse_item_address(a)[0] for a, (kind, _e) in ms.library_entries(storage).items()
               if kind == 'item' and a not in moving and owners.get(a) != library}
    for address in found['itemtype']:
        name = ritem_types.parse_itemtype_address(address)
        if owners.get(address) == library:
            continue
        if name in staying:
            result.notes.append(f'the item type {name} stays in {redvypr_instance.library_label(owners[address])}')
        else:
            moving.append(address)
            result.types += 1
    # files first: the old ones are removed only after the libraries are saved
    old_folders = []
    if attachments:
        base = redvypr_instance.item_attachments_folder(library=library)
        problem = redvypr_instance.item_attachments_problem(library=library)
        for address in moving:
            if ritems.parse_item_address(address) and ia.attachments_of(_item_of(storage, address)):
                if problem:
                    raise ValueError(problem)
                before = result.files
                old_folders += _copy_files(redvypr_instance, address, storage, base, result)
                if result.files == before and ms.inventory_id(library) is None and \
                        not any('the attached files stay' in n for n in result.notes):
                    result.notes.append(f'the attached files stay in {base} (the target names no inventory)')
    redvypr_instance.set_entries_library(moving, library)
    redvypr_instance.save_metadata_libraries(progress=progress)
    for old in {owners[a] for a in moving if a in owners}:
        if ms.is_sqlite_library(old):       # saving replaces items only, calibrations would stay
            ms.remove_sqlite_addresses(old, [a for a in moving if owners.get(a) == old])
    for folder in old_folders:
        shutil.rmtree(folder, ignore_errors=True)
    return result
