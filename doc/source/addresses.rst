.. _design_addressing:

Addresses
=========

A ``RedvyprAddress`` names or selects data: a datastream, a device, a redvypr host or
all packets that fulfil a condition. It is used for the subscriptions of devices, for
metadata and to get data out of a packet. An address can always be written as text::

   datakey @ filter

Both parts are optional:

.. code-block:: none

   temp @ d:cam and i:img     datakey "temp" in the packets "img" of the device "cam"
   temp                       datakey "temp" in any packet
   @d:cam                     all packets of the device "cam"
   @                          all packets

The examples below use this packet, a shortened version of a real :doc:`packet <data_packets>`:

   >>> from redvypr.redvypr_address import RedvyprAddress
   >>> data = {'temp': 12.5, 'pos': [54.1, 12.1], 'adc': {'ch0': 3},
   ...         '_redvypr': {'device': 'cam', 'packetid': 'img', 'host': {'host': 'someredvypr'}}}

``matches()`` tests if a packet belongs to an address:

   >>> RedvyprAddress('@h:someredvypr').matches(data)
   True
   >>> RedvyprAddress('@h:someotherredvypr').matches(data)
   False
   >>> RedvyprAddress('hum @ d:cam').matches(data)      # the packet has no "hum"
   False

Calling the address returns the data, or the whole packet if the address has no datakey.
If the packet does not match, an exception is raised, with ``strict=False`` the result is ``None``:

   >>> RedvyprAddress('temp @ d:cam')(data)
   12.5
   >>> print(RedvyprAddress('temp @ d:gps')(data, strict=False))
   None

The address of a packet is created with the packet itself:

   >>> RedvyprAddress(data).to_address_string('i,d')
   "@d:'cam' and i:'img'"


Datakey
-------

The left side can be a datakey, or an expression that reads a part of the data:

   >>> RedvyprAddress('pos[0]')(data)
   54.1
   >>> RedvyprAddress('pos[::-1]')(data)
   [12.1, 54.1]
   >>> RedvyprAddress("adc['ch0']")(data)
   3

A datakey that is not a Python name, for example with a blank, is quoted:

   >>> RedvyprAddress("'my key' @ d:cam")({'my key': 1, '_redvypr': {'device': 'cam'}})
   1


Metadata fields
---------------

The filter tests the :ref:`fields that redvypr adds to each packet <data_packets_fields>` (in ``_redvypr``):

.. table:: Fields of an address
   :widths: auto

   =====  ==============  ===================================================  =====================
   Short  Long name       Meaning                                              Example
   =====  ==============  ===================================================  =====================
   d      device          name of the device                                   ``@d:cam``
   di     deviceid        unique id of the device, e.g. a serial number        ``@di:A1B2C3``
   p      publisher       publisher of the packet                              ``@p:network_device``
   i      packetid        id of the packet                                     ``@i:GPS_01``
   s      sensor          type of the sensor                                   ``@s:ctd``
   si     sensorid        unique id of the sensor                              ``@si:SN1234``
   h      host            hostname of the redvypr that created the packet      ``@h:someredvypr``
   a      addr            IP address of that redvypr                           ``@a:192.168.178.1``
   u      uuid            uuid of that redvypr, new with each start            ``@u:118902-126``
   hl     host_local      hostname of the redvypr that distributes the packet  ``@hl:someredvypr``
   al     addr_local      IP address of the distributing redvypr               ``@al:192.168.178.1``
   ul     uuid_local      uuid of the distributing redvypr                     ``@ul:118902-126``
   =====  ==============  ===================================================  =====================

The following forms are possible:

.. table:: Conditions for metadata fields
   :widths: auto

   ====================  ===========================================  =======================
   Address               Matches if the device is                     Packet without a device
   ====================  ===========================================  =======================
   ``@d:cam``            cam                                          matches
   ``@d:[cam,gps]``      cam or gps                                   matches
   ``@d:=cam``           cam                                          does not match
   ``@d:=[cam,gps]``     cam or gps                                   does not match
   ``@d:~/^cam\d+$/i``   fits the regular expression                  does not match
   ``@d?:``              anything, the field only has to exist        does not match
   ====================  ===========================================  =======================

``d:cam`` accepts packets without the field, because nothing contradicts the address.
``d:=cam`` insists on the field:

   >>> nodevice = {'temp': 12.5, '_redvypr': {'packetid': 'img'}}
   >>> RedvyprAddress('@d:cam').matches(nodevice)
   True
   >>> RedvyprAddress('@d:=cam').matches(nodevice)
   False

Values with blanks, brackets or a leading ``=`` are quoted: ``@d:'my camera'``. A number
without quotes is a number: ``@i:42`` is the packetid 42, ``@i:'42'`` is the text.

