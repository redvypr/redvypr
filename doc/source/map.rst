Map
===

The device *Map* (``redvypr.devices.plot.map_plot``) shows positions live on a map. A dashboard can
hold maps as well (*Add ...*, *Map*).

.. image:: figures/map_plot.png
   :width: 100%
   :alt: Map of the Baltic Sea with the tracks of a ship and a glider

All functions are in the menu of the map (right click). The mouse wheel zooms, dragging moves the map.
The position of the mouse is shown below the map.

Tracks
------

*Add track ...* adds the positions of a device. *Positions received* lists all devices which have sent a
latitude and a longitude, e.g. the ``nmea_parser``. Any other datastreams can be entered as an
address (see :doc:`addresses`):

- Latitude and longitude have to be in the same packet, in decimal degrees. North and east are positive.
- With a heading (degrees from north) the marker at the latest position is an arrow.
- ``nan`` is a gap in the track. Values which are no position are left out and reported once.

*Follow* moves the map when the latest position of a track comes close to the border.

Region and projection
---------------------

The projection is fitted to the region: its centre is the centre of the projection. *Use current view
as region* takes over what is seen after zooming, *Set region ...* asks for the borders. A region from
170 to -170 crosses the dateline.

*Automatic* uses Robinson for the world, a polar stereographic projection around the poles and
Lambert azimuthal equal area for everything else. *Custom* takes an EPSG code (``3035``) or a PROJ
text (``+proj=ortho +lon_0=10 +lat_0=50``).

Shoreline
---------

The shorelines are from the `GSHHG <https://www.soest.hawaii.edu/pwessel/gshhg/>`_ data set (Wessel and
Smith, 1996, version 2.3.7, GNU Lesser General Public License). The resolutions *crude* and *low*
(details of about 5 km) are part of redvypr and work without internet.

For coasts and harbours download the *binary files* (119 MB) from the GSHHG page once, unpack them and
choose the folder with *Shoreline*, *Folder with higher resolutions ...*. The map then changes to a
finer resolution when zooming in.
