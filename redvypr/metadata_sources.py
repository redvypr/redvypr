"""
Metadata from several sources (design note doc/source/design_items.rst,
section "Metadata from several sources").

Sources are metadata storages ``{address: [entries]}``: the running redvypr
instance, item library files and databases (the metadata known when their
data were written). :func:`merge_storages` joins them into one storage:

* equal entries (same address, key, context and value, overlapping time) are
  joined; their sources are kept as a list in the constraint ``source``;
* entries with another value overlapping in time are a conflict: the entry of
  the stronger kind of source wins for the overlap (precedence per kind, one
  order for items and one for other metadata), the conflict is reported;
* within the same kind the entry with the later ``valid_from`` wins (like the
  merge rules of the storage: a later value ends an earlier one), without a
  conflict.

The constraint ``source`` (e.g. ``library:items.yaml``, ``db:nov.sqlite``) is
not part of the context (``redvypr.metadata.NON_CONTEXT_KEYS``). Its kind is
the part before the colon; entries without ``source`` of the instance are of
kind ``instance``. Entries of a database are always of kind ``db``, also if
they were written from a library (the original source is kept in the text).
"""

import copy
import datetime
import hashlib
import json
import logging
import os
import re
import typing

import yaml

import redvypr.metadata as redvypr_metadata
import redvypr.items as redvypr_items

logger = logging.getLogger('redvypr.metadata_sources')

KINDS = ('library', 'instance', 'device', 'db')
# Strongest first
PRECEDENCE_ITEMS = ('library', 'instance', 'device', 'db')
PRECEDENCE_OTHER = ('device', 'instance', 'library', 'db')

_INF = datetime.datetime.max.replace(tzinfo=datetime.timezone.utc)
_NINF = datetime.datetime.min.replace(tzinfo=datetime.timezone.utc)


def source_kind(source) -> str:
    """Kind of a source text ('library:items.yaml' -> 'library'), of the first one of a list."""
    if isinstance(source, (list, tuple)):
        source = source[0] if source else None
    if not source:
        return 'instance'
    kind = str(source).split(':', 1)[0]
    return kind if kind in KINDS else 'instance'


def sources_of(constraints) -> list:
    s = (constraints or {}).get('source')
    if s is None:
        return []
    return list(s) if isinstance(s, (list, tuple)) else [s]


def _set_sources(constraints, sources):
    sources = list(dict.fromkeys(s for s in sources if s))
    if not sources:
        constraints.pop('source', None)
    elif len(sources) == 1:
        constraints['source'] = sources[0]
    else:
        constraints['source'] = sources


def tag_storage(storage: dict, source: str, force: bool = False) -> dict:
    """
    Copy of a storage whose entries carry the source. force: also entries that
    have a source already (the old one is kept in the text: 'db:x (library:y)').
    """
    out = {}
    for addr, entries in (storage or {}).items():
        if not isinstance(entries, list):
            continue
        new = []
        for e in entries:
            if not isinstance(e, dict) or 'key' not in e:
                continue
            e = copy.deepcopy(e)
            c = e.setdefault('constraints', {}) or {}
            e['constraints'] = c
            old = sources_of(c)
            if not old:
                c['source'] = source
            elif force:
                c['source'] = f"{source} ({', '.join(map(str, old))})"
            new.append(e)
        if new:
            out[addr] = new
    return out


def _interval(c):
    f = redvypr_metadata.to_datetime(c.get('valid_from')) or _NINF
    u = redvypr_metadata.to_datetime(c.get('valid_until')) or _INF
    return f, u


def _subtract(pieces, f, u):
    """Intervals of pieces without [f, u)."""
    out = []
    for a, b in pieces:
        if b <= f or a >= u:
            out.append((a, b))
            continue
        if a < f:
            out.append((a, f))
        if b > u:
            out.append((u, b))
    return out


def _iso(t):
    return None if t in (_INF, _NINF) else t.isoformat()


