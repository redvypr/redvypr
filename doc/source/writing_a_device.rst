Writing a device
================

A device is a Python file with two things:

- the variable ``redvypr_devicemodule = True``
- the function ``start()``, which does the work

Everything else is optional. The examples of this page are in the folder ``examples/writing_a_device``
of the repository.


A device that sends data
------------------------

This device reads a (simulated) thermometer.

.. literalinclude:: ../../examples/writing_a_device/thermometer.py
   :start-at: import random
   :end-before: # [config]

.. literalinclude:: ../../examples/writing_a_device/thermometer.py
   :start-after: # [start]
   :end-before: # [widget]

``start()`` runs in an own thread, or in an own process, and gets

``device_info``
   dictionary with the name of the device (``device``), the ``thread_uuid`` and more
``config``
   the configuration as a dictionary, see below
``dataqueue``
   data packets put into this queue are sent
``datainqueue``
   contains the packets the device has subscribed and commands of redvypr
``statusqueue``
   for messages about the status of the device

Rules for ``start()``:

- It must return after the command ``stop``. Test the ``datainqueue`` regularly and do not wait
  long at one place, otherwise the device cannot be stopped.
- A packet is a dictionary, see :doc:`data_packets`. ``create_redvypr_dict()`` creates one with the time ``t``
  and the name of the device.
- Do not use widgets in ``start()``, it does not run in the thread of the graphical interface.


Configuration
-------------

.. literalinclude:: ../../examples/writing_a_device/thermometer.py
   :start-after: # [config]
   :end-before: # [start]

``DeviceBaseConfig`` has the properties of the device. ``DeviceCustomConfig`` has the settings the user can
change. redvypr creates the window of *Configure* from it and saves the settings in the
configuration file. The settings are read when the device is started. More examples are in :doc:`config`.


A device that receives data
---------------------------

This device calculates the mean of several values and sends it.

.. literalinclude:: ../../examples/writing_a_device/mean_value.py
   :start-after: # [start]

The ``datainqueue`` contains the packets of all subscriptions. The address in the configuration selects the
packets with the wanted data: ``matches()`` tests the packet, ``config.datastream(data)`` returns the value. See
:doc:`addresses`.

This device has nothing to do between two packets, so it waits with ``get()``. The command ``stop``
arrives in the same queue and ends the waiting.


An own widget
-------------

Without a widget the device gets a tab with the standard buttons. The class ``RedvyprDeviceWidget``
replaces it. ``RedvyprdevicewidgetSimple`` has the buttons already, own widgets are added to its
``layout``:

.. literalinclude:: ../../examples/writing_a_device/thermometer.py
   :start-after: # [widget]

The signal ``new_data`` of the device delivers lists of packets.


Using the device
----------------

redvypr has to know the folder of the file. It is given

- at the start: ``redvypr -p examples/writing_a_device``
- in the program: *Settings*, *Devicepath*
- in the configuration file

Then the device is listed by *Add Device* under *files*. This configuration file starts both devices:

.. literalinclude:: ../../examples/writing_a_device/config.yaml
   :language: yaml

The address of a subscription needs quotes in the file, because yaml does not allow a text that begins with ``@``.
If a file has an error, redvypr writes the reason to the console at the start.

A package with several devices can be installed with pip. redvypr finds it if its name contains ``vypr``.
Its ``__init__.py`` needs ``redvypr_devicemodule = True`` too and has to import the modules of the
devices.

The page in this documentation
------------------------------

Every device that is part of redvypr has a page in ``doc/source/devices``, named like its module, e.g. ``csv_writer.rst``.
A missing page is written when the documentation is built, commit it with the device. Two directives read the code:

.. code-block:: rst

   CSV writer
   ==========

   .. redvypr-device:: csv_writer

   Own text, pictures and further sections.

   Settings
   --------

   .. redvypr-device-settings:: csv_writer

``redvypr-device``
   the ``description`` of ``DeviceBaseConfig`` and whether the device receives or sends data. With the option
   ``:docstring:`` the text at the beginning of the module is used instead of the description.
``redvypr-device-settings``
   tables of ``DeviceCustomConfig`` with the types, the defaults and the ``description`` of each ``Field``

Write own text between them, as on the page :doc:`devices/map_plot`. An existing page is never overwritten.
