Design
======

Dataflow and addressing
-----------------------

Each redvypr instance has a hostinfo dictionary that is created with ``create_hostinfo(hostname=...)``::

    import redvypr
    hostinfo = redvypr.create_hostinfo(hostname='someredvypr')
    r = redvypr.Redvypr(hostname='otherredvypr')
    print('Hostinfo',hostinfo)
    print('Hostinfo redvypr',r.hostinfo)

gives as result::

   Hostinfo {'host': 'someredvypr', 'tstart': 1723380212.3953316, 'addr': '192.168.178.157', 'uuid': '118902019882015-126'}
   Hostinfo redvypr {'host': 'otherredvypr', 'tstart': 1723380212.3956072, 'addr': '192.168.178.157', 'uuid': '118902019882015-250'}

   
Devices added to redvypr have a unique `name`, if more than one device of the same kind is added, redvypr automatically changes the name if necessary::

   import redvypr
   r = redvypr.Redvypr(hostname='otherredvypr')
   # Add the first device
   r.add_device('redvypr.devices.test.test_device')
   # Add the second device of the same kind
   r.add_device('redvypr.devices.test.test_device')
   print('Device 0 name',r.devices[0]['device'].name)
   print('Device 1 name',r.devices[1]['device'].name)

yields::

   Device 0 name test_device
   Device 1 name test_device_1

This information is the base to identify a datapacket. In the following a number is published by a device, typically in the `start()` function::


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

Out of a simple number a dictionary was created, which are called datapackets. Creating and dealing with datapackets
is one of the major tasks of redvypr.
A redvypr packet can be received and sent by another redvypr instance::

   import redvypr
   import time
   r = redvypr.Redvypr(hostname='veryotherredvypr')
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
   data = {'data': 3.1415, '_redvypr': {'tag': {'118902019882015-047': 1}, 'device': 'test_device_bare',
    'packetid': 'test_device_bare', 'host': {'host': 'otherredvypr', 'tstart': 1723435291.4256065,
     'addr': '192.168.178.157', 'uuid': '118902019882015-047'},
     'localhost': {'host': 'otherredvypr', 'tstart': 1723435291.4256065, 'addr': '192.168.178.157',
     'uuid': '118902019882015-047'}, 'publisher': 'test_device_bare', 't': 1723435292.030152,
     'devicemodulename': 'redvypr.devices.test.test_device_bare', 'numpacket': 5}, 't': 1723435292.030152}
   r1.dataqueue.put(data)
   print('Wait for the data to be received by the second device')
   data = r2.datainqueue.get(block=True)
   print('Got data from r1\n',data)


The result is a very similar datapacket, with a new entry called `localhost`::

   {'data': 3.1415, '_redvypr': {'tag': {'118902019882015-047': 1, '118902019882015-197': 1},
   'device': 'test_device_bare', 'packetid': 'test_device_bare',
   'host': {'host': 'otherredvypr', 'tstart': 1723435291.4256065, 'addr': '192.168.178.157',
   'uuid': '118902019882015-047'},
   'localhost': {'host': 'veryotherredvypr', 'tstart': 1723437492.1021655, 'addr': '192.168.178.157',
   'uuid': '118902019882015-197'}, 'publisher': 'test_device_bare', 't': 1723435292.030152,
   'devicemodulename': 'redvypr.devices.test.test_device_bare', 'numpacket': 5},
   't': 1723435292.030152}

Addressing the data within Python is easy if the data packet is for example in the variable called `data`::

   pi = data['data']

But how to address a certain data packet from a certain redvypr instance? This is done with a
:ref:`RedvyprAddress <design_addressing>`.


.. _design_addressing:

Addressing with RedvyprAddress
------------------------------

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

The examples below use this packet, a shortened version of the packets above:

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
^^^^^^^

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
^^^^^^^^^^^^^^^

The filter tests the fields that redvypr adds to each packet (in ``_redvypr``):

.. table:: Fields of an address
   :widths: auto

   =====  ==============  ===================================================  =====================
   Short  Long name       Meaning                                              Example
   =====  ==============  ===================================================  =====================
   d      device          name of the device                                   ``@d:cam``
   di     deviceid        unique id of the device, e.g. a serial number        ``@di:A1B2C3``
   p      publisher       publisher of the packet                              ``@p:network_device``
   i      packetid        id of the packet                                     ``@i:GPS_01``
   s      sensor          name of the sensor                                   ``@s:ctd``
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
^^^^^^^^^^^^^^^^^^^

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
^^^^^^^^^^^^^^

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
^^^^^^^^^^^^^^^^^^^^

Conditions are combined with ``and``, ``or``, ``not`` and parentheses:

   >>> RedvyprAddress('@(d:cam or d:gps) and temp > 5').matches(data)
   True
   >>> RedvyprAddress('@not d:cam').matches(data)
   False

