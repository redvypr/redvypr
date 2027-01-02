"""
Events: things which happened at a time and a place (CTD casts, deployments of moorings, notes, ...) as
items of the type 'event' in the metadata (see redvypr.items). They are saved in item libraries.
"""
import datetime
import os
import typing
import uuid as uuid_module

import pydantic

from redvypr import geodesy
from redvypr import items as redvypr_items
from redvypr import live_values, metadata_sources, project, stations

NEAR = 2000.0           # a station is offered for an event up to this distance [m]
OLD = 60.0              # older values and positions are marked [s]
MEASUREMENT = 'measurement'     # type of an event which is a period with datastreams
EVENT_TYPES = ('measurement', 'station', 'generic', 'mooring', 'calibration')


@redvypr_items.register_item_type
class Event(redvypr_items.Item):
    """
    An event. The id is made of the time of its creation and the uuid, so events of several computers
    do not get the same one; 'num' and 'name' are for humans.
    """
    ITEMTYPE: typing.ClassVar[str] = 'event'
    REVISION: typing.ClassVar[int] = 1
    HIDDEN_FIELDS: typing.ClassVar[tuple] = redvypr_items.FIELDS_OF_THINGS
    num: int = pydantic.Field(default=0, description='Event number')
    eventtype: str = pydantic.Field(default='generic', description='e.g. station, mooring, measurement')
    tstart: typing.Optional[datetime.datetime] = pydantic.Field(default=None, description='Start')
    tend: typing.Optional[datetime.datetime] = pydantic.Field(default=None, description='End, None: not finished')
    lat: typing.Optional[float] = pydantic.Field(default=None, ge=-90, le=90,
                                                 description='Latitude at the start [degrees, north is positive]')
    lon: typing.Optional[float] = pydantic.Field(default=None, ge=-360, le=360,
                                                 description='Longitude at the start [degrees, east is positive]')
    lat_end: typing.Optional[float] = pydantic.Field(default=None, ge=-90, le=90, description='Latitude at the end')
    lon_end: typing.Optional[float] = pydantic.Field(default=None, ge=-360, le=360, description='Longitude at the end')
    platform: typing.Optional[str] = pydantic.Field(default=None, description='e.g. the ship whose position it is')
    station: typing.Optional[str] = pydantic.Field(default=None, description='Name of the station (redvypr.stations)')
    station_lat: typing.Optional[float] = pydantic.Field(default=None, description='Latitude of the station at that time')
    station_lon: typing.Optional[float] = pydantic.Field(default=None, description='Longitude of the station at that time')
    tcreated: typing.Optional[datetime.datetime] = pydantic.Field(default=None)
    tmodified: typing.Optional[datetime.datetime] = pydantic.Field(default=None)
    contacts: typing.Optional[list] = pydantic.Field(default=None, description='Persons [{name, role, email, phone}]')
    datastreams: typing.Optional[dict] = pydantic.Field(default=None, description='Datastreams of a measurement {name: address}')
    values: typing.Optional[dict] = pydantic.Field(
        default=None, description='Values of datastreams when the event was created (LiveValues.snapshot())')

    @pydantic.field_validator('tstart', 'tend', 'tcreated', 'tmodified')
    @classmethod
    def ensure_utc(cls, v):
        return v.replace(tzinfo=datetime.timezone.utc) if v is not None and v.tzinfo is None else v

    @property
    def position(self) -> typing.Optional[tuple]:
        return None if self.lat is None or self.lon is None else (self.lat, self.lon)

    @property
    def running(self) -> bool:
        return self.tstart is not None and self.tend is None


def event_id(t: typing.Optional[datetime.datetime], uuid: str) -> str:
    """The id of an event, always the same for the same time and uuid."""
    short = uuid.replace('-', '')[:8]
    return f'{t.astimezone(datetime.timezone.utc):%Y%m%dT%H%M%S}_{short}' if t is not None else f'event_{short}'


def new_event(**fields) -> Event:
    """An event, created now. ValidationError."""
    fields.setdefault('uuid', str(uuid_module.uuid4()))
    fields.setdefault('tcreated', datetime.datetime.now(datetime.timezone.utc))
    fields.setdefault('id', event_id(fields['tcreated'], fields['uuid']))
    return redvypr_items.get_item_type(Event.ITEMTYPE).model_validate(fields)


def from_config(config) -> Event:
    """The event of an EventBaseConfig, as events were stored before they were items."""
    fields = {k: v for k, v in config.model_dump(mode='json').items() if v not in (None, '', [], {})}
    fields.pop('version', None)
    if str(fields.get('datastream', '@')) == '@':
        fields.pop('datastream', None)
    if not isinstance(fields.get('id'), str):
        fields['id'] = event_id(config.tcreated or config.tstart, config.uuid)
    fields.pop('itemtype', None)
    return redvypr_items.get_item_type(Event.ITEMTYPE).model_validate(fields)


