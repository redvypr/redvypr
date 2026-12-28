"""
Sensor definitions
"""
import typing
import datetime
import pydantic
import struct
import re
import sys
import numpy
import copy
import logging
import yaml
from redvypr.redvypr_datadict import create_redvypr_dict as redvypr_create_datadict, RedvyprDatadict
from redvypr.metadata import add_metadata2datapacket
from redvypr.redvypr_address import RedvyprAddress


logging.basicConfig(stream=sys.stderr)
logger = logging.getLogger('redvypr.device.sensor_definitions')
logger.setLevel(logging.DEBUG)

def decode_utf8(byte_string):
    return byte_string.decode('utf-8')


def array(byte_string):
    return numpy.fromstring(byte_string,sep=',').tolist()

#: Types of fields that are converted from text, others are struct formats
TEXT_TYPES = {'str': decode_utf8, 'int': int, 'float': float, 'array': array}


def nmea_coordinate(value: str, hemisphere: str) -> float:
    """(d)ddmm.mmmm and N, S, E or W -> degrees, north and east positive."""
    sign = {'N': 1, 'E': 1, 'S': -1, 'W': -1}[hemisphere]
    minutes = (value.index('.') if '.' in value else len(value)) - 2
    return sign * (float(value[:minutes]) + float(value[minutes:]) / 60)


def nmea_time(date: str, time_of_day: str) -> float:
    """ddmmyy and hhmmss(.ss) in UTC -> unix time."""
    fmt = '%d%m%y %H%M%S.%f' if '.' in time_of_day else '%d%m%y %H%M%S'
    t = datetime.datetime.strptime(date + ' ' + time_of_day, fmt)
    return t.replace(tzinfo=datetime.timezone.utc).timestamp()


#: Types of fields that are computed from other fields (source)
COMPUTED_TYPES = {'nmea_coordinate': nmea_coordinate, 'nmea_time': nmea_time}

#: Python expressions of older configurations (calibration_python_str) and the fields that replace them
_OLD_LAT = ('(float(data_packet["latstr"][0:2])+float(data_packet["latstr"][2:])/60)'
            '*(float(data_packet["NS"]=="N")-float(data_packet["NS"]=="S"))')
_OLD_LON = '(float(data_packet["lonstr"][0:3])+float(data_packet["lonstr"][3:])/60)'
_OLD_EXPRESSIONS = {
    _OLD_LAT: ('nmea_coordinate', ['latstr', 'NS']),
    _OLD_LON + '*(float(data_packet["EW"]=="E")-float(data_packet["EW"]=="W"))': ('nmea_coordinate', ['lonstr', 'EW']),
    # this one had the wrong sign
    _OLD_LON + '*(float(data_packet["EW"]=="W")-float(data_packet["EW"]=="E"))': ('nmea_coordinate', ['lonstr', 'EW']),
    'dateutil.parser.parse(data_packet["date"] + " " + data_packet["time"] + "UTC",yearfirst=False).timestamp()':
        ('nmea_time', ['date', 'time']),
}