``not`` reverses the result, also for packets without the field: ``not d:cam`` does not match
a packet without a device, ``not d:=cam`` and ``not temp > 5`` match packets without the value.


Comparing addresses with each other
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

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
^^^^^^^^^^^^^^^^^^^^^^^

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
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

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


Redvypr datapackets
-------------------

Misc notes
----------

- host
- device
- datapacket created by a device
- datakey
- datastream

address can to a host, device or a datakey




YAML configuration
------------------

redvypr can be configured by one or several yaml configuration files. The structure of the yaml file is

.. code-block::

    - deviceconfig:
    name: nclogger

   
Structure of the redvypr device modules
---------------------------------------


Devices are python modules in the subfolder `devices`.

A device needs to be able to initialized with a data queue and a command queue::

        dataqueue        = queue.Queue()
        datainqueue      = queue.Queue()
        comqueue         = queue.Queue()        
        device           = devicemodule.Device(dataqueue = dataqueue,comqueue = comqueue)
        
        
The basis functionality each device needs to have is::

		class Device():
		    def __init__(self,dataqueue=None,comqueue=None,datainqueue=None):
		        """
		        """
		        self.publish     = True # publishes data, a typical device is doing this
		        self.subscribe   = False  # subscribing data, a typical datalogger is doing this
		        self.datainqueue = datainqueue
		        self.dataqueue   = dataqueue        
		        self.comqueue    = comqueue
		        
		    def thread_status(self,status):
			""" Function that is called by redvypr, allowing to update the status of the widget according to the thread 
			"""
			pass
			
		    def start(self):
		        start(self.dataqueue,self.comqueue,self.serial_name,self.baud)
		        
		
		    def __str__(self):
		        sstr = 'serial device'
		        return sstr

The dataqueue is used by the device to push data do dsdv, the command queue is mainly used to stop the device from collecting data.

Device data is gathered by creating a thread with the function::

        devicethread = threading.Thread(target=device.start, args=(), daemon=True)
        devicethread.start()
        devicedict = {'device':device,'thread':devicethread,'procqueues':[]}


Overview of device properties
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
After initialization each device has a number of attributes::
        device.name  
        device.data_receiver
        device.data_provider
        device.statistics
        device.mp
	device.numdevice
	device.redvypr
	device.thread_status	

Optional features
^^^^^^^^^^^^^^^^^

Description variable in the module (see i.e. randdata.py)::
  
        description = 'Description of the module'
        

Data packets
------------
Datapackets sent and received from devices are realized as Python dictionaries.
A device is sending data by putting data into the dataqueue. If the data put is not a dictionary, redvypr will convert it into a redvypr data dictionary.

If a device wants
to send data it simply has to create a dictionary with a key::

   data = {}
   data['data'] = 10

A useful information that is recommended to be added by the device itself is the time::

   data['t'] = time.time()
         
If the time key is not existent, redvypr adds it automatically after it received the package.
         
For many applications it might be as well of interest what kind of data is sent.
This is realized by a dictionary with the datakey preceded by an "?"::

   data['?data'] = {'unit': V, 'type','f','description':'Voltage of an OP-Amp'}

Datakeys
^^^^^^^^

Datakeys can have all characters that are supported by Python as dictionary keys
except a number of characters that have a meaning in a :ref:`RedvyprAddress <design_addressing>`. These
**non usable** characters are: "**@**", "**:**", "**/**", "**?**".
Simple names (letters, digits and underscores, no digit at the begin) are recommended, all others
have to be quoted in an address.
redvypr uses as well a number of standard keys that cannot be used as they are added automatically:

- _redvypr: Information added/modified by redvypr about the datapacket and optionally about the datakeys
  - t: The time the packet was seen the first time by a distribute data
  - host: Information about the host of the device
  - device: The devicename
  - device_info: Information about the device, i.e. if it is subscribeable etc.
  - numpacket: The packetnumber of that device, this is counted in distribute data
- _redvypr_command: A command sent from one device to the host or another device
- _info: Additional, optional, information about the datapacket, static information
- _keyinfo: Additional, optional, information about the datakeys


Datakey info
------------

The type of data that is stored in a datakey can be described with the "_keyinfo" key, which is a dictionary with
information for each datakey::

    data['_keyinfo'] = {'adc_raw':{'unit':'V','description':'Voltage output of ADC'}}

Each key in _keyinfo represents the key in the datapacket.

Datapacket filtering and naming conventions
-------------------------------------------

A device receives datapackets from other subscribed devices with their "datain"-queue.
To distinguish which datapacket the device needs to process it is necessary
to uniquely name the device and datakey to be processed. This is done with a
:ref:`RedvyprAddress <design_addressing>`, see also :ref:`design_address_id`.