def merge_storages(sources: typing.Iterable[typing.Tuple[str, dict]],
                   precedence_items: typing.Sequence[str] = PRECEDENCE_ITEMS,
                   precedence_other: typing.Sequence[str] = PRECEDENCE_OTHER):
    """
    Joins tagged storages (see tag_storage()) into one storage.

    Parameters
    ----------
    sources : iterable of (name, storage)
        name is used in the conflict report only; the entries carry their source.
    precedence_items, precedence_other : kinds of sources, strongest first, for
        item addresses and for all other addresses.

    Returns
    -------
    (storage, conflicts) : the merged storage and a list of conflicts
        {address, key, context, valid_from, valid_until, winner: (source, value),
        loser: (source, value)}.
    """
    groups = {}
    order = []
    for _name, storage in sources:
        for addr, entries in (storage or {}).items():
            for e in entries or []:
                c = e.get('constraints') or {}
                ctx = json.dumps(redvypr_metadata.get_context(c), sort_keys=True, default=str)
                gk = (addr, e['key'], ctx)
                if gk not in groups:
                    groups[gk] = []
                    order.append(gk)
                groups[gk].append(e)

    merged = {}
    conflicts = []
    for gk in order:
        addr, key, _ctx = gk
        prec = precedence_items if redvypr_items.parse_item_address(addr) else precedence_other

        def rank(e):
            kind = source_kind(sources_of(e.get('constraints')))
            return prec.index(kind) if kind in prec else len(prec)

        def sort_key(e):
            # stronger kind first; within a kind the later valid_from first (it wins)
            f = _interval(e.get('constraints') or {})[0]
            return (rank(e), 1 if f == _NINF else 0, -(f - _NINF).total_seconds() if f != _NINF else 0)

        entries = sorted(groups[gk], key=sort_key)
        accepted = []   # [from, until, value, sources, rank, template entry]
        for e in entries:
            c = e.get('constraints') or {}
            f, u = _interval(c)
            r = rank(e)
            srcs = sources_of(c)
            pieces = [(f, u)]
            for a in accepted:
                af, au = a[0], a[1]
                if au <= f or af >= u:
                    continue
                of, ou = max(af, f), min(au, u)
                if a[2] == e['value']:
                    a[3].extend(s for s in srcs if s not in a[3])
                elif a[4] != r:
                    # still a conflict only for the part not yet resolved
                    for pf, pu in pieces:
                        cf, cu = max(pf, of), min(pu, ou)
                        if cf < cu:
                            conflicts.append({'address': addr, 'key': key,
                                              'context': redvypr_metadata.get_context(c),
                                              'valid_from': _iso(cf), 'valid_until': _iso(cu),
                                              'winner': (a[3][0] if a[3] else None, a[2]),
                                              'loser': (srcs[0] if srcs else None, e['value'])})
                pieces = _subtract(pieces, of, ou)
                if not pieces:
                    break
            for pf, pu in pieces:
                accepted.append([pf, pu, e['value'], list(srcs), r, e])

        out = merged.setdefault(addr, [])
        for pf, pu, value, srcs, _r, tmpl in sorted(accepted, key=lambda a: a[0]):
            e = copy.deepcopy(tmpl)
            c = e.setdefault('constraints', {}) or {}
            e['constraints'] = c
            e['value'] = value
            if pf == _NINF:
                c.pop('valid_from', None)
            else:
                c['valid_from'] = pf.isoformat()
            if pu == _INF:
                c.pop('valid_until', None)
            else:
                c['valid_until'] = pu.isoformat()
            _set_sources(c, srcs)
            out.append(e)
    return merged, conflicts


# --- item library files ---------------------------------------------------------------
#
# A library file holds items (all entries of item addresses) and calibrations (the entries
# with the key 'calibration', e.g. of the sensor manager at '@i:calibration ...'). Several
# files can be loaded (e.g. inventory_norlog.yaml, calibrations.yaml); an address belongs to
# the file it was loaded from (source 'library:<file name>'), see assign_library_entries().

LIBRARY_KINDS = ('item', 'itemtype', 'calibration')
# Section of each kind in a YAML library file
LIBRARY_SECTIONS = {'item': 'items', 'itemtype': 'item_types', 'calibration': 'calibrations'}


def library_entries(storage: dict) -> dict:
    """
    {address: (kind, entries)} of the library entries of a storage: items, item type
    definitions (redvypr.item_types) and calibrations.
    """
    import redvypr.item_types as ritem_types
    out = {}
    for addr, entries in (storage or {}).items():
        if not isinstance(entries, list):
            continue
        entries = [e for e in entries if isinstance(e, dict) and 'key' in e]
        if redvypr_items.parse_item_address(addr):
            if entries:
                out[addr] = ('item', entries)
            continue
        if ritem_types.parse_itemtype_address(addr):
            if entries:
                out[addr] = ('itemtype', entries)
            continue
        cal = [e for e in entries if e['key'] == 'calibration']
        if cal:
            out[addr] = ('calibration', cal)
    return out


def library_owner(entries) -> typing.Optional[str]:
    """File name of the library the entries were loaded from ('library:<name>'), else None."""
    for e in entries or []:
        for s in sources_of(e.get('constraints')):
            s = str(s)
            if s.startswith('library:'):
                return s[len('library:'):].split(' (', 1)[0]
    return None


# File of the new entries of a kind if no library holds that kind yet (next to the first library)
DEFAULT_LIBRARY_FILES = {'calibration': 'calibrations.yaml'}


