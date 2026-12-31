"""
Stations: named positions (planned CTD casts, moorings, waypoints, ...) as items of the type
'station' in the metadata (see redvypr.items). They are saved in item libraries, usually in a library
made for stations only.
"""
import copy
import time
import typing

import pydantic

from redvypr import items as redvypr_items
from redvypr import metadata_sources

STATION_TYPES = ('CTD', 'mooring', 'waypoint', 'sample', 'port')


@redvypr_items.register_item_type
class Station(redvypr_items.Item):
    """A named position. The id is the name shown on a map."""
    ITEMTYPE: typing.ClassVar[str] = 'station'
    REVISION: typing.ClassVar[int] = 1
    lat: typing.Optional[float] = pydantic.Field(default=None, ge=-90, le=90,
                                                 description='Latitude [degrees, north is positive]')
    lon: typing.Optional[float] = pydantic.Field(default=None, ge=-360, le=360,
                                                 description='Longitude [degrees, east is positive]')
    depth: typing.Optional[float] = pydantic.Field(default=None, description='Water depth [m], positive')
    station_type: typing.Optional[str] = pydantic.Field(default=None, description='e.g. CTD, mooring, waypoint')
    group: typing.Optional[str] = pydantic.Field(default=None, description='e.g. a cruise or a transect')
    sequence: typing.Optional[int] = pydantic.Field(default=None, description='Order in the group')

    @property
    def position(self) -> typing.Optional[tuple]:
        return None if self.lat is None or self.lon is None else (self.lat, self.lon)


def new_station(station_id: str, lat: float, lon: float, **fields) -> Station:
    """A station; the registered type is used (it may have further fields). ItemError, ValidationError."""
    station_id = str(station_id).strip()
    redvypr_items.make_ref(Station.ITEMTYPE, station_id)        # checks the name
    return redvypr_items.get_item_type(Station.ITEMTYPE).model_validate(
        dict(fields, id=station_id, lat=lat, lon=lon))


def in_storage(storage: dict) -> typing.List[Station]:
    """The stations of a metadata storage which have a position, valid now, in the order of their names."""
    storage = {a: entries for a, entries in storage.items()
               if (redvypr_items.parse_item_address(a) or ('',))[0] == Station.ITEMTYPE}
    return [s for s in redvypr_items.list_items(storage, Station.ITEMTYPE)
            if isinstance(s, Station) and s.position is not None]


def of_redvypr(redvypr) -> typing.List[Station]:
    """The stations of a redvypr instance. Only their part of the metadata is copied."""
    storage = {}
    for _i in range(5):
        try:
            metadata = redvypr.deviceinfo_all.get('metadata', {})
            storage = {a: copy.deepcopy(metadata[a]) for a in list(metadata)
                       if f"'{Station.ITEMTYPE}'" in a and a in metadata}
            break
        except (RuntimeError, KeyError):        # changed by the distribution thread while copying
            time.sleep(0.001)
    return in_storage(storage)


def libraries(redvypr) -> list:
    """The loaded libraries made for stations, then the ones which contain stations."""
    made_for, others = [], []
    for path in redvypr.metadata_libraries:
        if Station.ITEMTYPE in (metadata_sources.library_itemtypes(path) or []):
            made_for.append(path)
        elif any((redvypr_items.parse_item_address(a) or ('',))[0] == Station.ITEMTYPE
                 for a in redvypr.library_addresses(path) if f"'{Station.ITEMTYPE}'" in a):
            others.append(path)
    return made_for + others


def create_library(redvypr, path: str, name=None) -> str:
    """Creates and loads an empty library for stations only."""
    return redvypr.create_metadata_library(path, itemtypes=[Station.ITEMTYPE], name=name)


def conflicts(old: typing.Iterable[Station], new: typing.Iterable[Station], least=1.0) -> list:
    """[(old, new, distance)] of the stations of the same name whose positions differ by more than least [m]."""
    from redvypr import geodesy
    known = {s.id: s for s in old}
    out = []
    for station in new:
        other = known.get(station.id)
        if other is not None:
            distance = geodesy.distance_course(*other.position, *station.position)[0]
            if distance > least:
                out.append((other, station, distance))
    return out
