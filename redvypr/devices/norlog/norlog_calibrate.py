"""
norlog_calibrate: converts the ADC data of a norlog into units with the items and calibrations of the
metadata (design note doc/source/design_items.rst, "Conversion into units") and publishes them in an
own datastream.

The packets of the ADC sensors of a norlog (packetid = sensor name, e.g. ``adc_brd``; the fields are the
channels ``hf0``, ``ntc0``, ... in V or as ratio, ``<channel>_raw`` and, if the device has a calibration,
``<channel>_cal``) are taken as they are; the norlog and its calibrations on the device are not touched.

For every channel and the time of the packet:

1. the item tree gives the sensor in the slot of the channel (``hf0`` of the breakout board on the norlog
   that has the ``deviceid`` of the packet) and the board (``items.get_items()``),
2. the measuring circuit gives the scale (``R1`` of the board for an NTC, setup profile of the norlog),
3. the calibration of the sensor (serial number) valid at the time of the packet converts the value
   (``item_calibration.apply_calibration()``).

The result is published as packet ``<packetid>_conv`` (e.g. ``adc_brd_conv``) of the same device and
deviceid with the channels in their units (``hf0`` in W/m2, ``ntc0`` in degC), with the time of the input
packet. Channels without a sensor in their slot or without a calibration are not published.

Because the time of the packet decides, replayed data (SD card, SQLite) are converted with the state of
their time ("reconstruct at date"). The items and calibrations are those of the metadata of this redvypr
instance when the device is started: restart the device after a change.
"""

import bisect
import datetime
import logging
import numbers
import sys
import time
import typing

import numpy as np
import pydantic

import redvypr.items as ritems
import redvypr.metadata as redvypr_metadata
from redvypr.device import RedvyprDevice
from redvypr.redvypr_address import RedvyprAddress
from redvypr.redvypr_datadict import check_for_command, create_redvypr_dict
from redvypr.devices.sensors.calibration import item_calibration
from redvypr.devices.norlog import norlog_items  # noqa: registers the item types

logging.basicConfig(stream=sys.stderr)
logger = logging.getLogger('redvypr.device.norlog_calibrate')
logger.setLevel(logging.INFO)

redvypr_devicemodule = True

UTC = datetime.timezone.utc
# metadata keys the conversion needs besides the items: calibrations, setup profile, explicit item assignments
METADATA_KEYS = ('calibration', 'setup', 'items')
# fields of a packet that are no channels
SKIP_SUFFIXES = ('_raw', '_cal')


class DeviceBaseConfig(pydantic.BaseModel):
    publishes: bool = True
    subscribes: bool = True
    description: str = 'Converts the ADC data of a norlog into units with its items and calibrations'


class DeviceCustomConfig(pydantic.BaseModel):
    inputs: typing.List[str] = pydantic.Field(
        default=["@i:'adc_brd'", "@i:'adc_hfm'"],
        description='Redvypr addresses of the ADC packets of the norlogs (packetid = sensor name)')
    packetid_suffix: str = pydantic.Field(
        default='_conv', description='The converted data have the packetid <input packetid><suffix>')
    # runtime only (not saved): items, calibrations and setup profiles of the metadata, filled by thread_start()
    library_metadata: dict = pydantic.Field(default={}, exclude=True)


def _t_of(data: dict) -> float:
    try:
        return float(data['_redvypr']['t'])
    except Exception:
        pass
    try:
        return float(data['t'])
    except Exception:
        return time.time()


def _numeric(value):
    """The value as float array (0 or 1 dimensional), None if it is no number."""
    if isinstance(value, (bool, str, bytes)) or value is None:
        return None
    try:
        arr = np.asarray(value, dtype=float)
    except Exception:
        return None
    return arr if arr.ndim <= 1 else None