def in_storage(storage: dict) -> typing.List[Event]:
    """The events of a metadata storage, by start (the ones without a start at the end) and number."""
    found = [e for e in redvypr_items.list_items(storage, Event.ITEMTYPE) if isinstance(e, Event)]
    return sorted(found, key=lambda e: (e.tstart is None, e.tstart.timestamp() if e.tstart else 0, e.num, e.id))


def of_redvypr(redvypr) -> typing.List[Event]:
    return in_storage(stations.storage_of_type(redvypr, Event.ITEMTYPE))


def libraries(redvypr) -> list:
    """The loaded libraries made for events, then the ones which contain events."""
    return stations.libraries(redvypr, Event.ITEMTYPE)


def possible_libraries(redvypr) -> list:
    """The loaded libraries an event can be saved into, the ones with events first."""
    first = libraries(redvypr)
    return first + [p for p in redvypr.metadata_libraries
                    if p not in first and metadata_sources.library_itemtypes(p) is None]


def create_library(redvypr, path: str, name=None, itemtypes=(Event.ITEMTYPE,)) -> str:
    """Creates and loads an empty library, usually for events only. The events which are in no library go into it."""
    free = [e.address for e in of_redvypr(redvypr) if redvypr.library_of(e.address) is None]
    path = redvypr.create_metadata_library(path, itemtypes=list(itemtypes), name=name)
    if free:
        redvypr.set_entries_library(free, path)
    return path


def next_number(events: typing.Iterable[Event]) -> int:
    return max((e.num for e in events), default=0) + 1


def add(redvypr, event: Event, library=None) -> Event:
    """Writes a new or changed event. library: for a new one, default: active_library()."""
    event = event.model_copy(update={'tmodified': datetime.datetime.now(datetime.timezone.utc)})
    redvypr.add_items([event], library=library or active_library(redvypr))
    return event


def save(redvypr, event: Event, library=None, suggested=None) -> Event:
    """
    Writes an event which was edited, also an existing one moves into the library. Without a library: a new one goes
    into active_library(redvypr, suggested).
    """
    known = any(e.id == event.id for e in of_redvypr(redvypr))
    event = add(redvypr, event, library=library or active_library(redvypr, suggested))
    if known and library is not None and not stations.same_path(library, redvypr.library_of(event.address)):
        redvypr.set_entries_library([event.address], library)
    return event


def _configs(redvypr) -> list:
    """The configurations of the devices with a library for new events (event, map_plot), 'event' first."""
    configs = [getattr(entry['device'], 'custom_config', None) for entry in redvypr.devices]
    return sorted((c for c in configs if hasattr(c, 'event_library')), key=lambda c: getattr(c, 'type', None) == 'Map')


def active_library(redvypr, chosen=None) -> typing.Optional[str]:
    """
    The library for new events: the one chosen in a device (choose_library()), else chosen (e.g. of a map
    in a dashboard), else a database, else the first one with events.
    """
    found, possible = libraries(redvypr), possible_libraries(redvypr)
    for choice in [c.event_library for c in _configs(redvypr)] + [chosen]:
        for path in possible:
            if stations.same_path(path, choice):
                return path
    return next((p for p in found if metadata_sources.is_sqlite_library(p)), found[0]) if found else None


def choose_library(redvypr, path: str):
    """New events go into this library, in all devices."""
    for config in _configs(redvypr):
        config.event_library = path


def database_path(redvypr) -> typing.Optional[str]:
    """The database events can be saved into: loaded already, the one of a SQLite writer, or a new one of the project."""
    for path in libraries(redvypr):
        if metadata_sources.is_database(path):
            return path
    for device in sqlite_writers(redvypr):
        database = device.custom_config.database
        if database.storage == 'file' and database.append_to_file:
            return os.path.abspath(database.filepath)
    return os.path.join(redvypr.project.folder, *project.DATABASE.split('/')) if redvypr.project else None


def sqlite_writers(redvypr) -> list:
    """The devices which write into a SQLite database."""
    return [e['device'] for e in redvypr.devices
            if hasattr(getattr(e['device'].custom_config, 'database', None), 'append_to_file')]


