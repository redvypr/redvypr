redvypr
=======

redvypr (REaltime Data Viewer and PRocessor in PYthon) connects sensors and devices, and plots,
processes, redistributes and saves their data.

.. image:: figures/redvypr_schema_v04.png
   :width: 100%
   :alt: Structure of redvypr: devices exchange data packets through the main data distribute thread

:doc:`installation`
   Install redvypr and start it from the command line.

:doc:`quickstart`
   Add devices, start them and plot their data.

:doc:`devices`
   The devices that come with redvypr.

:doc:`writing_a_device`
   Connect your own sensor or add your own processing.

.. toctree::
   :hidden:
   :maxdepth: 2
   :caption: Getting started

   redvypr
   installation
   quickstart

.. toctree::
   :hidden:
   :maxdepth: 2
   :caption: User guide

   devices
   project
   map
   data_packets
   addresses
   metadata

.. toctree::
   :hidden:
   :maxdepth: 2
   :caption: Developer guide

   writing_a_device
   config

.. toctree::
   :hidden:
   :maxdepth: 1
   :caption: Reference

   api
   changelog

.. toctree::
   :hidden:
   :maxdepth: 1
   :caption: Internals

   design_items