class FieldDefinition(pydantic.BaseModel):
    """
    One value of a sensor: the regex group (or computed value) with the same name.

    Additional entries are kept and, as unit and description, become metadata.
    """
    model_config = pydantic.ConfigDict(extra='allow')

    type: typing.Optional[str] = pydantic.Field(
        default=None, description='str, int, float, array or a struct format for binary data, e.g. "<h" '
                                  '(https://docs.python.org/3/library/struct.html), or nmea_coordinate / '
                                  'nmea_time computed from source')
    source: typing.Optional[typing.List[str]] = pydantic.Field(
        default=None, description='Fields a computed value is made of: [value, N/S/E/W] or [date, time]')
    unit: typing.Optional[str] = pydantic.Field(default=None, description='Unit of the value, after scale')
    description: typing.Optional[str] = pydantic.Field(default=None)
    scale: typing.Optional[float] = pydantic.Field(default=None, description='Fixed factor of the raw value')
    result: typing.Optional[str] = pydantic.Field(
        default=None, description='Datakey of the scaled value. Default: replaces the raw value')

    @pydantic.model_validator(mode='before')
    @classmethod
    def _from_type_name(cls, data):
        return {'type': data} if isinstance(data, str) else data

    @pydantic.model_validator(mode='after')
    def _check(self):
        if self.type in COMPUTED_TYPES:
            if self.source is None or len(self.source) != 2:
                raise ValueError('Type "{}" needs two entries in source'.format(self.type))
        elif self.type is not None:
            if self.type.lower() in TEXT_TYPES:
                self.type = self.type.lower()
            else:
                try:
                    struct.calcsize(self.type)
                except struct.error:
                    raise ValueError('Unknown type "{}"'.format(self.type))
        if self.result is not None and self.scale is None:
            raise ValueError('"result" is the datakey of the scaled value, it needs "scale"')
        return self

    @pydantic.model_serializer(mode='wrap')
    def _without_empty(self, handler):
        return {k: v for k, v in handler(self).items() if v is not None}

    def convert(self, raw):
        """The value of the regex group. Text that cannot be converted gives None."""
        if self.type in TEXT_TYPES:
            try:
                return TEXT_TYPES[self.type](raw)
            except Exception:
                return None
        value = struct.unpack(self.type, raw)
        return value[0] if len(value) == 1 else value

    def scaled(self, value):
        if isinstance(value, (list, tuple)):
            return (numpy.asarray(value, dtype=float) * self.scale).tolist()
        return value * self.scale

    def metadata(self, name) -> dict:
        """{datakey: metadata} of this field"""
        info = {k: v for k, v in self.model_dump().items() if k not in ('type', 'source', 'unit', 'scale', 'result')}
        out = {name: info}
        if self.unit is not None:
            # The unit belongs to the scaled value
            out.setdefault(self.result or name, {})['unit'] = self.unit
        return {k: v for k, v in out.items() if v}


def _fields_of_old_configuration(data: dict) -> dict:
    """
    Sensors described the values in binary_format, str_format, datakey_metadata,
    calibrations_raw and calibration_python_str: translates these entries into fields.
    Python expressions are not evaluated any more, only the known NMEA ones are replaced.
    """
    fields = {}
    for key in ('binary_format', 'str_format'):
        for name, datatype in (data.pop(key, None) or {}).items():
            fields.setdefault(name, {})['type'] = datatype
    for name, metadata in (data.pop('datakey_metadata', None) or {}).items():
        fields.setdefault(name, {}).update({k: v for k, v in metadata.items() if k in ('unit', 'description')
                                            or k not in FieldDefinition.model_fields})
    for name, calibration in (data.pop('calibrations_raw', None) or {}).items():
        if isinstance(calibration, pydantic.BaseModel):
            calibration = calibration.model_dump()
        if calibration.get('calibration_type') != 'linearfactor':
            logger.warning('Sensor "{}": the calibration of "{}" in calibrations_raw is not a factor and is '
                           'ignored, use a calibration assignment of the device.'.format(data.get('name'), name))
            continue
        field = fields.setdefault(name, {})
        field['scale'] = calibration.get('coeff', 1.0)
        if calibration.get('unit') not in (None, 'NA'):
            field['unit'] = calibration['unit']
        result = calibration.get('datakey_result')
        if result and result != name:
            field['result'] = result
    fields.update(data.get('fields') or {})
    for name, expression in (data.pop('calibration_python_str', None) or {}).items():
        known = _OLD_EXPRESSIONS.get(str(expression).split('\n')[0])
        if known is None:
            logger.warning('Sensor "{}": the Python expression of "{}" is not supported any more and is '
                           'ignored.'.format(data.get('name'), name))
            continue
        field = fields.get(name) or {}
        if isinstance(field, pydantic.BaseModel):
            field = field.model_dump()
        fields[name] = dict(field, type=known[0], source=list(known[1]))
    return fields