def use_database(redvypr, path: str, move: bool = True, writer=None) -> bool:
    """
    New events are saved into this SQLite database from now on, at once and also while nothing is recorded. It can be
    the one the data are written into: writer, a device of sqlite_writers(), writes into it from its next start on. move:
    all existing events go there as well, and out of their libraries. Returns True if the writer has to be started again.
    """
    path = os.path.abspath(path)
    for device in sqlite_writers(redvypr):
        if os.path.isfile(path) and device.thread_running() and device.custom_config.database.storage == 'memory' and \
                not metadata_sources.is_database(path):
            raise ValueError(f'{device.name} can be writing {path} from its memory, stop it first')     # would replace it
    path = next((p for p in redvypr.metadata_libraries if stations.same_path(p, path)), path)
    if path not in redvypr.metadata_libraries:
        if not metadata_sources.is_database(path):
            metadata_sources.create_database(path, itemtypes=[Event.ITEMTYPE])
        redvypr.load_metadata_library(path)
    choose_library(redvypr, path)
    if move:
        owners = {e.address: redvypr.library_of(e.address) for e in of_redvypr(redvypr)}
        moving = [address for address, library in owners.items() if library != path]
        if moving:
            redvypr.set_entries_library(moving, path)
        if set(moving) & set(redvypr.library_unsaved()):
            raise OSError(f'The events could not be written into {path}, they are still in their libraries')
        for library in {owners[address] for address in moving} - {None}:
            redvypr.save_metadata_library(library)
    if writer is None:
        return False
    database = writer.custom_config.database
    if stations.same_path(database.filepath, path) and database.storage == 'file' and database.append_to_file:
        return False
    project.write_into(database, path)
    from redvypr import project_files
    project_files.config_changed(writer)
    return writer.thread_running()


# --- events at stations -------------------------------------------------------------

def link_station(event: Event, station: typing.Optional[stations.Station]) -> Event:
    """
    The event at a station (None: at no one). The position of the station is copied: it stays
    correct if the station is moved or removed later.
    """
    lat, lon = station.position if station is not None and station.position is not None else (None, None)
    return event.model_copy(update={'station': station.id if station is not None else None,
                                    'station_lat': lat, 'station_lon': lon})


def distance_to_station(event: Event) -> typing.Optional[float]:
    """Distance of the start of an event from the planned position of its station [m]."""
    if event.position is None or event.station_lat is None or event.station_lon is None:
        return None
    return geodesy.distance_course(event.station_lat, event.station_lon, *event.position)[0]


def nearest_station(found: typing.Iterable[stations.Station], position) -> tuple:
    """(station, distance [m]) of the station next to a position (lat, lon), (None, None) without stations."""
    distances = [(geodesy.distance_course(*position, *s.position)[0], i, s) for i, s in enumerate(found)
                 if s.position is not None]
    if not distances:
        return None, None
    distance, _i, station = min(distances)
    return station, distance


def by_station(found: typing.Iterable[Event]) -> dict:
    """{name of the station: [its events]} in the order of the events."""
    out = {}
    for event in found:
        if event.station:
            out.setdefault(event.station, []).append(event)
    return out


def event_state(event) -> str:
    """'planned' (without a start and an end), 'running' or 'done'."""
    return 'running' if event.running else 'done' if event.tend is not None else 'planned'


def values_text(event) -> str:
    """The measured values of an event in one line. The position only if it was old."""
    out = []
    for name, entry in (event.values or {}).items():
        old = f'{geodesy.format_duration(entry["age"])} old' if entry.get('age', 0) > OLD else ''
        if name != live_values.POSITION:
            out.append(f'{name} {live_values.format_value(entry.get("value"), entry.get("unit"))}' + (f' ({old})' if old else ''))
        elif old:
            out.append(f'{name} {old}')
    return ', '.join(out)


# --- measurements: periods with datastreams which belong together ------------------------

def contact_name(contact) -> str:
    if not isinstance(contact, dict):       # only a name
        return str(contact)
    return contact.get('name') or ' '.join(filter(None, (contact.get('first_name'), contact.get('last_name'))))


def last_measurement(found: typing.Iterable[Event]) -> typing.Optional[Event]:
    """The latest measurement with datastreams."""
    found = [e for e in found if e.eventtype == MEASUREMENT and e.datastreams]
    return max(found, key=lambda e: (e.tstart or e.tcreated).timestamp() if e.tstart or e.tcreated else 0, default=None)


def measurement_defaults(found, datastreams=None) -> tuple:
    """(datastreams, contacts, name of the last one) for a new measurement: of the last one, else these datastreams."""
    last = last_measurement(found)
    if last is None:
        return dict(datastreams or {}), None, None
    return dict(last.datastreams), last.contacts, last.name or str(last.num)


