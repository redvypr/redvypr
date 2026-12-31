.. _design_items:

Items: design note
==================

.. note::

   Internal working note for developers. The items are implemented (see `Steps`_), planned are the
   item index (`Performance: item index (planned)`_) and the `Open points`_.

Goal: information about physical
things (a logger, an add-on board, a sensor, a cable, a housing) is kept in
the redvypr metadata, with history. The state of a measurement setup at any
time (which sensor was on which channel) is derived from these metadata, not
stored a second time. Generic for all redvypr devices; the norlog ADC is the
first user (NTC calibration with the measured reference resistor of an add-on
board).


Existing pieces
---------------

* **Metadata storage** (:doc:`metadata`): entries per address with
  ``valid_from``/``valid_until`` (open end = valid until changed), history,
  context. Kept in ``deviceinfo_all['metadata']``, distributed to the devices
  and to connected redvypr instances, saved with the configuration (with
  history) and written into the databases by the SQLite/Timescale writers
  (table ``redvypr_metadata``); ``DbReader.get_metadata()`` reads them at the
  time of the data. Metadata added with ``Redvypr.add_metadata()`` keep their
  address as given (no UUID of the host), so they are portable between
  instances. Metadata from datapackets with ``d``/``di``/``si`` in the address
  get the UUID of the host.
* **Sensor and calibration manager**
  (``devices/sensors/calibration``): pydantic models ``BaseSensor``
  (``sensortype`` discriminator, ``sn``, ``attachments``,
  ``calibration_uuids``) and calibrations, stored as one metadata key
  (``sensor`` or ``calibration``) holding the whole model, at addresses like
  ``@i:sensor and sn=='...' and sensortype=='...'``.
* **norlog setup profiles** (``devices/norlog/adc_setups.py``): templates of
  an ADC sequence with channel calibration presets, defined in code; the
  device reports the name of its profile (``setup``).
* **Widgets**: ``RedvyprMetadataTable`` (generic table of metadata entries)
  and ``pydantic_config_widget`` (forms generated from pydantic models).


Items
-----

An item is a thing information is kept about. Its properties are the
metadata entries at its address, every field with its own validity period.

Address
~~~~~~~

::

    @i:'item' and d:'<itemtype>' and di:'<id>'

e.g. ``@i:'item' and d:'breakout_board_v01' and di:'BO-003'``. ``i:'item'`` keeps
items apart from data sources (a device called like an item type gets no item
metadata) and allows to list all items with the query ``@i:'item'``. Like
``d`` and ``di`` of a data source (kind of device and this one device), ``d``
is the item type and ``di`` the id of the item. The
item reference used elsewhere is the short form ``<itemtype>/<id>``
(``breakout_board_v01/BO-003``). The id is the serial number of a physical item or
the name of a template (see setup profiles).

Ids are **unique per item type** (``d`` together with ``si``):
``ntc_sensor/0042`` and ``fp07/0042`` are different items. This fits the
serial numbers of manufacturers, which are mostly unique per product only.
In addition every item may have an optional globally unique ``uuid`` (field
of ``Item``, created on request in the GUI, e.g. for a label or QR code).
References use ``<itemtype>/<id>``; a lookup by ``uuid`` is possible as
well.

One key per field
~~~~~~~~~~~~~~~~~

Every field of an item is its own metadata key, not one key with the whole
model as today in the sensor manager. A new value of one field (R1 measured
again) ends only that entry; the other fields keep their history. The item at
time t is ``get_metadata(item_address, mode='merge', at_time=t)``, validated
into its model.

Values with a unit are stored as a small quantity dictionary::

    R1: {value: 10002.7, unit: Ohm, uncertainty: 0.5, method: "4-wire", date: 2026-11-10}

Item types
~~~~~~~~~~

An item type is a pydantic model with ``model_config = ConfigDict(extra='allow')``:

* ``Item`` (generic): ``itemtype``, ``id``, ``uuid`` (optional), ``name``, ``description``,
  ``manufacturer``, ``mpn``, ``batch``, ``order`` (supplier, number, date),
  ``parent``, ``slot``, ``status``, ``attachments``, ``comment``. Works for
  any device without code; unknown fields are kept.
* Specific types derive from ``Item`` and add fields with validation, e.g.
  ``norlog_v02`` (``deviceid`` = hardware ID), ``breakout_board_v01`` with ``R1`` (quantity),
  ``ntc_sensor`` with ``r25``, ``beta``, ``dissipation_constant``.

Types register in a registry (like ``SensorFactory``); devices bring their own
types (the norlog module brings ``norlog_v02``, ``breakout_board_v01``, ``setup``).
The GUI uses the specific model if the type is known, otherwise ``Item``.
Item types are named **per model**, in English (``calypso_CMI1018``,
``breakout_board_v01``), not per category.

Item types as data
~~~~~~~~~~~~~~~~~~

Status 2026-11-08: implemented (``redvypr.item_types``), with a type editor in
the GUI (Items window, "Types ...").

A type can be defined without Python, as data like the items: at
``@i:'itemtype' and d:'<type>'`` with one key per part of the definition,
in a library file the section ``item_types`` (e.g. a file
``item_types.yaml`` in the inventory repository, since types are shared by
all inventories). The short form is accepted when loading::

    item_types:
      calypso_CMI1018:
        description: Calypso Instruments ultrasonic wind meter CMI1018
        base: item                   # or another type whose fields are inherited
        revision: 1
        defaults: {manufacturer: Calypso Instruments, mpn: CMI1018}
        fields:
          heading_offset: {kind: quantity, unit: deg, description: Mounting offset to north}
          interface:      {kind: str, choices: [NMEA0183, RS485]}
        renamed: {}                  # old -> new field, migration to this revision
        slots:                       # offered to the items mounted on this type
          port_a: {accepts: [ntc_sensor], label: 'NTC at port A'}