class Sensor(pydantic.BaseModel):
    """
    Description of a sensor: a regular expression splits the data of the datastream, every named
    group is a value, fields says how to convert it.

    Calibrations are not applied by the sensor, but by the calibration assignments of the device.
    """
    name: str = pydantic.Field(default='sensor')
    description: str = pydantic.Field(default='Sensor')
    example_data: typing.Union[None,bytes, str] = pydantic.Field(default=None)
    datastream: RedvyprAddress = pydantic.Field(default=RedvyprAddress('@'))
    regex_split: bytes = pydantic.Field(default=b'', description='Regex expression to split a binary string')
    fields: typing.Dict[str, FieldDefinition] = pydantic.Field(
        default={}, description='The values, e.g. {"np": "int", "adc": {"type": "<h", "scale": 0.1, "unit": "V"}}')
    packetid_format: typing.Optional[str] = pydantic.Field(default=None,description='Format of the packetid of the datapacket')
    device_format: typing.Optional[str] = pydantic.Field(default=None,
                                                           description='Format of the device of the datapacket')

    @pydantic.model_validator(mode='before')
    @classmethod
    def _read_old_configuration(cls, data):
        if not isinstance(data, dict):
            return data
        data = dict(data)
        if data.get('calibrations'):
            logger.warning('Sensor "{}": calibrations within a sensor are not supported any more and are '
                           'ignored, use the calibration assignments of the device.'.format(data.get('name')))
        if any(k in data for k in ('binary_format', 'str_format', 'datakey_metadata', 'calibrations_raw',
                                  'calibration_python_str')):
            data['fields'] = _fields_of_old_configuration(data)
        return data

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.__rdatastream__ = RedvyprAddress(self.datastream)

    def create_metadata_datapacket(self, device=None, packetid=None):
        """
        Creates a datapacket with the metadata information
        :return:
        """
        funcname = __name__ + '.create_metadata_datapacket():'
        if device is None:
            device = self.name

        data_packet = redvypr_create_datadict(device=device, packetid=packetid)
        flag_metadata = False
        address = RedvyprAddress(device=device, packetid=packetid)
        for name, field in self.fields.items():
            for datakey, metadata in field.metadata(name).items():
                flag_metadata = True
                data_packet = add_metadata2datapacket(data_packet, address=address, metadict={datakey: metadata})

        if flag_metadata:
            return data_packet
        else:
            return None
    def datapacket_process(self, data, datakey=None):
        """
        Processes a redvypr datapacket.
        :param data:
        :return:
        """
        #print('Hallo data', data)
        #print('address',self.__rdatastream__)
        flag_data = False
        if datakey is None:
            if self.__rdatastream__.matches(data):
                binary_data = self.__rdatastream__(dict(data))
                flag_data = True
        else:
            binary_data = data[datakey]
            flag_data = True

        if flag_data:
            #print('Processing data',data)

            #print('Binary data', binary_data)
            data_packets = self.binary_process(binary_data, datapacket_orig=data)
            #print('data packets',data_packets)
            for data_packet in data_packets:
                if 't' not in data_packet.keys():
                    data_packet['t'] = data['t']

            if len(data_packets) > 0:
                return data_packets

        return None

    def binary_process(self, binary_stream, datapacket_orig):
        """

        """
        rematches = self.binary_split(binary_stream)
        data_packets = []
        #print('Rematches',rematches)
        # Loop over all split raw string packages
        for rematch in rematches:
            data_packet = redvypr_create_datadict(device=self.name)
            flag_data = False
            #print('Processing match', rematch)
            #print('Variables found', rematch.groupdict())
            redict = rematch.groupdict()
            for keyname, raw in redict.items():
                field = self.fields.get(keyname)
                if field is not None and field.type is not None and field.type not in COMPUTED_TYPES:
                    data_packet[keyname] = field.convert(raw)
                    flag_data = True

            # Values computed from other values
            for keyname, field in self.fields.items():
                if field.type in COMPUTED_TYPES:
                    try:
                        data_packet[keyname] = COMPUTED_TYPES[field.type](*(data_packet[k] for k in field.source))
                    except Exception:
                        logger.debug('Could not compute "{}"'.format(keyname), exc_info=True)

            # Fixed factors
            for keyname, field in self.fields.items():
                if field.scale is not None and data_packet.get(keyname) is not None:
                    data_packet[field.result or keyname] = field.scaled(data_packet[keyname])

            # Check for packetid
            if self.packetid_format is not None:
                # Define variables that can be used for the packetid, see RMC as an example
                datapacket_orig_dict = {}
                datapacket_orig_dict['packetid_rawdata'] = datapacket_orig['_redvypr']['packetid']
                datapacket_orig_dict['publisher_rawdata'] = datapacket_orig['_redvypr']['publisher']
                datapacket_orig_dict['device_rawdata'] = datapacket_orig['_redvypr']['device']
                try:
                    packetidstr = self.packetid_format.format(**data_packet, **datapacket_orig_dict)
                    data_packet['_redvypr']['packetid'] = packetidstr
                except:
                    logger.warning('Could not create an packetidstr:',exc_info=True)
            else:
                packetidstr = self.name
                data_packet['_redvypr']['packetid'] = packetidstr

            # Change the device str of the packet, if wished
            if self.device_format is not None:
                try:
                    devicestr = self.device_format.format(**data_packet,
                                                              **datapacket_orig_dict)
                    data_packet['_redvypr']['device'] = devicestr
                except:
                    logger.warning('Could not create an devicestr:', exc_info=True)


            #print('Test flag data',flag_data)
            if flag_data:
                data_packets.append(data_packet)

        #print('Data packets',data_packets)
        return data_packets

    def binary_split(self, binary_stream):
        """
        Splits the data into pieces
        :param binary_stream:
        :param sensors:
        :return:
        """

        regex = self.regex_split
        matches = []
        #print('Regex', regex, binary_stream)
        # rematch = re.search(regex, binary_stream)
        rematchiter = re.finditer(regex, binary_stream)
        rematch = [r for r in rematchiter]
        #print('rematch 1', rematch)
        return rematch