class Converter:
    """
    The conversion, independent of redvypr devices: storage = metadata storage {address: [entries]} with
    the items, calibrations and setup profiles.
    """

    def __init__(self, storage: dict, calibrations: typing.Optional[list] = None, packetid_suffix: str = '_conv'):
        self.storage = storage
        self.calibrations = item_calibration.calibrations_from_metadata(storage) if calibrations is None \
            else list(calibrations)
        self.suffix = packetid_suffix
        # the state (items, calibrations) is constant between two of these times: cache per interval
        self.bounds = item_calibration.change_times(storage, self.calibrations, float('-inf'), float('inf'))
        self._found = {}
        self._reported = set()          # channels whose problems were logged
        self._units = {}                # (deviceid, packetid, channel) -> unit published as metadata

    def _items(self, address: RedvyprAddress, key, t: float):
        ckey = key + (bisect.bisect_right(self.bounds, t),)
        found = self._found.get(ckey)
        if found is None:
            found = ritems.get_items(self.storage, address, at_time=datetime.datetime.fromtimestamp(t, UTC))
            self._found[ckey] = found
        return found, ckey

    def convert(self, data: dict) -> typing.List[dict]:
        """
        The packets that result from a datapacket of a norlog ADC: [] if no channel could be converted,
        else [metadata packet (only if a unit is new), data packet].
        """
        header = data.get('_redvypr') or {}
        packetid = header.get('packetid')
        if packetid is None:
            return []
        t = _t_of(data)
        out_packetid = f'{packetid}{self.suffix}'
        fields = {k: header.get(k) for k in ('device', 'deviceid', 'sensorid', 'packetid') if header.get(k) is not None}
        values, units = {}, {}
        for key, raw in data.items():
            if not isinstance(key, str) or key.startswith('_') or key == 't' or key.endswith(SKIP_SUFFIXES):
                continue
            arr = _numeric(raw)
            if arr is None:
                continue
            try:
                address = RedvyprAddress(datakey=key, **fields)
                found, ckey = self._items(address, (header.get('device'), header.get('deviceid'),
                                                    header.get('sensorid'), packetid, key), t)
            except Exception:
                logger.debug('no items for %s', key, exc_info=True)
                continue
            if 'sensor' not in found:
                continue
            res = item_calibration.apply_calibration(self.storage, address, arr if arr.ndim else float(arr),
                                                     at_time=datetime.datetime.fromtimestamp(t, UTC),
                                                     calibrations=self.calibrations, found=found)
            if res.value is None:
                if ckey not in self._reported:
                    self._reported.add(ckey)
                    logger.info('%s not converted: %s', key, '; '.join(res.problems))
                continue
            values[key] = res.value.tolist() if isinstance(res.value, np.ndarray) else float(res.value)
            units[key] = res.unit
        if not values:
            return []
        packets = []
        new_units = {k: u for k, u in units.items()
                     if u and self._units.get((header.get('deviceid'), packetid, k)) != u}
        if new_units:
            meta = create_redvypr_dict(device=header.get('device'), deviceid=header.get('deviceid'),
                                       sensorid=header.get('sensorid'), packetid=out_packetid)
            for key, unit in new_units.items():
                maddr = RedvyprAddress(datakey=key, packetid=out_packetid,
                                       **{k: v for k, v in fields.items() if k != 'packetid'})
                meta = redvypr_metadata.add_metadata2datapacket(meta, address=maddr, metakey='unit', metadata=unit)
                self._units[(header.get('deviceid'), packetid, key)] = unit
            packets.append(meta)
        packets.append(create_redvypr_dict(data=values, device=header.get('device'), deviceid=header.get('deviceid'),
                                           sensorid=header.get('sensorid'), packetid=out_packetid, tu=t))
        return packets


def start(device_info, config=None, dataqueue=None, datainqueue=None, statusqueue=None):
    config = DeviceCustomConfig.model_validate(config or {})
    converter = Converter(config.library_metadata, packetid_suffix=config.packetid_suffix)
    logger.info('norlog_calibrate: %d calibrations, %d metadata addresses',
                len(converter.calibrations), len(config.library_metadata))
    while True:
        data = datainqueue.get(block=True)
        if data is None:
            continue
        if check_for_command(data, thread_uuid=device_info['thread_uuid']) == 'stop':
            break
        try:
            for packet in converter.convert(data):
                dataqueue.put(packet)
        except Exception:
            logger.info('could not convert a packet', exc_info=True)


class Device(RedvyprDevice):
    """norlog_calibrate device"""

    def update_subscriptions(self):
        self.unsubscribe_all()
        for address in self.custom_config.inputs:
            self.subscribe_address(address)

    def item_metadata(self) -> dict:
        """The part of the metadata of this instance the conversion needs: items, calibrations, setup profiles."""
        storage = self.redvypr._copy_metadata()
        item_addresses = {a for addrs in ritems.item_keys(storage).values() for a in addrs}
        out = {}
        for address, entries in storage.items():
            if address in item_addresses:
                out[address] = entries
                continue
            keep = [e for e in entries or [] if isinstance(e, dict) and e.get('key') in METADATA_KEYS]
            if keep:
                out[address] = keep
        return out

    def thread_start(self, config=None):
        """The items and calibrations are taken from the metadata of this instance at the start."""
        if config is None and self.custom_config is not None:
            self.update_subscriptions()
            config = self.custom_config.model_dump()
            config['library_metadata'] = self.item_metadata()
        return super().thread_start(config=config)
