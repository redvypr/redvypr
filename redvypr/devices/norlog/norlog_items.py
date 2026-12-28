"""
Item types of the norlog (redvypr.items, design note doc/source/design_items.rst):
the loggers, the breakout boards and the sensors on them.

A norlog item names its data source with ``deviceid`` = hardware ID (the
``di`` of its packets). Boards sit on a norlog (``parent``), sensors on a
board, in the slot of their channel (e.g. ``ntc0``).
"""

import typing

import pydantic

from redvypr import items


@items.register_item_type
class NorlogV02(items.Item):
    """norlog main board v02 (deviceid = hardware ID of the nRF52840)."""
    ITEMTYPE: typing.ClassVar[str] = 'norlog_v02'
    REVISION: typing.ClassVar[int] = 1


@items.register_item_type
class NorlogV021(items.Item):
    """norlog main board v02.1 (deviceid = hardware ID of the nRF52840)."""
    ITEMTYPE: typing.ClassVar[str] = 'norlog_v021'
    REVISION: typing.ClassVar[int] = 1


@items.register_item_type
class BreakoutBoardV01(items.Item):
    """
    Breakout norlog_v02_breakout_v01: two heat flux sensors (hf0, hf1) and two NTCs
    (ntc0, ntc1) measured ratiometrically against R1 (REF1 = AIN6/AIN7).
    """
    ITEMTYPE: typing.ClassVar[str] = 'breakout_board_v01'
    REVISION: typing.ClassVar[int] = 1
    # calibration: the types of calibration the sensor in the slot is expected to have (suggestion);
    # output: what the slot delivers to the calibration: unit '1' = ratio x = R_ntc / R_ref with
    # R_ref = the field R1 of the board (nominal if it is not set)
    SLOTS: typing.ClassVar[dict] = {
        'hf0': {'accepts': ['hf_sensor'], 'label': 'heat flux 0 (J2 1/2)',
                'calibration': {'types': ['hf_sensor', 'heatflow', 'linearfactor', 'polynom']}, 'output': {'unit': 'V'}},
        'ntc0': {'accepts': ['ntc_sensor'], 'label': 'NTC 0 (J2 3/4)',
                 'calibration': {'types': ['ntc']},
                 'output': {'unit': '1', 'reference': {'field': 'R1', 'nominal': 10000}}},
        'hf1': {'accepts': ['hf_sensor'], 'label': 'heat flux 1 (J2 5/6)',
                'calibration': {'types': ['hf_sensor', 'heatflow', 'linearfactor', 'polynom']}, 'output': {'unit': 'V'}},
        'ntc1': {'accepts': ['ntc_sensor'], 'label': 'NTC 1 (J2 7/8)',
                 'calibration': {'types': ['ntc']},
                 'output': {'unit': '1', 'reference': {'field': 'R1', 'nominal': 10000}}},
    }
    R1: typing.Optional[items.Quantity] = pydantic.Field(
        default=None, description='Reference resistor of the NTCs (nominal 10 kOhm, ERA-6ARB103V), '
                                  'measured: R_ref of the NTC calibration')


@items.register_item_type
class NtcSensor(items.Item):
    """An NTC thermistor."""
    ITEMTYPE: typing.ClassVar[str] = 'ntc_sensor'
    REVISION: typing.ClassVar[int] = 1
    r25: typing.Optional[items.Quantity] = pydantic.Field(default=None, description='Resistance at 25 degC')
    beta: typing.Optional[float] = pydantic.Field(default=None, description='B value [K]')
    dissipation_constant: typing.Optional[items.Quantity] = pydantic.Field(
        default=None, description='Self heating: power per temperature rise, e.g. mW/K')