def assign_library_entries(storage: dict, libraries: typing.List[str],
                           defaults: typing.Optional[typing.Dict[str, str]] = None,
                           names: typing.Optional[typing.Dict[str, str]] = None,
                           targets: typing.Optional[typing.Dict[str, str]] = None) -> dict:
    """
    {library path: [addresses]}: where every library address of a storage is saved. An
    address goes back to the file it was loaded from, else to targets[address] (chosen for
    a new entry or saved there before). Other new ones go

    - items: to the library with items of the same type, else to the one defining the type,
    - calibrations: to the library of their sensor (if it is a directory), else to the one with
      calibrations of the same sensor model,

    else to the first library holding entries of their kind, else to the file
    defaults[kind] (e.g. calibrations.yaml), else to the first library. Addresses of a
    library file not in the list are left out. names: library_names(libraries). A library made
    for certain item types (library_itemtypes()) gets new entries of these only; an entry no
    library takes is left out.
    """
    import redvypr.item_types as ritem_types
    libraries = list(libraries or [])
    defaults = dict(defaults or {})
    targets = targets or {}
    names = names or library_names(libraries)
    by_name = {}
    for path in libraries:
        by_name.setdefault(names[path], path)
    lib = library_entries(storage)
    out = {path: [] for path in libraries}
    new = []
    kinds_of = {path: set() for path in libraries}
    of_type, type_def, of_model, items = {}, {}, {}, []    # where things are already
    made_for = {path: library_itemtypes(path) for path in libraries}
    general = [path for path in libraries if made_for[path] is None]

    def place(addr, kind, entries, path):
        out.setdefault(path, []).append(addr)
        kinds_of.setdefault(path, set()).add(kind)
        if kind == 'item':
            itemtype, item_id = redvypr_items.parse_item_address(addr)
            of_type.setdefault(itemtype, path)
            sns = {str(e['value']) for e in entries if e['key'] == 'sn'} | {str(item_id)}
            items.append((itemtype, sns, path))
        elif kind == 'itemtype':
            type_def.setdefault(ritem_types.parse_itemtype_address(addr), path)
        else:
            of_model.setdefault(str(_calibration_value(entries).get('sensor_model')), path)

    for addr, (kind, entries) in lib.items():
        owner = library_owner(entries)
        if owner is not None:
            if owner in by_name:        # else: of a library not in the list
                place(addr, kind, entries, by_name[owner])
        elif targets.get(addr) in out:
            place(addr, kind, entries, targets[addr])
        else:
            new.append((addr, kind, entries))
    # items before calibrations: a new sensor and its calibration go to the same library
    for addr, kind, entries in sorted(new, key=lambda n: ('itemtype', 'item', 'calibration').index(n[1])):
        target = None
        if kind == 'item':
            itemtype = redvypr_items.parse_item_address(addr)[0]
            target = of_type.get(itemtype) or type_def.get(itemtype)
            if target is not None and itemtype not in (made_for.get(target) or [itemtype]):
                target = None
            if target is None:
                target = next((p for p in libraries if itemtype in (made_for[p] or [])), None)
        elif kind == 'calibration':
            v = _calibration_value(entries)
            model, sn = str(v.get('sensor_model')), str(v.get('sn'))
            found = [path for itemtype, sns, path in items if sn in sns and itemtype == model
                     and is_directory_library(path)]    # YAML files: calibrations.yaml as before
            target = found[0] if found else of_model.get(model)
        if target is None:
            target = next((p for p in general if kind in kinds_of[p]), None)
        if target is None:
            target = defaults.get(kind) or (general[0] if general else None)
        if target is not None:
            place(addr, kind, entries, target)
    return out


def _plain_value(value):
    """A value as plain YAML/JSON data (datetimes as ISO text, numpy as lists, models as dicts)."""
    def conv(v):
        if isinstance(v, dict):
            return {str(k): conv(x) for k, x in v.items()}
        if isinstance(v, (list, tuple)):
            return [conv(x) for x in v]
        if isinstance(v, datetime.datetime):
            return v.isoformat()
        if isinstance(v, (str, int, float, bool, type(None))):
            return v
        if hasattr(v, 'model_dump'):
            return conv(v.model_dump(mode='json'))
        if hasattr(v, 'tolist'):         # numpy
            return v.tolist()
        return str(v)
    return conv(value)

SQLITE_SUFFIXES = ('.sqlite', '.sqlite3', '.db')

_SQLITE_METADATA_TABLE = """
    CREATE TABLE IF NOT EXISTS redvypr_metadata (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        redvypr_address TEXT NOT NULL,
        uuid TEXT NOT NULL,
        packetid TEXT,
        device TEXT,
        host TEXT,
        metadata TEXT NOT NULL,
        created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
        UNIQUE (redvypr_address, uuid)
    )"""


def is_sqlite_library(path: str) -> bool:
    """True if an item library file is an SQLite database (by its suffix)."""
    return os.path.splitext(str(path))[1].lower() in SQLITE_SUFFIXES


def _sqlite_uri(path: str) -> str:
    """To open a file for reading only, also with characters like # and % in its name."""
    from urllib.parse import quote
    return f'file:{quote(str(path))}?mode=ro'


def _read_sqlite_items(path: str) -> dict:
    """{address: content} of the library addresses in the table redvypr_metadata of an SQLite file."""
    import sqlite3
    from redvypr.serialize import deserialize_json
    if not os.path.exists(path):
        raise FileNotFoundError(path)
    con = sqlite3.connect(_sqlite_uri(path), uri=True)
    try:
        try:
            # of a database with a library only what belongs to it, not the copies of a writer
            own = con.execute("SELECT 1 FROM sqlite_master WHERE name = '_redvypr_library_'").fetchone()
            rows = con.execute('SELECT redvypr_address, metadata FROM redvypr_metadata'
                               + (" WHERE uuid = ''" if own else '')).fetchall()
        except sqlite3.OperationalError:     # no metadata table: no items
            rows = []
    finally:
        con.close()
    data = {}
    for address, content in rows:
        content = deserialize_json(content) if isinstance(content, str) else content
        if isinstance(content, dict) and '_redvypr' in content:
            continue
        part = redvypr_metadata.normalize_metadata({address: content})
        for a, entries in part.items():
            data.setdefault(a, []).extend(entries)
    return data


_SQLITE_LIBRARY_TABLE = 'CREATE TABLE IF NOT EXISTS _redvypr_library_ (key TEXT PRIMARY KEY, value TEXT NOT NULL)'