#: Former name of the class
BinarySensor = Sensor


# S4L (sam4log)
s4l_split = b'B\x00(?P<counter32>[\x00-\xFF]{4})(?P<adc16>[\x00-\xFF]{2})\n'
Vref = 3.0 # Reference voltage in V
S4LB = Sensor(name='S4LB', regex_split=s4l_split, datastream=RedvyprAddress('data@'),
              fields={'counter32': {'type': '<L', 'scale': 1 / 1024, 'unit': 's'},
                      'adc16': {'type': '<h', 'scale': Vref / 2 ** 15, 'unit': 'V'}})


# NMEA RMC
#https://de.wikipedia.org/wiki/NMEA_0183#Recommended_Minimum_Sentence_C_(RMC)
nmea_rmc_description = 'NMEA Recommended Minimum Sentence\nhttps://de.wikipedia.org/wiki/NMEA_0183#Recommended_Minimum_Sentence_C_(RMC)'
#nmea_rmc_split = b'\$[A-Z]+RMC,(?P<time>[0-9.]*),(?P<status>[A-Z]+),(?P<latdeg>[0-9]{2})(?P<latmin>[0-9.]+),(?P<NS>[NS]+),(?P<londeg>[0-9]{3})(?P<lonmin>[0-9.]+),(?P<EW>[EW]+),[0-9.]*,[0-9.]*,(?P<date>[0-9.]*),.*\n'
nmea_rmc_split = b'\$(?P<devid>[A-Z]+)RMC,(?P<time>[0-9.]+),(?P<status>[A-Z]+),(?P<latstr>[0-9.]*),(?P<NS>[NS]*),(?P<lonstr>[0-9.]*),(?P<EW>[EW]*),(?P<speed>[0-9.]*),(?P<course>[0-9.]*),(?P<date>[0-9.]+),(?P<magdev>[0-9.]*),(?P<magdevdir>[EW]*),(?P<crc>.*)\n'
nmea_rmc_fields = {'devid': 'str', 'time': {'type': 'str', 'unit': 'HHMMSS', 'description': 'GNSS in UTC'},
                   'date': 'str', 'latstr': 'str', 'lonstr': 'str', 'NS': 'str', 'EW': 'str',
                   'speed': 'float', 'course': 'float',
                   'lat': {'type': 'nmea_coordinate', 'source': ['latstr', 'NS'], 'unit': 'degN'},
                   'lon': {'type': 'nmea_coordinate', 'source': ['lonstr', 'EW'], 'unit': 'degE'},
                   't': {'type': 'nmea_time', 'source': ['date', 'time']}}
nmea_rmc_test1 = b'$GPRMC,162614.22,A,5230.5900,N,01322.3900,E,10.0,90.0,131006,1.2,E,A*13\r\n'
#nmea_rmc_test2 = b'$GPRMC,090413.788,V,,,,,,,310724,,,N*46\r\n'
nmea_rmc_test2 = b'$GPRMC,090413,V,,,,,,,310724,,,N*46\r\n'
nmea_rmc_packetid_format = 'RMC_{packetid_rawdata}_{publisher_rawdata}_{devid}'
NMEARMC = Sensor(name='NMEA0183_RMC', regex_split=nmea_rmc_split,
                       fields=nmea_rmc_fields,
                       description=nmea_rmc_description,
                       example_data=nmea_rmc_test1,
                       datastream=RedvyprAddress('data@'),
                       packetid_format=nmea_rmc_packetid_format)


