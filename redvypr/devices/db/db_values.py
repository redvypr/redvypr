"""
Types of the values in the columns of the ``data_flat`` tables, for both database writers.

A column has the kind of its values. A column of numbers is widened when needed (bool, int,
float); a column that gets values of different kinds (numbers and text, list and dict) becomes
'mixed', its values are stored as JSON.
"""
import math

import numpy as np

from redvypr.serialize import serialize_json

#: kinds of numbers, each can hold the values of those before it
NUMBERS = ('bool', 'int', 'float')
#: kinds stored as JSON
JSON_KINDS = ('list', 'dict', 'ndarray', 'mixed')
KINDS = NUMBERS + ('str', 'bytes') + JSON_KINDS


class Cell:
    """The value of a queued insert, encoded when the type of its column is known."""

    def __init__(self, table_name: str, address: str, value):
        self.table_name = table_name
        self.address = address
        self.kind, self.value = normalize(value)


def normalize(value) -> tuple:
    """(kind, value as a plain Python type); (None, None) for no value."""
    if value is None:
        return None, None
    if isinstance(value, np.ndarray):
        if value.ndim:
            return 'ndarray', value.tolist()
        value = value.item()
    if isinstance(value, np.generic):
        value = value.item()
    if isinstance(value, bool):
        return 'bool', value
    if isinstance(value, int):
        if -2 ** 63 <= value < 2 ** 63:
            return 'int', value
        return 'str', str(value)
    if isinstance(value, float):
        return 'float', value
    if isinstance(value, str):
        return 'str', value
    if isinstance(value, (bytes, bytearray)):
        return 'bytes', bytes(value)
    if isinstance(value, (list, tuple)):
        return 'list', list(value)
    if isinstance(value, dict):
        return 'dict', value
    return 'str', str(value)


def kind_of_datatype(datatype):
    """The kind of a datatype of _redvypr_addresses_ (older versions stored e.g. 'int64' for
    columns of text)."""
    if datatype is None:
        return None
    return datatype if datatype in KINDS else 'str'


def merge(column_kind, value_kind):
    """The kind a column needs for its values and a value of value_kind."""
    if column_kind is None:
        return value_kind
    if value_kind is None or column_kind == value_kind:
        return column_kind
    if column_kind in NUMBERS and value_kind in NUMBERS:
        return max(column_kind, value_kind, key=NUMBERS.index)
    return 'mixed'


def _finite(value):
    """NaN and inf are no JSON (not accepted by PostgreSQL)."""
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, list):
        return [_finite(v) for v in value]
    if isinstance(value, dict):
        return {k: _finite(v) for k, v in value.items()}
    return value


def encode(column_kind: str, value, finite_only: bool = False):
    """The value as parameter of an insert into a column of column_kind."""
    if value is None:
        return None
    if column_kind == 'bool':
        return bool(value)
    if column_kind == 'int':
        return int(value)
    if column_kind == 'float':
        return float(value)
    if column_kind in JSON_KINDS:
        if isinstance(value, bytes):
            value = value.hex()
        return serialize_json(_finite(value) if finite_only else value)
    return value
