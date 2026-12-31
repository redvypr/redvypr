"""
Events: things which happened at a time and a place (CTD casts, deployments of moorings, notes, ...) as
items of the type 'event' in the metadata (see redvypr.items). They are saved in item libraries.
"""
import datetime
import typing
import uuid as uuid_module

import pydantic

from redvypr import items as redvypr_items
from redvypr import stations

EVENT_TYPES = ('measurement', 'station', 'generic', 'mooring', 'calibration')


@redvypr_items.register_item_type
class Event(redvypr_items.Item):
    """
    An event. The id is made of the time of its creation and the uuid, so events of several computers
    do not get the same one; 'num' and 'name' are for humans.
    """
    ITEMTYPE: typing.ClassVar[str] = 'event'
    REVISION: typing.ClassVar[int] = 1
    num: int = pydantic.Field(default=0, description='Event number')
    eventtype: str = pydantic.Field(default='generic', description='e.g. station, mooring, measurement')
    tstart: typing.Optional[datetime.datetime] = pydantic.Field(default=None, description='Start')
    tend: typing.Optional[datetime.datetime] = pydantic.Field(default=None, description='End, None: not finished')
    lat: typing.Optional[float] = pydantic.Field(default=None, ge=-90, le=90,
                                                 description='Latitude at the start [degrees, north is positive]')
    lon: typing.Optional[float] = pydantic.Field(default=None, ge=-360, le=360,
                                                 description='Longitude at the start [degrees, east is positive]')
    tcreated: typing.Optional[datetime.datetime] = pydantic.Field(default=None)
    tmodified: typing.Optional[datetime.datetime] = pydantic.Field(default=None)
    contacts: typing.Optional[list] = pydantic.Field(default=None, description='Persons')
    datastreams: typing.Optional[dict] = pydantic.Field(default=None, description='Datastreams of the event')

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


def create_library(redvypr, path: str, name=None) -> str:
    """Creates and loads an empty library for events only."""
    return redvypr.create_metadata_library(path, itemtypes=[Event.ITEMTYPE], name=name)


def next_number(events: typing.Iterable[Event]) -> int:
    return max((e.num for e in events), default=0) + 1


def add(redvypr, event: Event, library=None) -> Event:
    """Writes a new or changed event. library: for a new one, default: active_library()."""
    event = event.model_copy(update={'tmodified': datetime.datetime.now(datetime.timezone.utc)})
    redvypr.add_items([event], library=library or active_library(redvypr))
    return event


def active_library(redvypr) -> typing.Optional[str]:
    """The library for new events: the one chosen in a device 'event', else the first one with events."""
    found = libraries(redvypr)
    for entry in redvypr.devices:
        chosen = getattr(getattr(entry['device'], 'custom_config', None), 'event_library', None)
        for path in found:
            if stations.same_path(path, chosen):
                return path
    return found[0] if found else None