def create_database(path: str, itemtypes=None, name=None):
    """
    Makes a library of an SQLite database, usually the one a writer writes the data into (a new one if there is none).
    What is saved into it has no uuid in the table redvypr_metadata, which is how it differs from the copies of all
    metadata made by the writer: each leaves the entries of the other alone. redvypr saves changes of such a library
    at once, see is_database(). itemtypes: as in create_metadata_library().
    """
    import sqlite3
    if not is_sqlite_library(path):
        raise ValueError(f'{path}: the name of a database ends with {", ".join(SQLITE_SUFFIXES)}')
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    con = sqlite3.connect(path, timeout=10)
    try:
        con.execute('PRAGMA journal_mode=WAL')      # a writer and redvypr at the same time
        with con:
            con.execute(_SQLITE_METADATA_TABLE)
            con.execute(_SQLITE_LIBRARY_TABLE)
            con.executemany('INSERT OR REPLACE INTO _redvypr_library_ VALUES (?, ?)',
                            [(k, json.dumps(v)) for k, v in (('name', name), ('itemtypes', list(itemtypes or []))) if v]
                            + [('format', '1')])
    finally:
        con.close()


def _database_properties(path: str) -> dict:
    """The properties of create_database(), {} for other SQLite files."""
    import sqlite3
    if not os.path.isfile(path):
        return {}
    con = sqlite3.connect(_sqlite_uri(path), uri=True)
    try:
        # an error is raised: a database which cannot be read now must not be taken for another kind of library
        if con.execute("SELECT 1 FROM sqlite_master WHERE name = '_redvypr_library_'").fetchone() is None:
            return {}
        return {k: json.loads(v) for k, v in con.execute('SELECT key, value FROM _redvypr_library_')}
    finally:
        con.close()


def is_database(path) -> bool:
    """A library in a database (create_database())."""
    return is_sqlite_library(path) and bool(_database_properties(str(path)))


def _write_database(path: str, out: dict) -> int:
    """Replaces the entries without a uuid by out {address: [entries]}. Returns the number of changed addresses."""
    import sqlite3
    from redvypr.serialize import serialize_json
    con = sqlite3.connect(path, timeout=10, isolation_level=None)
    changed = 0
    try:
        con.execute('BEGIN IMMEDIATE')      # waits for the transaction of a writer
        try:
            old = {a: m for a, m in con.execute("SELECT redvypr_address, metadata FROM redvypr_metadata WHERE uuid = ''")
                   if redvypr_items.parse_item_address(a) or a in out}
            new = {a: serialize_json(entries) for a, entries in out.items()}
            for address in set(old) | set(new):
                if old.get(address) == new.get(address):
                    continue
                changed += 1
                con.execute('DELETE FROM redvypr_metadata WHERE redvypr_address = ?', (address,))   # and its copies
                if address in new:
                    con.execute("INSERT INTO redvypr_metadata (redvypr_address, uuid, metadata, packetid) "
                                "VALUES (?, '', ?, ?)", (address, new[address], redvypr_items.ITEM_PACKETID
                                                         if redvypr_items.parse_item_address(address) else None))
            con.execute('COMMIT')
        except BaseException:
            con.execute('ROLLBACK')
            raise
    finally:
        con.close()
    return changed


def _write_sqlite_items(path: str, out: dict):
    """
    Replaces the library addresses (items, calibrations) in the table redvypr_metadata of
    an SQLite file (created if missing) by out {address: [entries]}; other metadata and
    tables stay.
    """
    import sqlite3
    from redvypr.serialize import serialize_json
    con = sqlite3.connect(path)
    try:
        with con:
            con.execute(_SQLITE_METADATA_TABLE)
            old = [r[0] for r in con.execute('SELECT DISTINCT redvypr_address FROM redvypr_metadata')]
            for address in old:
                if redvypr_items.parse_item_address(address) or address in out:
                    con.execute('DELETE FROM redvypr_metadata WHERE redvypr_address = ?', (address,))
            # calibrations stored at their address together with other keys: keep the other keys
            # (rare; the sensor manager writes one address per calibration)
            for address, entries in out.items():
                con.execute('INSERT INTO redvypr_metadata (redvypr_address, uuid, metadata, packetid, device, host) '
                            'VALUES (?, ?, ?, ?, ?, ?)',
                            (address, '', serialize_json(entries),
                             redvypr_items.ITEM_PACKETID if redvypr_items.parse_item_address(address) else None,
                             None, None))
    finally:
        con.close()


def remove_sqlite_addresses(path: str, addresses) -> None:
    """Removes the metadata of addresses from an SQLite library."""
    import sqlite3
    con = sqlite3.connect(path)
    try:
        with con:
            con.executemany('DELETE FROM redvypr_metadata WHERE redvypr_address = ?', [(a,) for a in addresses])
    finally:
        con.close()


# --- YAML and directory libraries -------------------------------------------------------------
#
# A library is a YAML file, an SQLite file or a directory. A directory library holds one YAML
# file per address (an item, an item type, a calibration), at a path made of its kind and
# names (library_file_of()), e.g.
#
#     items/hf_sensor/0614.yaml
#     item_types/calypso_CMI1018.yaml
#     calibrations/hf_sensor/0614/2021-09-14T202100_1a2b3c4d.yaml
#
# Every file has the format of a YAML library (sections items, item_types, calibrations), so it
# can be read alone as well. The directory is marked by the file redvypr_library.yaml. Saving
# writes only the files whose contents changed and removes the files of addresses that are gone.

