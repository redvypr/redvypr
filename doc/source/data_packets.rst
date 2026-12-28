Data packets
============

Devices exchange data as **data packets**. A packet is a Python dictionary: each key is a
**datakey** with its data, the key ``_redvypr`` holds the information where the packet comes from.

A device sends data by putting them into its ``dataqueue``, typically in its ``start()`` function.
redvypr adds the missing information and distributes the packet to all devices that have
subscribed a matching :doc:`address <addresses>`. They read it from their ``datainqueue``.

This example sends a number from one device to another::

   import redvypr
   import time
   r = redvypr.Redvypr(hostname='otherredvypr')
   # Add a data sending device
   r1 = r.add_device('redvypr.devices.test.test_device_bare')
   # Add a receiving device
   r2 = r.add_device('redvypr.devices.test.test_device_receive')
   r2.subscribe_address('@')   # all packets
   # Clean the queue first
   print('Cleaning the queue')
   while True:
      time.sleep(0.2)
      try:
          data = r2.datainqueue.get(block=False)
          print('Got data (mostly information)',data)
      except:
          break

   print('Sending some important data')
   r1.dataqueue.put(3.1415)
   print('Wait for the data to be received by the second device')
   data = r2.datainqueue.get(block=True)
   print('Got data from r1\n',data)

The last statement shows a dictionary of the form::

   Got data from r1
   {'data': 3.1415, '_redvypr': {'tag': {'118902019882015-047': 1}, 'device': 'test_device_bare',
    'packetid': 'test_device_bare', 'host': {'host': 'otherredvypr', 'tstart': 1723435291.4256065,
     'addr': '192.168.178.157', 'uuid': '118902019882015-047'},
     'localhost': {'host': 'otherredvypr', 'tstart': 1723435291.4256065, 'addr': '192.168.178.157',
     'uuid': '118902019882015-047'}, 'publisher': 'test_device_bare', 't': 1723435292.030152,
     'devicemodulename': 'redvypr.devices.test.test_device_bare', 'numpacket': 5},
     't': 1723435292.030152}

Out of the number a dictionary with the datakey ``data`` was created. Usually a device puts a
dictionary with its own datakeys into the queue::

   data = {'temp': 12.5, 'cond': 3.1, 't': time.time()}

``t`` is the time of the data. If it is missing, redvypr adds the time at which it received the
packet. ``redvypr.redvypr_datadict.create_redvypr_dict()`` creates a packet with a packetid, a
deviceid or a sensorid.


.. _data_packets_fields:

Fields added by redvypr
-----------------------

The key ``_redvypr`` contains

``device``, ``deviceid``
    name and unique id of the device that created the packet
``packetid``
    id of the packet, the name of the device if nothing else is given. It distinguishes the
    different packets of a device
``sensor``, ``sensorid``
    type and unique id (e.g. serial number) of the sensor
``publisher``
    the device that published the packet
``host``
    the redvypr instance that created the packet, see below
``localhost``
    the redvypr instance that distributes the packet. It differs from ``host`` if the packet was
    received from another redvypr instance
``t``
    time at which the packet was created or seen first by redvypr
``numpacket``
    number of the packet
``devicemodulename``
    Python module of the device
``tag``
    how often the packet was distributed by each redvypr instance, avoids endless loops

These fields can be used to select packets, see :doc:`addresses`.


redvypr instances and devices
-----------------------------

Each redvypr instance is described by its hostinfo::

    import redvypr
    r = redvypr.Redvypr(hostname='otherredvypr')
    print(r.hostinfo)

gives::

   {'host': 'otherredvypr', 'tstart': 1723380212.3956072, 'addr': '192.168.178.157', 'uuid': '118902019882015-250'}

The ``uuid`` is new with each start. The devices of an instance have a unique name. If a second
device of the same kind is added, redvypr changes the name::

   r.add_device('redvypr.devices.test.test_device')
   r.add_device('redvypr.devices.test.test_device')
   print(r.devices[0]['device'].name)
   print(r.devices[1]['device'].name)

gives::

   test_device
   test_device_1


Datakeys
--------

Datakeys can be all texts that are supported by Python as dictionary keys. Simple names (letters,
digits and underscores, no digit at the begin) are recommended, all others have to be quoted in an
:doc:`address <addresses>`. The characters ``@``, ``:``, ``/`` and ``?`` should not be used.

These keys are used by redvypr itself: ``_redvypr``, ``_redvypr_command``, ``_deviceinfo``,
``_keyinfo`` and ``_metadata``.

Units, descriptions and the like are not part of the data, they are :doc:`metadata <metadata>`.
