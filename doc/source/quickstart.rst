Quickstart
==========

This page shows how to plot data of a test device. No sensor is needed. redvypr has to be
installed, see :doc:`installation`.

1. Start redvypr::

      redvypr

   The tab *Home* lists all devices, it is still empty.

2. Click *Add Device*. Choose ``test_device`` (in *redvypr*, *devices*, *test*) and click *Add*, then
   choose ``XYPlotDevice`` (in *plot*) and click *Add*. Each device gets an own tab.

3. Go to *Home* and click *Start* of the test device. The number of published packets increases.

4. Go to the tab of the plot. Right click into the plot, *Add line*. Double click on ``y_addr``, choose
   the datastream ``sine_rand`` of the test device and click *Apply*. Click *Apply* of the window.

5. Go to *Home* and click *Start* of the plot.

.. image:: figures/quickstart_xyplot.png
   :width: 600
   :alt: Plot of the datastream sine_rand of the test device

``y_addr`` is an address. It can be typed as well, e.g. ``sine_rand @ d:test_device``: the data ``sine_rand``
of the device ``test_device`` (use the name shown in *Home*). The window for the choice uses the id of the
packet (``i:``), which is the name of the device if the device does not set another one. See
:doc:`addresses`.


Saving the configuration
------------------------

*File*, *Save* writes all devices and their settings into a yaml file. redvypr is started with it by::

   redvypr -c config.yaml

With the option *Autostart* in the dialog, the devices are started as well.


Where to go from here
---------------------

- :doc:`devices`: what comes with redvypr, e.g. to read a serial interface or to save data
- :doc:`data_packets`: how the data look like
- :doc:`writing_a_device`: reading your own sensor