LIBRARY_HEADER = '# redvypr item library (design note design_items.rst)'
LIBRARY_MARKER = 'redvypr_library.yaml'
# folder of the attached files (redvypr.item_attachments): beside or inside a directory library,
# never read as part of it
ATTACHMENTS_FOLDER = 'attachments'
# file in a folder of attachments: 'inventory: <id>', the same id as in the marker of the library
ATTACHMENTS_MARKER = 'redvypr_attachments.yaml'


def yaml_load(stream):
    """YAML with the fast libyaml loader if available."""
    loader = getattr(yaml, 'CSafeLoader', yaml.SafeLoader)
    return yaml.load(stream, Loader=loader)


def library_name(path) -> str:
    """Name of a library in the source tags ('library:<name>'): its file or directory name."""
    return os.path.basename(os.path.normpath(str(path)))


def library_names(libraries) -> typing.Dict[str, str]:
    """
    {path: name in the source tags} of the libraries of an instance, in the order they were
    loaded. The name is library_name(); a second library with the same name (e.g. the
    folders 'library' of two repositories) gets the folder above as well, so that entries
    are saved back into their own library.
    """
    out, taken = {}, {}
    for path in libraries:
        full = os.path.normcase(os.path.abspath(str(path)))
        parts = os.path.abspath(str(path)).replace(os.sep, '/').split('/')
        for n in range(1, len(parts) + 1):
            name = '/'.join(parts[-n:])
            if taken.setdefault(name, full) == full:
                break
        out[path] = name
    return out


# Second line of a YAML library: properties as JSON, like the marker of a directory library
LIBRARY_PROPERTIES = '# library: '


def library_properties(path) -> dict:
    """
    What a library says about itself: name, description, itemtypes (the only item types new
    entries of which go into it), ... From the marker of a directory library or the second line of
    a YAML library, {} without.
    """
    path = str(path)
    if os.path.isdir(path):
        return _marker_data(os.path.join(path, LIBRARY_MARKER))
    if is_sqlite_library(path):
        import sqlite3
        try:
            return _database_properties(path)
        except (sqlite3.Error, ValueError):
            return {}
    try:
        with open(path, 'r', encoding='utf-8') as f:
            if f.readline().rstrip('\r\n') != LIBRARY_HEADER:
                return {}
            line = f.readline().strip()
        data = json.loads(line[len(LIBRARY_PROPERTIES):]) if line.startswith(LIBRARY_PROPERTIES) else {}
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def library_info(path) -> typing.Tuple[typing.Optional[str], typing.Optional[str]]:
    """(name, description) of library_properties(), None where not given."""
    data = library_properties(path)
    return tuple(str(data[k]) if data.get(k) else None for k in ('name', 'description'))


def library_itemtypes(path) -> typing.Optional[typing.List[str]]:
    """The item types a library is made for (library_properties()), None: takes everything."""
    types = library_properties(path).get('itemtypes')
    return [str(t) for t in types] if isinstance(types, (list, tuple)) and types else None


def create_metadata_library(path: str, itemtypes=None, name=None, description=None, inventory=None):
    """
    Writes an empty library: a YAML file, or a directory for a path without a suffix. itemtypes:
    only new items of these types go into it. inventory: id of the folder with its attachments, see
    find_attachments_folder(). FileExistsError if there is something already.
    """
    path = str(path)
    if os.path.exists(path):
        raise FileExistsError(f'{path} exists already')
    properties = {k: v for k, v in (('name', name), ('description', description),
                                    ('itemtypes', list(itemtypes or [])), ('inventory', inventory)) if v}
    if is_sqlite_library(path):
        if inventory:
            raise ValueError('a database cannot name an inventory')
        create_database(path, itemtypes=itemtypes, name=name)
        return
    if is_directory_library(path):
        os.makedirs(path)
        _write_text(os.path.join(path, LIBRARY_MARKER),
                    '# redvypr item library directory: one file per item, item type and calibration\n'
                    + yaml.safe_dump({'format': 1, **properties}, sort_keys=False, allow_unicode=True))
    else:
        _write_text_if_changed(path, library_text({}, properties))


def is_directory_library(path) -> bool:
    """True for a directory, and for a path that does not exist yet and has no suffix."""
    p = str(path)
    return os.path.isdir(p) or (not os.path.exists(p) and os.path.splitext(p)[1] == '')


def _sections_to_storage(data) -> dict:
    """Storage of the contents of a YAML library (sections, or a storage / simple format)."""
    sections = tuple(LIBRARY_SECTIONS.values())
    if isinstance(data, dict) and any(k in data for k in sections) and \
            all(isinstance(data.get(k) or {}, dict) for k in sections):
        import redvypr.item_types as ritem_types
        joined = {}
        for k in sections:
            part = data.get(k) or {}
            if k == 'item_types':
                part = ritem_types.short_form_to_storage(part)
            joined.update(part)
        data = joined
    storage = redvypr_metadata.normalize_metadata(data or {})
    return {a: e for a, (_k, e) in library_entries(storage).items()}


def _read_yaml_library(path: str) -> dict:
    with open(path, 'r', encoding='utf-8') as f:
        data = yaml_load(f) or {}
    return _sections_to_storage(data)