.. note::

   Older versions of redvypr do not know ``:=``. They read ``d:=cam`` as a device with the name
   ``=cam`` and find nothing, without an error message. Use it in a network of several redvypr
   instances only after all of them are updated.


Regular expressions
-------------------

Sometimes the filtering of datapackets is based on a pattern and not on a specific value.
For example the packetids could be ``GPS_device1``, ``GPS_device2`` and ``GPS_device10``. A
`regular expression <https://docs.python.org/3/library/re.html#module-re>`_ is written as
``~/expression/``, flags such as ``i`` (ignore the case) follow the last slash. The
expression can match anywhere in the text, ``^`` and ``$`` stand for its begin and end:

   >>> gps = RedvyprAddress(r'@i:~/^gps_device\d+$/i')
   >>> gps.matches({'_redvypr': {'packetid': 'GPS_device10'}})
   True
   >>> gps.matches({'_redvypr': {'packetid': 'GPS_deviceX'}})
   False


Comparing data
--------------

The content of the packet can be compared as well, with ``==``, ``!=``, ``<``, ``<=``, ``>``,
``>=`` and ``in``:

   >>> RedvyprAddress('@temp > 5').matches(data)
   True
   >>> RedvyprAddress('@10 < temp < 12').matches(data)
   False
   >>> RedvyprAddress("@adc['ch0'] in [1, 2]").matches(data)
   False

A packet without the value does not match. ``temp?:`` tests if a datakey exists, this allows
to accept these packets explicitly:

   >>> RedvyprAddress('@hum > 5').matches(data)
   False
   >>> RedvyprAddress('@hum > 5 or not hum?:').matches(data)
   True

If the value exists but cannot be compared (e.g. a text with ``> 5``), the condition is
ignored and the packet matches.


Combining conditions
--------------------

Conditions are combined with ``and``, ``or``, ``not`` and parentheses:

   >>> RedvyprAddress('@(d:cam or d:gps) and temp > 5').matches(data)
   True
   >>> RedvyprAddress('@not d:cam').matches(data)
   False

``not`` reverses the result, also for packets without the field: ``not d:cam`` does not match
a packet without a device, ``not d:=cam`` and ``not temp > 5`` match packets without the value.


Comparing addresses with each other
-----------------------------------

``matches()`` also takes an address. A field that is missing in the other address is unknown
and not a contradiction, this also applies to ``:=`` and to data:

   >>> RedvyprAddress('@d:=cam').matches(RedvyprAddress('@h:someredvypr'))
   True
   >>> RedvyprAddress('@d:=cam').matches(RedvyprAddress('@d:gps'))
   False

``==`` tests if two addresses are the same. The order and the way of writing do not matter:

   >>> RedvyprAddress('temp @ d:cam and i:img') == RedvyprAddress("temp@i:'img' and d:'cam'")
   True


.. _design_address_id:

Addresses as unique IDs
-----------------------

An address that consists only of a datakey and of ``field:value`` joined by ``and`` names
something, it is an ID. Everything else (``or``, ``not``, lists, regular expressions, ``:=``,
comparisons) selects data. ``is_id`` tells the difference:

   >>> RedvyprAddress('temp @ d:cam and i:img').is_id
   True
   >>> RedvyprAddress('@d:cam or d:gps').is_id
   False
   >>> RedvyprAddress('@d:=cam').is_id
   False

redvypr does not check if the fields are sufficient to be unique, this depends on the data.
Useful combinations are for example

.. code-block:: none

   temp @ i:img and di:A1B2C3      a datastream
   @d:cam and h:someredvypr        a device
   @h:someredvypr                  a redvypr host

A device name is only unique within one redvypr instance, a ``deviceid`` stays the same if the
device is renamed or connected to another computer.

An address can be changed after its creation and is therefore not allowed as a key of a
dictionary or in a set. ``key()`` returns a text that is the same for equal addresses:

   >>> a = RedvyprAddress('temp @ i:img and d:cam')
   >>> a.key()
   "temp @ d:'cam' and i:'img'"
   >>> last_values = {a.key(): 12.5}
   >>> last_values[RedvyprAddress('temp @ d:cam and i:img').key()]
   12.5


Changing and formatting addresses
---------------------------------

   >>> a = RedvyprAddress('temp @ d:cam')
   >>> a.add_filter('i', 'eq', 'img')
   >>> a.add_filter('s', 'in', ['ctd', 'adcp'], must_exist=True)
   >>> a.delete_filter('d')
   >>> a
   temp @ i:'img' and s:=['ctd', 'adcp']

``to_address_string()`` returns the address as text, optionally with selected fields only
(``k`` is the datakey):

   >>> a.to_address_string('k,i')
   "temp @ i:'img'"

Code that needs the address of each packet, e.g. for a statistic, uses
``RedvyprAddress.of_packet(data)``. It is faster than ``RedvyprAddress(data)`` as packets with
the same fields share one address. This address cannot be changed.