**Slots:** a type may declare the slots it offers (``slots``, in Python the
class attribute ``SLOTS``; the definition of a Python type adds to them):
``slot: {accepts: [item types], label: text}``. They are only suggestions for
the ``slot`` of an item, which stays a free string. The Move dialog of the
Items window offers the slots of the parent type and of its ancestors (nearest
first), filtered by ``accepts`` (``items.slot_options()``) and marks slots that
already hold an item below the declaring item. An NTC that is a child of its
heat flux sensor therefore gets the channel slots (``ntc0``, ``ntc1``) of the
breakout board the sensor sits on; nothing is assigned automatically.

A slot may also say what is expected of the sensor in it and what it delivers to its calibration
(the circuit of the board)::

    slots:
      hf0:  {accepts: [hf_sensor], label: 'heat flux 0 (J2 1/2)',
             calibration: {types: [heatflow, linearfactor, polynom]},   # suggestion for the choice
             output: {unit: V}}
      ntc0: {accepts: [ntc_sensor], label: 'NTC 0 (J2 3/4)',
             calibration: {types: [ntc]},
             output: {unit: '1',                                  # ratio x = R_ntc / R_ref
                      reference: {field: R1, nominal: 10000}}}    # R_ref: field R1 of the owner

``calibration.types`` filters the choice of a calibration ("From metadata ..." of the calibration
dialog of a norlog channel). ``output`` is stage 1 of the conversion
(``item_calibration.slot_scale()``): a calibration whose input unit fits the output unit (V ->
mV: factor 1000; the ratio ``'1'`` fits only ``'1'``) gets the output, else the reference converts
it (ratio times R_ref = Ohm for the standard NTC calibration, input unit Ohm); an unknown input
unit takes the reference if there is one; units that do not fit are reported. The reference is
the field of the owner of the slot (else of the items above it), the nominal value if it is not
set (reported). A slot without ``output`` falls back to the measuring circuit of the setup profile
of the device (``scale``, ``scale_ref``, ``raw_unit``). The unit of the result belongs to the
calibration, not to the slot.

Field kinds: ``str``, ``int``, ``float``, ``bool``, ``quantity`` (value with a
fixed unit: a number is taken in that unit, another unit is rejected; no
conversion), ``ref`` (item reference), ``list``, ``dict``; optional
``unit``, ``description`` (tooltip in the form), ``default``, ``choices``.

redvypr builds a pydantic model per definition (``pydantic.create_model``) and
registers it like a Python type when a library is loaded and when the Items
window is refreshed. Rules: a definition with the name of a Python type
extends it (more fields, descriptions, defaults; the Python fields and
migrations stay); otherwise the base is ``Item`` or the type in ``base``; the
definition valid now is used (its history is kept); ``renamed`` gives the
migration of items of older revisions; an item that does not validate is
shown as generic ``Item`` with a warning in the log.

**Lookup of unknown types:** only the items need to be loaded. If items of a
type are loaded whose definition is not known, redvypr searches it in the
directory of the item library file and in the configured
``item_type_paths`` (directories or files, searched with their
subdirectories): every YAML file with a section ``item_types``. A file is
read once and again only after a change; only the definitions needed (and
their bases) are registered and they are not put into the metadata (not
written back). This is also done when the Items window is refreshed
(``Redvypr.resolve_item_types()``). It allows a type catalogue as a
directory tree, one file per model (e.g. ``types/calypso/CMI1018.yaml``),
growing to many types; later possibly a repository of its own shared by
several inventories, type names unique by ``<manufacturer>_<model>``.

**Type editor** (Items window, button "Types ..."): list of all types with
origin (Python, data, Python + data) and file; form of a definition
(description, base, revision, fields as a table with kind, unit,
description, default, choices; defaults; renamed fields; the fields
inherited from a Python type or the base read-only). "From item" proposes a
type from the selected item (its additional fields with kind and unit from
their values). "Save type" writes the definition into a YAML file (default:
the file it came from, else ``item_types.yaml`` next to the first item
library) with new values from "Valid from" (history and other contents of
the file stay, ``item_types.write_definition()``) and registers it; a loaded
library file is loaded again (``Redvypr.save_item_type()``).

Revisions of item types
~~~~~~~~~~~~~~~~~~~~~~~

Item types change: later a further parameter of a sensor type is wanted, a
field is renamed or gets another unit. Every item type therefore has a
**revision** (``ClassVar`` of the model, an integer counted up with every
change of the type), and every item stores the revision of the type it was
written with (key ``type_revision``).

* A new optional field needs no migration: older items simply do not have the
  key (default ``None``); the revision is counted up anyway, so it is
  documented which items were written before the field existed.
* A renamed field or a changed meaning gets a **migration function** of the
  type (``migrate(entries, from_revision)``); items of an older revision are
  migrated when read, and written with the new revision when they are saved
  the next time (new entries from that time on, the history stays).
* An item of a revision newer than the code knows is shown and kept
  unchanged (``extra='allow'``), with a warning; it is not written back.

Not to be confused with the hardware revision of a thing (breakout v01
rev B): that is a normal field (``hw_revision``) of the item, or a new item
type if the boards differ in function.


The tree: parent and slot
-------------------------

Every item says itself where it sits:

* ``parent``: item reference of the item it is mounted on or connected to,
* ``slot``: where on the parent (free string).

The slot belongs to the parent, so both are **one** metadata entry: ``parent`` is
the reference alone, or ``{item: <reference>, slot: <slot>}`` if the item sits
in a slot (``items.parent_value()``, ``items.split_parent()``). ``Item.parent``
and ``Item.slot`` stay separate attributes of the model; a ``slot`` without a
``parent`` is refused::

    - key: parent
      value: {item: breakout_board_v01/BO-001, slot: hf0}
      constraints: {valid_from: '2026-11-13T08:26:26+00:00'}

Children are not stored in the parent; they are found with the query "all
items with ``parent`` = X". A rebuild is one new ``parent`` entry at
the moved item; the old entry ends, so the history shows where the item was
when (and in which slot).