def start_measurement(redvypr, live=None, datastreams=None, library=None, position=None, **fields) -> tuple:
    """
    Writes a measurement which starts now, with the datastreams and contacts of the last one. live: LiveValues, for
    the position and values now. datastreams: for the first one, default: the ones of live.
    position: (latitude, longitude), addresses which replace the position of the last one. Returns (event, name of
    the measurement the datastreams are of or None).
    """
    now = datetime.datetime.now(datetime.timezone.utc)
    found = of_redvypr(redvypr)
    if datastreams is None and live is not None:
        datastreams = live.config.named()
    datastreams, contacts, source = measurement_defaults(found, datastreams)
    if position is not None and not any(live_values.same_stream(position[0], a) for a in datastreams.values()):
        datastreams.update(Latitude=str(position[0]), Longitude=str(position[1]))
    if live is not None:
        fields = {**_now_fields(live, now), **fields}
    number = next_number(found)
    event = new_event(**{'num': number, 'name': f'Measurement {number}', 'eventtype': MEASUREMENT, 'tcreated': now, 'tstart': now,
                         'datastreams': datastreams or None, 'contacts': contacts, **fields})
    return add(redvypr, event, library=library), source


def running_measurements(found: typing.Iterable[Event]) -> typing.List[Event]:
    return [e for e in found if e.eventtype == MEASUREMENT and e.running]


def during(found: typing.Iterable[Event], measurement: Event) -> typing.List[Event]:
    """The events which started during a measurement, without other measurements."""
    if measurement.tstart is None:
        return []
    return [e for e in found if e.eventtype != MEASUREMENT and e.tstart is not None and e.tstart >= measurement.tstart
            and (measurement.tend is None or e.tstart <= measurement.tend)]


def measurements_by_event(found: typing.Iterable[Event]) -> dict:
    """{id of an event: names of the measurements during which it started}."""
    found, out = list(found), {}
    for measurement in found:
        if measurement.eventtype == MEASUREMENT:
            for event in during(found, measurement):
                out.setdefault(event.id, []).append(measurement.name or str(measurement.num))
    return out


def live_devices(redvypr) -> list:
    """The devices 'event', they have the chosen datastreams with their latest values."""
    return [entry['device'] for entry in redvypr.devices if hasattr(entry['device'], 'live_values')]


def position_now(redvypr, event: Event, more=()) -> typing.Optional[tuple]:
    """
    The position for the end of an event: of the datastreams it was created with, if it is up to date.
    more: entries like the ones of a snapshot, e.g. of the tracks of a map.
    """
    used = ((event.values or {}).get(live_values.POSITION) or {}).get('address')
    entries = list(more) + [d.live_values.snapshot().get(live_values.POSITION) for d in live_devices(redvypr)]
    return next((tuple(e['value']) for e in entries if e and used and e['address'] == used and e['age'] <= OLD), None)


def _now_fields(live, now) -> dict:
    lat, lon = live.position()[0] or (None, None)
    return {'lat': lat, 'lon': lon, 'values': live.snapshot(now.timestamp()) or None}


def create_now(redvypr, live=None, eventtype='generic', library=None, **fields) -> Event:
    """Writes an event of this moment, with the latest position and values of live (LiveValues). fields: others, they win."""
    now = datetime.datetime.now(datetime.timezone.utc)
    number = next_number(of_redvypr(redvypr))
    event = new_event(**{'num': number, 'name': f'Event {number}', 'eventtype': eventtype or 'generic', 'tcreated': now,
                         'tstart': now, 'tend': now, **(_now_fields(live, now) if live is not None else {}), **fields})
    return add(redvypr, event, library=library)


def station_state(found: typing.Iterable[Event]) -> str:
    """'running' (an event has started and not ended), 'done' (one has ended) or 'open', of the events of a station."""
    found = list(found)
    if any(e.running for e in found):
        return 'running'
    return 'done' if any(e.tend is not None for e in found) else 'open'


def start_at_station(redvypr, station: stations.Station, position=None, platform=None, library=None) -> Event:
    """Writes a new event which starts now at a station. position: (lat, lon) of the ship, platform: its name."""
    lat, lon = position or (None, None)
    now = datetime.datetime.now(datetime.timezone.utc)
    eventtype = station.station_type if station.station_type in EVENT_TYPES else 'station'
    number = next_number(of_redvypr(redvypr))
    event = new_event(num=number, name=f'{station.id} {number}', eventtype=eventtype, tcreated=now, tstart=now, lat=lat, lon=lon,
                      platform=platform)
    return add(redvypr, link_station(event, station), library=library)


def finish(redvypr, event: Event, position=None) -> Event:
    """Ends an event now. position: (lat, lon) of the ship."""
    lat, lon = position or (None, None)
    return add(redvypr, event.model_copy(update={'tend': datetime.datetime.now(datetime.timezone.utc),
                                                 'lat_end': lat, 'lon_end': lon}))