def directory_library_files(path: str) -> typing.List[str]:
    """
    The YAML files of a directory library (with subdirectories, without the marker and the
    folder of the attachments), sorted.
    """
    out = []
    for dirpath, dirnames, filenames in os.walk(str(path)):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith('.')
                             and not (dirpath == str(path) and d == ATTACHMENTS_FOLDER)
                             and not os.path.exists(os.path.join(dirpath, d, ATTACHMENTS_MARKER)))
        for f in sorted(filenames):
            if f.lower().endswith(('.yaml', '.yml')) and not (dirpath == str(path) and f == LIBRARY_MARKER):
                out.append(os.path.join(dirpath, f))
    return out


def strip_library_entries(storage: dict, libraries) -> dict:
    """
    A copy of a metadata storage without the entries that come only from the given libraries
    (paths or names): they are in the library files and loaded from there, so a configuration
    stores the location of a library, not its contents. Entries without such a source (made in
    this instance, not saved in a library yet, or from other sources) stay, addresses without
    entries are left out.
    """
    libraries = list(libraries or [])
    names = set(library_names(libraries).values()) | {library_name(p) for p in libraries}
    prefixes = {f'library:{n}' for n in names}
    out = {}
    for addr, entries in (storage or {}).items():
        if not isinstance(entries, list):
            out[addr] = entries
            continue
        keep = []
        for e in entries:
            srcs = [str(x).split(' (', 1)[0] for x in sources_of((e or {}).get('constraints'))] \
                if isinstance(e, dict) else []
            if srcs and all(x in prefixes for x in srcs):
                continue
            keep.append(e)
        if keep:
            out[addr] = keep
    return out


class LoadCancelled(Exception):
    """Raised by a progress callback to stop loading a library (nothing is changed)."""


def _read_directory_library(path: str, progress=None) -> dict:
    storage = {}
    files = directory_library_files(path)
    name = library_name(path)
    for i, f in enumerate(files):
        if progress is not None:
            progress(f'Reading {name}', i, len(files))
        try:
            part = _read_yaml_library(f)
        except Exception:
            logger.warning(f'could not read {f}', exc_info=True)
            continue
        for a, entries in part.items():
            storage.setdefault(a, []).extend(entries)
    if progress is not None:
        progress(f'Reading {name}', len(files), len(files))
    return storage


def read_library_storage(path: str, progress=None) -> dict:
    """
    The library entries of a library (YAML file, SQLite file or directory) as storage, without
    source tags and without registering types (e.g. to change a file and write it again).
    progress: callback progress(text, done, total) called for every file of a directory library
    (it may raise LoadCancelled).
    """
    if is_directory_library(path):
        return _read_directory_library(path, progress) if os.path.isdir(str(path)) else {}
    if is_sqlite_library(path):
        storage = redvypr_metadata.normalize_metadata(_read_sqlite_items(path))
        return {a: e for a, (_k, e) in library_entries(storage).items()}
    return _read_yaml_library(path)


def _safe_name(text) -> str:
    """A text usable as a file or directory name."""
    name = re.sub(r'[^A-Za-z0-9._-]+', '_', str(text)).strip('._')
    return name or '_'


def _calibration_value(entries) -> dict:
    for e in reversed(entries or []):
        if e.get('key') == 'calibration' and isinstance(e.get('value'), dict):
            return e['value']
    return {}


def library_file_of(kind: str, address: str, entries) -> str:
    """Relative path of the file of an address in a directory library."""
    import redvypr.item_types as ritem_types
    if kind == 'item':
        itemtype, item_id = redvypr_items.parse_item_address(address)
        return os.path.join('items', _safe_name(itemtype), _safe_name(item_id) + '.yaml')
    if kind == 'itemtype':
        return os.path.join('item_types', _safe_name(ritem_types.parse_itemtype_address(address)) + '.yaml')
    if kind == 'calibration':
        v = _calibration_value(entries)
        sn = v.get('sn') or v.get('manufacturer_sn') or 'NA'
        model = v.get('sensor_model')
        if model in (None, '', 'NA'):
            model = v.get('calibration_type') or 'any'
        date = str(v.get('date') or v.get('calibration_date') or 'nodate')
        date = re.sub(r'[^0-9T]', '', date.replace(' ', 'T'))[:15] or 'nodate'
        uid = _safe_name(v.get('calibration_uuid') or '')[-8:]
        if not uid:
            uid = hashlib.sha1(address.encode('utf-8')).hexdigest()[:8]
        return os.path.join('calibrations', _safe_name(model), _safe_name(sn), f'{date}_{uid}.yaml')
    return os.path.join('other', hashlib.sha1(address.encode('utf-8')).hexdigest()[:12] + '.yaml')


def find_libraries(folder) -> typing.List[str]:
    """
    The item libraries directly in a folder (e.g. a repository): YAML files starting with the
    library header and directories with the marker redvypr_library.yaml. Sorted.
    """
    out = []
    folder = os.path.abspath(str(folder))
    for name in sorted(os.listdir(folder)):
        p = os.path.join(folder, name)
        if os.path.isdir(p) and os.path.exists(os.path.join(p, LIBRARY_MARKER)):
            out.append(p)
        elif os.path.isfile(p) and name.lower().endswith(('.yaml', '.yml')):
            try:
                with open(p, 'r', encoding='utf-8') as f:
                    if f.readline().rstrip('\r\n') == LIBRARY_HEADER:
                        out.append(p)
            except OSError:
                continue
    return out


def libraries_in(folder) -> typing.List[str]:
    """The folder itself if it is marked as a library, else find_libraries()."""
    folder = os.path.abspath(str(folder))
    return [folder] if os.path.exists(os.path.join(folder, LIBRARY_MARKER)) else find_libraries(folder)