The tree is kept **in redvypr only**: a rebuild is entered in the Items
window (or another redvypr GUI), with the time of the rebuild. The devices do
not store or detect their add-on boards. Later extensions, if boards are often
swapped without a PC: the device stores the id of its board like ``setup``
(e.g. ``board=BO-003``, reported in ``extinfo`` and the configuration
packet, so redvypr can check or create the ``parent`` entry), or detects it
with an id chip on the board. Example::

    norlog_v02/N-012          deviceid: 0xA1B2...
     +- breakout_board_v01/BO-003   parent: norlog_v02/N-012   R1: 10002.7 Ohm
         +- ntc_sensor/0042   parent: breakout_board_v01/BO-003, slot: ntc0
         +- hf_sensor/HF-17   parent: breakout_board_v01/BO-003, slot: hf0

The slot is free: the channel name (``ntc0``) is the simplest case and needs
nothing else. Who wants the terminals uses them (``J2.3-4``) and a setup
profile that translates them into channels (below).

Connection to the data source
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The root of a tree is the item of the device that sends the data. It names
the data source with the fields ``deviceid``, ``sensorid`` or ``device`` of
``Item``, named like the standard address entries of its packets (``di``,
``si``, ``d``). For a norlog ``deviceid`` is its hardware ID (``hwid``).
Thus redvypr finds the tree of ``ntc0 @ i:'adc_brd' and di:'0xA1B2...'``.


Setup profiles as items
-----------------------

A setup profile is an item of type ``setup`` with its name as id. It is a
template, not a physical thing, and optional::

    setup/hf_ntc_v01
        board_type: breakout_board_v01
        sequence: "on=1,sps=5,filter=sinc3,...;hf0,0,1,128,..."
        channels:
          ntc0: {slot: J2.3-4, cal: ntc, unit: degC, scale: 10000}
          hf0:  {slot: J2.1-2, cal: poly, unit: W/m2}

The device reports the name of its profile (norlog: ``setup`` in
``extinfo`` and in the configuration packet 50010, with history on the SD
card); redvypr looks up the item ``setup/<name>``. The profiles of
``adc_setups.py`` become items of a library file; new profiles can then be
made and shared without a change of the code. The ADC tab keeps "Load
profile", now from the items.


Resolving a channel
-------------------

The items of a datastream at time t, e.g. ``ntc0`` of norlog 0xA1B2...:

1. the device item whose ``deviceid``/``sensorid``/``device`` matches the
   source of the address, valid at t;
2. its children and their children (``parent``), valid at t;
3. the item whose ``slot`` equals the datakey (``ntc0``; ``ntc0_raw`` is tried
   as ``ntc0`` too) is the sensor of the
   channel; its parent is the board;
4. if none: the setup profile of the device at t translates the slot of the
   items (``J2.3-4``) into the channel;
5. exception: a key ``items`` (role -> item reference) at the data address
   itself overrides the tree. For devices without a tree, e.g. a serial device
   with one sensor (``temp@d:'ctd_01'``: ``items: {sensor: sbe3/1234}``).

A new function returns the result::

    redvypr.metadata.get_items(storage, address, at_time) -> {role: item model}

with the roles ``device``, ``board``, ``sensor`` (and further parents).
``Redvypr`` and ``DbReader`` get a method of the same name, so live data and
stored data are resolved the same way. Nothing of this is stored a second
time; the state at any time follows from the history of the entries.


Calibrations with item parameters
---------------------------------

A calibration may take a parameter from an item instead of a fixed number::

    calibration ntc, sn 0042: coeffs [...], scale: {item: board, key: R1}

When the calibration is applied to ``adc_brd.ntc0`` at time t, ``scale`` is
taken from the board of that channel at time t. The sensor calibration
(R -> T) stays with the sensor; the board parameter (x -> R) with the board.
Moving the sensor to another board is a new ``parent``, not a new
calibration; data before the move are still evaluated with the old board.

Calibrations stay where they are (sensor manager, files); they are found by
the id of the sensor item.


Calibration assignments
-----------------------

Status 2026-11-12: implemented (``redvypr/devices/sensors/calibration/calibration_assignments.py``).

A calibration (``raw2data()``) does not know the datastream it converts: the same sensor is
mounted at other channels. The **assignment** names the data in the configuration of the device
that applies the calibrations (``generic_sensor``: ``calibration_assignments``)::

    calibration_assignments:
      - filter: "hf0 @ i:'adc' and di:'30572ED22A0BE4E8'"   # redvypr address of the raw data
        sn: '1158'            # the calibration of this sensor valid at the time of the data
        type: hf_sensor       # item type of the sensor (optional)
        result: hf0_W_m2      # datakey of the result (optional, {datakey} allowed; default: replaces the raw)
        raw_unit: V           # unit of the raw data (optional): V -> mV of the calibration input
      - filter: "ntc0 @ i:'adc' and di:'30572ED22A0BE4E8'"
        uuid: CALNTC_...      # exactly this calibration

The device subscribes the filters, converts every matching packet (calibration of the sensor
valid at the packet time, or by uuid) and publishes it with the results. The calibrations come
from the metadata libraries of the instance (``Device.thread_start()`` hands the ones the
assignments name to the thread) and from the calibrations of the configuration.
The assignments also apply to the packets of the device's own sensors (e.g. ``np @ d:'tar_b2'``),
before they are published: one packet with the converted data, at the time of the raw data.

**Configuration and items are compatible.** The assignments of a configuration are metadata:
one entry per filter address, key ``calibration_assignment`` (value: sn, type, uuid, result,
raw_unit, owner = the device name), flag ``persistent`` (the address has no run filters),
``valid_from`` / ``valid_until`` as every metadata. ``Device.assignments_to_metadata()`` writes
the configuration as the state from now on (new or changed assignments start, those of this
device that are not in the configuration any more end, unchanged ones add nothing);
``Device.assignments_from_metadata(at_time)`` reads the state of a date back into the
configuration ("reconstruct the configuration at date XYZ").
``Redvypr.save_calibration_assignments()`` / ``get_calibration_assignments()`` do the same
without a device. Writing into the metadata is an action, not automatic: the libraries are in
git. A filter has one calibration at a time (a new value ends the previous), also across devices.
Not part of the assignments: secrets of a configuration (network keys, dataset TLVs).