# TAR (temperature array)
tar_b2_test1 = b'$FC0FE7FFFE155D8C,TAR,B2,36533.125000,83117,3498.870,3499.174,3529.739,3490.359,3462.923,3467.226,3480.077,3443.092,3523.642,3525.567,3509.492,3561.330,3565.615,3486.693,3588.670,3539.169,3575.104,3523.946,3496.343,3480.160,3531.045,3501.624,3497.010,3557.235,3479.952,3458.297,3523.052,3487.223,3571.087,3525.740,3580.928,3534.818\n'
#tar_b2_split = b'\$(?P<MAC>[A-F,0-9]+),TAR,B2,(?P<counter>[0-9.]+),(?P<np>[0.9]+),(?P<TAR>[0-9.]+,*)\n'
tar_b2_split = b'\$(?P<mac>.+),TAR,B2,(?P<counter>[0-9.]+),(?P<np>[0-9]+),(?P<TAR>.*)\n'
tar_b2_fields = {'mac': {'type': 'str', 'unit': 'mac64', 'description': 'mac of the sensor'},
                 'counter': 'float', 'np': {'type': 'int', 'unit': 'counter'},
                 'TAR': {'type': 'array', 'unit': 'Ohm'}}
tar_b2_packetid_format = 'TAR_B2_{mac}'
tar_b2_description = 'Temperature array NMEA like text format'
tar_b2 = Sensor(name='tar_b2', regex_split=tar_b2_split,
                       fields=tar_b2_fields,
                       description=tar_b2_description,
                       example_data=tar_b2_test1,
                       packetid_format=tar_b2_packetid_format,
                       datastream=RedvyprAddress('data@'))


# HF (Heatflow)
HF_test1 = b'$FC0FE7FFFE1567E3,HF,00000431.3125,108,-0.000072,2774.364,2782.398,2766.746\n'
HF_test2 = b'$FC0FE7FFFE1567E3,HF,00054411.3125,13603,0.000037,2780.217,2786.642,2774.316\n'
HF_split = b'\$(?P<mac>.+),HF,(?P<counter>[0-9.]+),(?P<np>[0-9]+),(?P<HF_V>[-,\+]*[0-9.]+),(?P<NTC_R>.*)\n'
HF_fields = {'mac': {'type': 'str', 'unit': 'mac64', 'description': 'Mac of the sensor'},
             'counter': 'float', 'np': {'type': 'int', 'unit': 'counter'},
             'HF_V': {'type': 'float', 'unit': 'Volt'}, 'NTC_R': {'type': 'array', 'unit': 'Ohm'}}
HF_packetid_format = 'HF_{mac}'
HF_description = 'Heatflow sensor raw data (units are Volt and Ohm)'
HF = Sensor(name='HF', regex_split=HF_split,
                       fields=HF_fields,
                       description=HF_description,
                       example_data=HF_test1,
                       packetid_format=HF_packetid_format,
                       datastream=RedvyprAddress('data@'))


# HFS (Heatflow)
HFS_test1 = b'$FC0FE7FFFE153BDC,HFS,00182595.0000,45649,2.151728,29.609,29.561,29.631\n'
HFS_test2 = b'$FC0FE7FFFE153BDC,HFS,00182635.0000,45659,2.152100,29.609,29.560,29.631\n'
HFS_split = b'\$(?P<mac>.+),HFS,(?P<counter>[0-9.]+),(?P<np>[0-9]+),(?P<HF_Wm2>[-,\+]*[0-9.]+),(?P<T_degC>.*)\n'
HFS_fields = {'mac': {'type': 'str', 'unit': 'mac64', 'description': 'mac of the sensor'},
              'counter': 'float', 'np': {'type': 'int', 'unit': 'counter'},
              'HF_Wm2': {'type': 'float', 'unit': 'W m-2'}, 'T_degC': {'type': 'array', 'unit': 'degC'}}
HFS_packetid_format = 'HFS_{mac}'
HFS_description = 'Heatflow sensor data in SI units'
HFS = Sensor(name='HFS', regex_split=HFS_split,
                       fields=HFS_fields,
                       description=HFS_description,
                       example_data=HFS_test1,
                       packetid_format=HFS_packetid_format,
                       datastream=RedvyprAddress('data@'))


predefined_sensors = []
predefined_sensors.append(HF)
predefined_sensors.append(HFS)
predefined_sensors.append(S4LB)
predefined_sensors.append(NMEARMC)
predefined_sensors.append(tar_b2)