def _marker_data(marker: str) -> dict:
    """The contents of a marker file, {} without the file."""
    try:
        with open(marker, 'r', encoding='utf-8') as f:
            data = yaml.safe_load(f)
    except (OSError, UnicodeDecodeError, yaml.YAMLError):
        return {}
    return data if isinstance(data, dict) else {}


def _inventory_of(marker: str) -> typing.Optional[str]:
    """The inventory id of a marker file, None without the file or the id."""
    value = _marker_data(marker).get('inventory')
    return str(value) if value else None


def inventory_id(library) -> typing.Optional[str]:
    """Id of the inventory of a library (key 'inventory' of library_properties()), else None."""
    value = library_properties(library).get('inventory')
    return str(value) if value else None


def create_attachments_folder(path: str, inventory: str):
    """A folder for the attachments of the libraries with this inventory id."""
    os.makedirs(path, exist_ok=True)
    _write_text(os.path.join(path, ATTACHMENTS_MARKER),
                '# files attached to the items of the libraries with this inventory\n'
                + yaml.safe_dump({'inventory': inventory}))


def _subfolders(folder: str) -> list:
    try:
        with os.scandir(folder) as entries:
            return sorted(e.path for e in entries if e.is_dir() and not e.name.startswith('.'))
    except OSError:
        return []


def find_attachments_folder(library, inventory: str) -> typing.Optional[str]:
    """
    The folder with the attachments marker of this inventory near a library: the library and
    its subfolders, then its parent and the folders beside it, then the folders beside the
    parent and their folder 'attachments' (two repositories side by side). The nearest wins;
    ValueError if two are equally near.
    """
    library = os.path.abspath(str(library))
    parent = os.path.dirname(library)
    repositories = _subfolders(os.path.dirname(parent))
    for level in ([library] + _subfolders(library), [parent] + _subfolders(parent),
                  repositories + [os.path.join(p, ATTACHMENTS_FOLDER) for p in repositories]):
        found = [p for p in level if _inventory_of(os.path.join(p, ATTACHMENTS_MARKER)) == inventory]
        if len(found) > 1:
            raise ValueError(f'several attachment folders of the inventory {inventory}: ' + ', '.join(found))
        if found:
            return found[0]
    return None


def libraries_of_folder(folder) -> typing.List[str]:
    """
    What to load if a folder is chosen as library: the folder itself if it is a directory
    library; else the directory libraries in it and in its subfolders (e.g. a folder holding
    the repositories of several inventories); without any the folder itself.
    """
    folder = os.path.normpath(str(folder))
    if os.path.exists(os.path.join(folder, LIBRARY_MARKER)):
        return [folder]
    inside = []
    if os.path.isdir(folder):
        inside = [p for p in find_libraries(folder) if os.path.isdir(p)]
        for sub in _subfolders(folder):
            if sub not in inside:
                inside += [p for p in find_libraries(sub) if os.path.isdir(p)]
    return inside or [folder]


def type_search_paths(path) -> typing.List[str]:
    """
    Where definitions of unknown item types of a library are searched (redvypr.item_types):
    the YAML files next to it (not in subdirectories: they may hold thousands of other files)
    and, for a directory library, its directory item_types.
    """
    p = os.path.abspath(os.path.normpath(str(path)))
    folder = os.path.dirname(p)
    out = []
    if os.path.isdir(folder):
        out = [os.path.join(folder, f) for f in sorted(os.listdir(folder))
               if f.lower().endswith(('.yaml', '.yml')) and os.path.isfile(os.path.join(folder, f))]
    if os.path.isdir(p) and os.path.isdir(os.path.join(p, 'item_types')):
        out.append(os.path.join(p, 'item_types'))
    return out


def load_metadata_library(path: str, type_paths=None, progress=None, name: typing.Optional[str] = None) -> dict:
    """
    Storage of an item library, entries tagged 'library:<name>'. Only library addresses
    (items, item types, calibrations) are taken. A YAML file (storage format {address:
    [entries]} or simple format {address: {key: value}}, or sections), an SQLite file (suffix
    .sqlite, .sqlite3, .db; table redvypr_metadata as written by redvypr) or a directory
    library (one file per address, see library_file_of()). progress: see read_library_storage(). name: in the source tags
    (library_names()), default library_name(path).
    """
    storage = read_library_storage(path, progress=progress)
    # item types defined in the library: usable right away; types of its items not known yet
    # are searched next to it (type_search_paths()) and in type_paths
    import redvypr.item_types as ritem_types
    ritem_types.register_from_storage(storage, source=path)
    ritem_types.resolve_types(storage, type_search_paths(path) + list(type_paths or []))
    return tag_storage(storage, f'library:{name or library_name(path)}', force=True)