**GUI:** the button "Calibration assignments" of the generic_sensor device opens the table of
its assignments (add, edit, remove, "Save to metadata ..." with a valid-from time, "Load from
metadata ..." for the state at a date, ``calibration_assignments_widget.py``). In the Items
window, tab Calibrations, "Apply to datastream ..." adds an assignment for the selected
calibration (or the sensor) to a generic_sensor device of the instance; the dialog asks for the
datastream.

**norlog_calibrate.** The device ``norlog_calibrate`` (redvypr/devices/norlog/norlog_calibrate.py)
works like a sensor of the generic_sensor with calibrations, but without assignments in the
configuration: for every channel of the ADC packets of a norlog (``adc_brd``, ``adc_hfm``) and the
time of the packet it asks the item tree which sensor sits in the slot of the channel (``hf0``,
``ntc0``, ...), takes the scale of the measuring circuit (R1 of the board) and the calibration of
the sensor valid at that time, and publishes the result as packet ``<packetid>_conv`` of the same
device and deviceid (``hf0`` in W/m2, ``ntc0`` in degC, units as metadata, time of the input
packet). The norlog and its own calibrations are not touched; channels without sensor or calibration
are not published. Because the time of the packet decides, replayed data are converted with the state
of their time. The items and calibrations are those of the metadata at the start of the device.

Open: filters derived from the item tree (sensor in slot ``hf0`` of the board on the logger with
the ``deviceid``; the slots are datastream names, see the slot suggestions of the Move dialog);
the same for the norlog gateway (setup per device, "apply the most recent configuration").


Conversion into units
---------------------

The calibrations (sensor manager: ``CalibrationNTC``, ``CalibrationPoly``,
...) convert with ``raw2data()`` from ``unit_input`` into ``unit``. With
items a value of a channel is converted in two stages that belong to
different things:

==========================  ===========================  ==============================
Stage                       Belongs to                   Source
==========================  ===========================  ==============================
1. measuring circuit:       the board / the setup        setup profile of the channel:
   x = R/R_ref -> R = x*R1                               ``scale_ref`` (item parameter,
                                                         e.g. ``R1`` of the board) or
                                                         ``scale`` (number)
2. sensor: R -> T           the sensor                   calibration with ``sn`` = id of
                                                         the sensor item, ``raw2data()``
==========================  ===========================  ==============================

The sensor calibration does not contain R_ref: moving the sensor changes
stage 1, not stage 2. A sensor without measuring circuit (heat flux sensor in
V) has no stage 1 (scale 1).

For a value of a channel at time t:

1. ``get_items(address, t)``: sensor, board, setup profile;
2. input = raw * scale of the channel (``scale_ref`` of the profile channel
   resolved with the items, else its ``scale``, else 1);
3. calibration: of all calibrations with ``sn`` = id of the sensor, the
   latest with a date before t (if several channels: the one whose
   ``channel`` datakey is the datakey of the data, ``ntc0_raw`` -> ``ntc0``);
4. value = ``calibration.raw2data(input)`` with the unit of the calibration.

Calibrations stay objects of their own (sensor manager, metadata at
``@i:calibration``, files), chosen by date, not fields of the sensor item: a
sensor has several calibrations over the years.

Templates in code: device modules can register **built-in items**
(``redvypr.items.register_builtin_item()``), e.g. the built-in setup profiles
of the norlog. ``get_item()`` returns them if the storage has no item of that
reference; an item in the storage wins.

Where it runs: when the data are evaluated (from a database: always with the
current items and calibrations, also for older data; the raw data stay
unchanged) and live in a processing device (later). Both use the same
function ``apply_calibration()``; for a time series ``calibrate_series()``
splits the data where items, assignments or calibrations change.

For the norlog NTCs the conversion can then be done in redvypr instead of on
the device: from the value ``ntc0`` (= x) with R1 of the board and the
calibration of the sensor; both may run side by side for a comparison.

**Implemented** (2026-11-08): ``redvypr/devices/sensors/calibration/item_calibration.py``
with ``apply_calibration()``, ``calibrate_series()``, ``get_data_calibrated()``
(for a ``DbReader``), ``select_calibration()``, ``calibrations_from_metadata()``;
``redvypr.items.register_builtin_item()``; the norlog module registers its
built-in profiles as built-in ``setup`` items. Tests in
``test/test_item_calibration.py``. Not yet: the live processing device and a
choice "converted with items" in the plots.


Sensors, calibrations and the sensor manager
--------------------------------------------

Status 2026-11-10: steps 1 to 3 implemented, step 4 open. No backward compatibility
needed (only one user, no stored data with the old formats).

**A sensor is an item.** The sensors of the sensor manager (``BaseSensor``
and its subclasses) are item types: one type per sensor model, named in
English (``hf_sensor``, ``tar_sensor``), id = serial number
(``sn``). The field ``sensortype`` of the manager is the item type
(``itemtype``); the older format (address ``@i:sensor`` with one key
``sensor``) is dropped. A sensor sits in the tree like any item, e.g. a heat
flux sensor on a breakout board in slot ``hf0``.

**A calibration is not a field of the sensor.** A sensor is calibrated
several times; every calibration is an own metadata entry with its date
(library kind ``calibration``, e.g. ``calibrations.yaml`` in the inventory
repository). It is found by serial number **and** type: ``sn`` of the
calibration = id of the sensor item, and ``sensor_model`` of the
calibration = item type (``NA`` or empty: any type). Serial numbers are
unique per type only, so an NTC ``0042`` and a heat flux sensor ``0042``
are not confused. The sensitivity is only in the calibration (with its
history), not a field of the item (a nominal value of the data sheet may
be a field of the type).

**Sensors with an internal sensor**, e.g. a heat flux sensor with an
internal NTC: the internal sensor is an item of its own
(``ntc_sensor/HF-0815-ntc``; without an own serial number its id is
derived). It has its own calibration. It is **not** a child of the outer
sensor: the field ``built_into`` (= ``hf_sensor/HF-0815``) says where it
belongs to (informational), ``parent`` and ``slot`` say where it is
mounted, like for every sensor: at the slot ``ntc0`` of the breakout board
(Items window: select the free slot -> "Assign sensor ...", then only items of
the accepted types that are not mounted are offered). A parameter of the
measuring circuit (``scale_ref``, e.g. ``R1``) is searched along the
ancestors of the sensor (NTC -> breakout board): the first item having it is
used (``get_items()`` returns the ``ancestors``, ``items.param_from()``).
Later a type could name its parts (``parts: {ntc: ntc_sensor}``) so that the
Items window offers to mount them together.

::

    breakout_board_v01/BO-001                R1 = 9995.5 Ohm
      +- hf_sensor/HF-0815            slot hf0
      +- ntc_sensor/HF-0815-ntc       slot ntc0  (internal NTC, built_into hf_sensor/HF-0815)

**Slots in the Items window.** Items whose type declares slots (``slots`` of the
type, e.g. the breakout board: ``hf0``, ``ntc0``, ``hf1``, ``ntc1``) show their
free slots as grey rows in the tree. A selected free slot: "Assign sensor ..."
(parent = the owner, slot = the slot, valid from a time); "Free slot" takes the
selected item out of its slot (parent and slot are cleared).

**Sensor manager and Items window merged.** One store (metadata with item
libraries), several views:

=====================================  ========================================
Sensor manager today                   Afterwards
=====================================  ========================================
sensor table, named lists, YAML        Items window (sensors are items; lists
import                                 are library files)
attachments of a sensor                Items window, for all items
save to / load from a database         SQLite libraries, metadata in the data
                                       databases
calibration table, calibration import  Items window: area "Calibrations" of the
                                       selected item, "Import calibration ...";
                                       the calibration lists of the manager stay
                                       as working lists (database, copy/paste),
                                       "apply" puts them into the metadata
=====================================  ========================================

(Plots, reports and the autocalibration are not part of the sensor manager
but of the calibration device ``calibration.py``; it creates calibrations
that are put into the metadata the same way.)

Steps:

1. Clean up (done 2026-11-10): one type per sensor model in English
   (``hf_sensor``, ``tar_sensor``, ``base_sensor``); ``sensortype``
   removed (the factory uses ``itemtype``); the older sensor format
   dropped; ``date_produced`` optional; the duplicate heat flux type of the
   norlog module removed; calibrations found by serial number and type;
   circuit parameters searched along the ancestors.
2. Items window (done 2026-11-10): tabs "History", "Calibrations" and
   "Attachments". "Calibrations": the calibrations of the selected item
   (serial number and type), the one valid at the state time marked;
   "Import calibration ..." reads a YAML file of the sensor manager (a
   calibration without serial number or type takes them from the selected
   item, else the type comes from ``sensor_model`` or the calibration type;
   missing sensor items are created, a heat flux sensor with
   ``from_calibration()``); "Remove calibration". New calibrations are
   saved into ``calibrations.yaml`` next to the first library (default file
   of the kind, ``DEFAULT_LIBRARY_FILES``). "Attachments" for all items:
   files copied to ``attachments/<itemtype>/<id>/<uuid>/`` next to the first
   library (configuration ``item_attachments_path``), listed in the field
   ``attachments`` (file name, description, size, sha256, time added; not
   edited in the form); open, open folder, remove (with the file).
3. Sensor manager (done 2026-11-10): a fixed tab "Sensors (items)" lists the
   sensors of the metadata (parent/slot, number of calibrations), opens the
   Items window and imports sensor files (YAML, as the sensor lists) into
   the metadata; no new sensor lists (lists of older configurations are
   still shown, to be applied once). The calibration lists stay as working
   lists; "apply" uses ``item_calibration.import_calibrations()`` (missing
   sensor items are created), loading from the metadata uses
   ``calibrations_from_metadata()``. Conversion of heat flux:
   ``HfCalibration.raw2data()`` = voltage [mV] x
   ``calibration_HF_SI`` [W m-2 per mV]; the profile channel names its raw
   unit (``raw_unit: V``), converted into the input unit of the calibration
   by SI prefix (``item_calibration.unit_factor()``, V -> mV x1000).
4. Convert existing sensor lists and calibration files once into libraries.

The Metadata window
-------------------

Status 2026-11-10: implemented (``redvypr.widgets.redvypr_metadata_window``).

All metadata are entries ``address -> key = value, valid from ... until``.
Three kinds live at special addresses: **items** (things, with their tree),
**item types** (the fields of a type) and **calibrations** (results of
sensors, found by serial number and type). Item libraries (files and
directories) hold exactly these three kinds; all other metadata (units of
channels, the setup of a device, ...) stay in the instance and the data
databases. An item is an entry with a type and a unique name: things, but also
stations and events (``Item.HIDDEN_FIELDS`` leaves the fields of things out of
their form).

The window shows this as two areas: **Datastreams & Setup** (what describes the
data of this redvypr, saved in the configuration) and **Library** (what is used
in several configurations, saved in library files).

One entry point "Metadata" (button in the main window, Tools menu
"Metadata ..."; it replaces "Edit Metadata" and "Items") with a bar shared by
all tabs (libraries: load file/folder, save as, list; "Save libraries";
"Git ..."; the state time) and the tabs:

* **Datastreams** (area Datastreams & Setup): the metadata table (``RedvyprMetadataTable``: address, key,
  value, validity, sortable, filters in the column heads, new entries),
  without the entries of items, item types and calibrations unless the box
  "Items, item types, calibrations" is ticked; "Query ..." opens the query
  tool (``MetadataWidget``: an address at a time or as a timeline; Tools
  menu "Query metadata ...").
* **Items** (area Library): the Items window embedded (tree or flat list, form, history,
  calibrations and attachments of the item).
* **Item types**: the type editor; "From item" takes the item selected in
  the tab Items; "Show items" shows the items of the type in the tab Items
  (type filter).
* **Calibrations**: all calibrations with their sensor item (``—`` if none
  matches serial number and type), the one valid at the state time, the
  library; filter (text, valid only, without sensor item), import, remove,
  "Create sensor item", "Show sensor" / double click shows the sensor in
  the tab Items.

**Configuration and libraries.** A saved configuration stores the location of
the item libraries (``metadata_libraries``), not their contents: ``save_config()``
leaves out the entries that come only from the loaded libraries
(``metadata_sources.strip_library_entries()``), keeps the generic metadata
and the changes not saved into a library yet, and applying the configuration
loads the libraries from their files. Library entries in an older
configuration (copies) are ignored at the start. So the files are the only
source: an item deleted in the library (e.g. by a git pull) stays gone, and
the configuration stays small.

Loading a library shows a progress dialog (``widgets.load_progress``) if it
takes longer than 0.3 s: the file being read with its count ("Reading library
(470 / 2612)"), then "Adding to the metadata", "Building the item tree/the
tabs"; Cancel stops it, and nothing is changed because a library is read
completely before the metadata change (``progress(text, done, total)`` of
``load_metadata_library()``, ``reload_metadata_library()``, ``item_git_pull()``,
``item_git_import_bundle()``, ``item_git_clone_bundle()``; a callback may
raise ``LoadCancelled``). The status line then says how long it took.

**Persistent metadata.** An entry can carry the constraint ``persistent``
(not part of the context): it holds beyond the run that wrote it, e.g. the
``location`` or the ``user`` of a host, or a comment on a channel.
Device-sent metadata carry the filters ``u`` (uuid of the run) and ``a``
(address of the host) in their address, which change with every start, so an
entry written in run 1 would not match the data of run 2. Entries marked
``persistent`` are found **without** these filters (``RUN_FILTER_KEYS``:
``u``, ``a``, ``ul``, ``al``): ``get_metadata()`` compares the stored address
without them; the name of the host (``h``), the device and the channel stay
filters. The address is stored as written. Entries without the mark and
metadata of other redvypr instances (which are told apart by exactly this
uuid) are compared as before. Persistent metadata stay where all generic
metadata are: the configuration (``save_config()`` keeps everything that does
not come from a library) and the databases written with the data; no library
kind and no folder scheme for them (a measurement is small and has its
database; if they are wanted in a library later: one file per measurement,
YAML or SQLite by its suffix).

"Add metadata ..." in the tab Datastreams: datastream (chosen, preset from the
selected row), scope (all data, host, device, channel: ``scope_address()``
leaves the run-specific parts out), key, value, valid from (default now),
optional until and the box "persistent" (on); ``Redvypr.add_metadata(...,
persistent=True)``. Like every metadata value a new value of the same key ends
the previous one at its begin (``location``, ``user``): other keys
(``comment_service``, ``comment_weather``) for values beside each other.

Cross links: the item type in the title of an item is a link to the type in
the tab Item types (in the Items window alone: the type editor opens); a type
without definition (generic Item) says so and points to "From item".

Performance: item index (planned)
---------------------------------

Status 2026-11-08: direct lookups and defaults implemented (below); the
index itself is a concept (no performance problem yet).

The present implementation is simple: ``get_items()`` lists all items at
the time (``list_items()``) to build the tree, and every item is read with a
normal metadata query, which tests every stored address. The cost grows with
items x addresses. Measured (per device a logger, a board and four NTCs, each
NTC moved three times, plus other metadata):

=====  =================  =====================
Items  Addresses (total)  one ``get_items()``
=====  =================  =====================
60     260                17 ms
300    1300               290 ms
600    2600               1050 ms
=====  =================  =====================

``calibrate_series()`` does this once per part of the series.

That an item only names its parent is not the problem: the other direction is
built once as an index instead of being searched in every query.

**Item index** per state of the metadata:

* one pass over the storage: the item addresses are parsed once; every item
  reads only the entries at its own address (``storage[address]``), no
  search over all addresses;
* children index with times: ``parent -> [(child, valid_from, valid_until)]``
  from the ``parent`` entries; the children at time t without touching all
  items;
* source index: ``deviceid``/``sensorid``/``device`` -> item, with times;
* ``get_items()`` then needs the device, its subtree and the slot: the cost
  depends on the size of that one tree, not on the number of all items
  (expected well below 1 ms per query, also with thousands of items).

**Defaults for items (implemented):** an entry at ``@i:'item' and
d:'ntc_sensor'`` (e.g. ``manufacturer``) applies to all items of that type,
one at ``@i:'item'`` to all items. ``get_item()`` reads these two forms and
its own address directly (``item_keys()``: one pass over the address
strings, whose parsing is cached, finds the item addresses in any spelling):
all items, then the type, then the item itself; the more specific wins. An
item exists only if its own address has entries at the time. Other patterns
(e.g. addresses with content filters that happen to match items) do not apply
to items.

With these direct lookups (no search over all addresses per item) the same
measurement gives 1.5 ms (60 items), 6.4 ms (300) and 14 ms (600 items, 2600
addresses): linear in the number of items, because ``get_items()`` still
reads all items at the time. The index below removes that as well.

**Built, not stored:** the index is derived data and lives in memory only.
It is built at the first use after reading and dropped when the metadata
change: in redvypr after ``metadata_changed``, in the ``DbReader`` together
with the merged metadata (cached 2 s), in ``calibrate_series()`` once for the
whole series. Storing it is not done: it would duplicate the metadata (two
truths, e.g. after a change of the item library in git or with another
database) and it depends on the combination of sources (instance, libraries,
database with precedence). Building it costs about one pass over the item
entries, i.e. about as much as reading the metadata.

Only for very large stocks in a shared database (Timescale, tens of thousands
of items) the relations could be kept as a table of the database (parent,
child, from, until) with a database index and queried there; only if
building the index in memory turns out to be too slow.

The measurement above becomes a test with a time limit when the index is
implemented.


Storage and exchange
--------------------

* The items live in the metadata storage like all metadata; they are saved
  with the configuration and written into the databases, so every data file
  carries the items valid for its data.
* In addition an **item library file** (YAML, simple or storage format of
  ``save_config``) with only the entries of ``@i:'item'``, for a git
  repository shared by several computers. Load and save from the GUI;
  loading the same file again adds nothing (merge rules of the storage).
  The library can also be an **SQLite file** (suffix ``.sqlite``,
  ``.sqlite3``, ``.db``, e.g. ``inventory.sqlite``): the item addresses in
  the table ``redvypr_metadata`` (the format of the databases written by
  redvypr, so a database reader sees them too); saving replaces only the
  item addresses, other metadata and tables of the file stay.
* **git from redvypr** (``redvypr.item_git``): the libraries are kept in a
  git repository (e.g. ``inventory_redvypr``); redvypr shows the changes of
  the item files and commits them, so ``pip install redvypr`` works without
  an installed git: two backends with the same interface, the git program if
  installed (its configuration and credentials), else dulwich (pure Python,
  a dependency of redvypr; environment ``REDVYPR_GIT=cli|dulwich`` forces
  one). Only the item files are staged and committed
  (``Redvypr.item_git_paths()``: libraries, attachment folder, files of the
  data types, default files like ``calibrations.yaml``); a commit is refused
  if other changes are staged already. Status 2026-11-10: status, commit,
  pull and push implemented (``Redvypr.item_git_status()``,
  ``item_git_commit()``, ``item_git_pull()``, ``item_git_push()``). A pull
  needs committed files (new, untracked files do not stop it), fetches and
  fast-forwards or merges; a conflict stops it with the files named and the
  repository as before (dulwich merges changes of both sides at different
  places of the same file with the package ``merge3``, a dependency); after a pull the libraries of the repository are loaded again
  (``reload_metadata_library()``: entries deleted in the files disappear). A push
  is refused if the remote has new commits. Credentials with dulwich: HTTPS
  with user name and personal access token, kept in the system key store
  (``keyring``, service ``redvypr-git:<host>``), asked for by a callback if
  missing or rejected and stored when accepted; the git program uses its
  own. Library files are written only if their text changed (line ends not
  counted, a checkout on Windows may make them CRLF). Items window "Git
  ...": the repositories of the item files (branch, git program or dulwich,
  number of changed files, commits to push and to pull as of the last
  fetch), the changed files of the selected one, commit message and
  "Commit", "Refresh", "Fetch", "Pull" (the libraries are loaded again, the
  tree is refreshed), "Push"; a dialog asks for user name and access token
  (dulwich). **Bundles** for computers without network: "Export bundle ..."
  writes the branch with all commits into one file (the inventory: about
  1.4 MB) and next to it ``<bundle>.txt`` with server, branch, commit, date
  and the libraries in their load order; "New from bundle ..." makes a
  repository from it on the field computer (origin = the server named in
  the information file, so it can push later) and loads the libraries in
  the same order (new items go into the first library of their kind);
  "Import bundle ..." brings the commits of a bundle in like a pull
  (fast-forward or merge, a conflict stops it without changes) and loads
  the libraries again. Bundles of the git program and of dulwich are the
  same format (dulwich is slower with many files: about 20 s for the
  inventory instead of 1 s). A ZIP
  of the libraries stays an option for read-only copies (e.g. the state of
  the inventory with a measurement campaign).
* **Directory libraries** for collections that grow by adding (sensors,
  calibrations): a directory with one YAML file per address, at a path made
  of its kind and names, e.g. ``items/hf_sensor/0614.yaml``,
  ``item_types/calypso_CMI1018.yaml``,
  ``calibrations/hf_sensor/0614/20210914T202100_<uuid8>.yaml``;
  every file has the format of a YAML library. Marked by
  ``redvypr_library.yaml``. Saving writes only changed files and removes the
  files of addresses that are gone. A new entry is added by putting a file
  into the directory; git diffs and conflicts stay per file. Small, hand
  kept collections (``item_types.yaml``, a small inventory) stay single
  files. Types of a library are searched in the YAML files next to it (not
  in subdirectories, which may hold thousands of files) and in its
  directory ``item_types``; reading uses libyaml when available.
* **Inventory folder:** "Load library folder ..." takes a directory library or the folder
  holding it (e.g. ``library/`` and ``attachments/``). Without ``item_attachments_path`` the
  folder ``attachments`` inside the first library is used if it exists, else the one beside
  it. It may be a git repository of its own (large files).
  **Inventory id:** with ``inventory: <id>`` in ``redvypr_library.yaml`` the attachment folder
  is the one holding ``redvypr_attachments.yaml`` with the same id, searched in and near the
  library (also in a repository beside the one of the library, there also in its folder
  ``attachments``). If there is none, nothing can be attached.
* **Several library files** can be loaded at once, e.g. a git repository
  ``inventory_redvypr`` with ``inventory_norlog.yaml`` (items) and
  ``calibrations.yaml``. A library holds items and calibrations (the
  entries with the key ``calibration``, e.g. of the sensor manager; YAML
  sections ``items`` and ``calibrations``). Every address belongs to the
  file it was loaded from (source ``library:<file name>``) and is saved
  back into it; a new one goes into the first file already holding its
  kind (item or calibration), else into the first file. "Save library
  as ..." writes a new file with the entries that belong to no file.
* Removing an item deletes its history; normally an item gets
  ``status: retired`` instead.


Metadata from several sources
-----------------------------

Metadata come from several places: the running instance (configuration,
devices, connected instances), the item library file(s), and every database
(SQLite files, Timescale), which holds the metadata known when the data were
written. Today a ``DbReader`` uses only the metadata of its own database, so
a later correction (R1 measured in December with ``valid_from`` = production
of the board) never reaches the data of November.

Rules:

1. **One main source per kind of information.** Items, tree and profiles: the
   item library (or, for a team, one central database chosen instead).
   Information a device reports itself (firmware, ``setup``, hwid): the
   device, via its packets. Free metadata of a measurement (location,
   comment): the configuration. Databases are never the main source; they
   keep what was known at the time of the measurement.
2. **Merge, do not replace.** Data are evaluated with the snapshot of their
   database plus the current library and instance. The merge rules of the
   storage already join equal entries and fit later corrections with their
   own validity into the history.
3. **Precedence for real conflicts** (same address, key and context,
   overlapping time, other value): for items library > instance > database;
   for metadata reported by a device the device wins. Configurable.
4. **Provenance.** Every entry gets ``source`` (e.g.
   ``library:items.yaml@<git commit>``, ``db:nov.sqlite``,
   ``device:norlog_0xA1B2``). It is not part of the context (added to
   ``NON_CONTEXT_KEYS`` like ``hostinfo``), so equal entries of different
   sources are still merged; the sources of a merged entry are kept as a
   list.
5. **Conflicts are shown** in the Items and metadata windows with both values
   and their sources; they are resolved in the main source.
6. **Databases are not changed afterwards.** A data file keeps its snapshot;
   an export with the merged metadata gives a self-contained file if needed.

Implementation: a **metadata view over several sources** (instance, library
files, one or more databases) that applies these rules;
``DbReader.get_metadata()``, ``get_items()`` and the calibration read through
it instead of only their own database.


GUI
---

* **Items** (in the redvypr main window, next to the metadata table): tree of
  the items by ``parent`` (with a time slider or date to see an earlier
  state), list and filter by type, form of the selected item from its model
  (``pydantic_config_widget``), history per field (``mode='all'``), "new
  value from date", "move to" (new parent/slot from date), attachments, new
  item from a type or as copy, import/export of the library file.
* **Datastream**: context menu of a datastream in the address widget shows
  the resolved items and allows the exception ``items``.
* **norlog ADC tab**: per channel the resolved sensor and board; profile
  selection from the ``setup`` items.
* **Calibration**: shows the items and the parameters used for a channel.


Migration
---------

* ``BaseSensor`` of the sensor manager becomes an item type
  (``sensortype`` = ``itemtype``), its address changes to the item address,
  one key per field. Reading the old addresses (``@i:sensor and sn==...``,
  one key ``sensor``) stays possible and converts them. ``BaseSensor`` is
  used only inside the sensor and calibration manager
  (``sensor_and_calibration_definitions.py``,
  ``sensor_calibration_manager.py``), so the change stays local.
  **Decided 2026-11-08:** this way (option 1); the alternatives (keeping both
  systems side by side, or items referring to ``BaseSensor`` entries) were
  rejected because sensors would then be kept in two places.
* norlog: the profiles of ``adc_setups.py`` become ``setup`` items in a
  library file shipped with redvypr; the code keeps them as fallback until
  then.


Steps
-----

1. **Done** (``redvypr/items.py``, ``test/test_items.py``, methods of ``Redvypr``
   and ``DbReader.get_items()``; setup profiles still missing in the
   resolution): ``Item`` model with type revisions and migrations, registry, item
   address, writing/reading items (one key per field), ``parent``/``slot``,
   ``get_items()`` with the tree and the exception ``items``; tests.
2. **Done** (``redvypr/metadata_sources.py``, ``test/test_metadata_sources.py``;
   item libraries in the configuration ``metadata_libraries``, loaded into the
   instance; ``DbReader`` merges its database with the instance): Metadata view over several sources with ``source``, precedence and
   conflicts; ``DbReader`` reads through it.
3. **Done** (``redvypr/widgets/redvypr_items_widget.py``, button "Items" in the
   main window, ``test/test_items_widget.py``): Items widget with tree by
   parent and state time, type filter, form (own simple form: text fields,
   JSON/YAML for structured values, additional fields), history with source,
   new/copy (optional uuid), move to parent/slot, load/save library file.
   Assigning items from the address widget and the ADC tab follow with step 4.
4. **Done** (``redvypr/items.py``: ``param_value()``, ``resolve_param()``;
   ``devices/norlog/norlog_items.py``: ``norlog_v02``, ``norlog_v021``,
   ``breakout_board_v01`` with ``R1``, ``ntc_sensor``, ``hf_sensor`` (the norlog
   type of that name was removed 2026-11-10: the heat flux sensor of the
   sensor manager has the name now); profile
   channels name the parameter, ``ChannelCal.scale_ref = ('board', 'R1')``).
   The norlog calibration is applied on the device, so the scale is a number
   there: the ADC tab shows the items of every channel (sensor, board) and
   warns if the R_ref of an NTC calibration on the device differs from R1 of
   the board; the calibration dialog takes R_ref from the board (new
   calibration) or offers it with a button. Calibrations applied in redvypr:
   see "Conversion into units".
5. **Done** (``redvypr.items.SetupItem``, ``setup_of()``; norlog:
   ``adc_setups.to_item()``/``from_item()``/``update_from_items()``, button
   "Save as profile ..." in the ADC tab; the gateway sends the profiles of a
   norlog as device metadata ``setup`` = {sensor: name} at ``@di:<hwid>``):
   setup profiles as ``setup`` items, translation of terminal slots. The
   built-in profiles stay in the code as fallback; an item of the same name
   wins. The profile item carries ``channels`` (with ``slot``, ``cal``,
   ``unit``, ``scale``, ``scale_ref``, ``hint``) and the norlog fields
   ``sensor`` and ``sequence`` as additional fields.
6. **Done** (``sensor_and_calibration_definitions.py``,
   ``sensor_calibration_manager.py``, ``test/test_sensor_items.py``):
   ``BaseSensor`` derives from ``Item`` (itemtype = ``sensortype``, id =
   ``sn``), ``BaseSensor``, ``HfSensor`` and ``TarSensor`` are
   registered item types. The manager writes sensors with a serial number as
   items (``sensor_metadict()``) and reads items and sensors of older
   versions (``sensors_from_metadata()``); a sensor without serial number is
   still written in the old format.


Open points
-----------

* Decided 2026-11-08: ids unique per item type with optional ``uuid``; the
  tree is kept in redvypr only (devices do not store their boards).
* Several redvypr instances changing the same item: the merge rules keep both
  values with their times; the later ``valid_from`` wins.
* Calibrations applied in redvypr: R_ref is not a field of the calibration
  but stage 1 of the conversion (setup profile of the channel), see
  "Conversion into units". Open: live processing device, plots.
* Slot names: free strings; conventions per device type (channel names or
  connector pins) are documented with the item types.