def save_metadata_library(path: str, storage: dict, addresses=None, progress=None, stats=None) -> int:
    """
    Writes the library entries of a storage (items and calibrations) into a library
    file (storage format, without hostinfo and source), YAML or SQLite by the suffix
    (see load_metadata_library(); in an SQLite file only these addresses are replaced).
    addresses: only these (e.g. from assign_library_entries()), default all.
    progress: callable(text, done, total) for a directory library. stats: dict in which
    the numbers of files 'written' (changed) and 'removed' are added.
    Returns the number of addresses written.
    """
    stats = {} if stats is None else stats
    stats.setdefault('written', 0)
    stats.setdefault('removed', 0)
    sections = _library_sections(storage, addresses)
    n = sum(len(v) for v in sections.values())
    if is_directory_library(path):
        return _save_directory_library(path, sections, progress=progress, stats=stats)
    if is_sqlite_library(path):
        out = {}
        for part in sections.values():
            out.update(part)
        if is_database(path):
            stats['written'] += bool(_write_database(path, out))
            return n
        _write_sqlite_items(path, out)
        stats['written'] += 1
        return n
    stats['written'] += bool(_write_text_if_changed(path, library_text(sections, library_properties(path))))
    return n


def entries_fingerprint(entries) -> int:
    """
    Number that changes if what a save would write for these entries changes (key, value,
    constraints without hostinfo and source; the order does not matter). Only valid within
    this process.
    """
    out = []
    for e in entries:
        c = {}
        for k, v in (e.get('constraints') or {}).items():
            if k in ('hostinfo', 'source'):
                continue
            if k in ('valid_from', 'valid_until') and v is not None:
                v = redvypr_metadata.to_datetime(v)      # spellings of the same time
            c[k] = _plain_value(v)
        out.append(repr((e['key'], _plain_value(e['value']), sorted(c.items()))))
    return hash(tuple(sorted(out)))


def _library_sections(storage: dict, addresses=None) -> dict:
    """{kind: {address: entries}} of the library entries to write (without hostinfo and source)."""
    lib = library_entries(storage)
    sections = {kind: {} for kind in LIBRARY_KINDS}
    for addr in sorted(lib):
        if addresses is not None and addr not in addresses:
            continue
        kind, src = lib[addr]
        entries = []
        for e in src:
            c = {k: v for k, v in (e.get('constraints') or {}).items() if k not in ('hostinfo', 'source')}
            entries.append({'key': e['key'], 'value': _plain_value(e['value']), 'constraints': _plain_value(c)})
        entries.sort(key=lambda e: (e['key'], str(e['constraints'].get('valid_from'))))
        sections[kind][addr] = entries
    return sections


def library_text(sections: dict, properties: typing.Optional[dict] = None) -> str:
    """Text of a YAML library with these sections {kind: {address: entries}}, see library_properties()."""
    doc = {}
    for kind in LIBRARY_KINDS:
        if sections.get(kind):
            doc[LIBRARY_SECTIONS[kind]] = sections[kind]
    if not doc:
        doc['items'] = {}
    dumper = getattr(yaml, 'CSafeDumper', yaml.SafeDumper)
    header = LIBRARY_HEADER + '\n'
    if properties:
        header += LIBRARY_PROPERTIES + json.dumps(properties, ensure_ascii=False) + '\n'
    return header + yaml.dump(doc, Dumper=dumper, sort_keys=False, allow_unicode=True)


def _write_text_if_changed(path: str, text: str) -> bool:
    """
    Writes a file if its text differs (line ends not counted: a git checkout on Windows may
    have made them CRLF). Returns True if written.
    """
    if os.path.exists(path):
        with open(path, 'r', encoding='utf-8', newline='') as f:
            if f.read().replace('\r\n', '\n') == text:
                return False
    else:
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    _write_text(path, text)
    return True


def _write_text(path: str, text: str):
    """Writes a file (always LF line ends: files in git shared between operating systems)."""
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8', newline='\n') as f:
        f.write(text)
    os.replace(tmp, path)


def _save_directory_library(path: str, sections: dict, progress=None, stats=None) -> int:
    """
    Writes a directory library: one file per address; only changed files are written, files
    of addresses no longer in the library are removed (and their empty directories).
    """
    path = os.path.normpath(str(path))
    os.makedirs(path, exist_ok=True)
    marker = os.path.join(path, LIBRARY_MARKER)
    if not os.path.exists(marker):
        _write_text(marker, '# redvypr item library directory: one file per item, item type and calibration\n'
                            'format: 1\n')
    files = {}
    for kind, part in sections.items():
        for addr, entries in part.items():
            rel = library_file_of(kind, addr, entries)
            files.setdefault(rel, {k: {} for k in LIBRARY_KINDS})[kind][addr] = entries
    n = 0
    written = set()
    label = f'Writing {os.path.basename(path)}'
    for i, (rel, secs) in enumerate(files.items()):
        if progress is not None:
            progress(label, i, len(files))
        target = os.path.join(path, rel)
        written.add(os.path.normcase(os.path.abspath(target)))
        n += sum(len(v) for v in secs.values())
        changed = _write_text_if_changed(target, library_text(secs))
        if stats is not None:
            stats['written'] += bool(changed)
    # files of addresses that are gone (only library files: they start with the header)
    for f in directory_library_files(path):
        if os.path.normcase(os.path.abspath(f)) in written:
            continue
        try:
            with open(f, 'r', encoding='utf-8') as fh:
                first = fh.readline().rstrip('\r\n')
        except OSError:
            continue
        if first == LIBRARY_HEADER:
            os.remove(f)
            if stats is not None:
                stats['removed'] += 1
            d = os.path.dirname(f)
            while os.path.normcase(os.path.abspath(d)) != os.path.normcase(os.path.abspath(path)) and \
                    os.path.isdir(d) and not os.listdir(d):
                os.rmdir(d)
                d = os.path.dirname(d)
    return n
