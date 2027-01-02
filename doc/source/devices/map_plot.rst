Map
===

The device *Map* (``redvypr.devices.plot.map_plot``) shows positions live on a map. A dashboard can
hold maps as well (*Add ...*, *Map*).

.. image:: /figures/map_plot.png
   :width: 100%
   :alt: Map of the Baltic Sea with the tracks of a ship and a glider

All functions are in the menu of the map (right click). The mouse wheel zooms, dragging moves the map.
The position of the mouse is shown below the map.

Layers
------

The list beside the map shows everything that is drawn, like the layers of a GIS. It is shown and hidden with *Layers* below
the map or in the menu.

- *Add layer* adds a track, a GeoTIFF or netCDF grid, a CSV file or a file with lines and points, or loads a library of stations. Files stay where they are, the
  configuration contains their path.
- The check box shows and hides a layer. A hidden track goes on collecting positions.
- The upper layers cover the lower ones. Drag them or use the arrows to change the order. New rasters are put below the tracks.
- A double click opens the settings. A right click has *Zoom to layer* and *Remove*, for a track also *Follow* and *Clear*.
- A warning sign shows that a file could not be read, the reason is shown when the mouse is over it.

The second list has what keeps its place: stations of each library and events above the layers, graticule and shoreline
above the rasters at the bottom of the list. The latest position of a track is always above everything.

Tracks
------

*Add layer*, *Track ...* adds the positions of a device. *Positions received* lists all devices which have sent a
latitude and a longitude, e.g. the ``nmea_parser``. Any other datastreams can be entered as an
address (see :doc:`/addresses`):

- Latitude and longitude have to be in the same packet, in decimal degrees. North and east are positive.
- With a heading (degrees from north) the marker at the latest position is an arrow.
- ``nan`` is a gap in the track. Values which are no position are left out and reported once.

To try the map without a GPS add the device *Test position*
(``redvypr.devices.test.test_position``): a simulated ship on the Baltic Sea, which sends ``lat``, ``lon``,
``cog`` (course) and ``sog`` (speed). It follows waypoints, a circle or a random course, 600 times faster
than a real one by default.

*Follow* moves the map when the latest position of a track comes close to the border.

Region and projection
---------------------

The projection is fitted to the region: its centre is the centre of the projection. *Use current view
as region* takes over what is seen after zooming, *Set region ...* asks for the borders. A region from
170 to -170 crosses the dateline.

*Automatic* uses Robinson for the world, a polar stereographic projection around the poles and
Lambert azimuthal equal area for everything else. *Custom* takes an EPSG code (``3035``) or a PROJ
text (``+proj=ortho +lon_0=10 +lat_0=50``).

Scale
-----

The bar at the lower left has a round length in kilometres or nautical miles (*Scale* in the menu, also both or off). No
projection has the same scale everywhere: the length is right at the place of the bar. On the map of a measuring area it
fits everywhere, on a map of the world it does not. Distances are measured exactly with *Measure distance*.

Measure distances, read positions
---------------------------------

*Measure distance* in the menu (right mouse button) starts measuring. Each click adds a point, a double
click, ``Esc`` or *Finish* ends it, ``Backspace`` removes the last point. The map shows the distance and
the course of each leg, the bar below the map the sum and the time of travel at the given speed.

Clicks near a ship or near the cursor take exactly its position. Such a point moves with the ship, e.g.
to see the distance that is left. *Copy* copies the points as a table for a spreadsheet.

Distances are the shortest way on the WGS84 ellipsoid, they do not depend on the projection. The course
is the one at the beginning of a leg. nmi are nautical miles.

*This position* in the menu copies the position where the menu was opened, or sets the cursor there. The
*cursor* is a cross that stays on the map and can be moved with the mouse. It shows its position and the
values of the raster layers, e.g. the depth.

Stations
--------

Stations are named positions: planned CTD casts, moorings, waypoints. They have a type, a depth, a group
(e.g. a transect), an order in the group and a comment. The menu *Stations* creates them where the menu
was opened, at the ship, at the cursor or with typed coordinates. ``54.5083``, ``54,5083``, ``54 30.5 N``
and ``54°30'30"N`` are understood. The depth is suggested from a raster layer, if there is one.

A right click on a station offers *Edit*, *Move*, *Measure from here* and *Remove*. Stations can only be
dragged after *Move*, and only *Save position* changes them. *List* shows all stations with distance, course and time
of travel from a ship or the cursor (with the speed of the distance measurement). A double click shows
the station on the map.

**Saving.** Stations are items of the :doc:`metadata </metadata>`, all maps show the same ones. They
are saved in library files, see `Libraries of stations and events`_. The configuration of redvypr contains the
path of a library, not its stations. Without a library the stations are saved in the configuration. They go into the first station library as soon as there is one.

**Events.** A station is the planned place, an event is what happened there. *Start event here* in the menu of a
station creates an event with the time of the computer (UTC) and the position of the ship, *End event* finishes it. redvypr asks if
the ship is more than 2 km away or its position is older than a minute. A station can have any number of events. On the
map a station is filled if it is open, larger with an orange border while an event is running, and hollow if
it is done. The list shows the state, the number of events and the time of the last one.

The state is computed from the events that are loaded, the stations themselves are not changed. So a plan can be used again
for the next cruise: unload the library with the old events. An event keeps the planned position of its station, also if the station
is moved or removed afterwards.

An event does not need a station. *Events*, *New event here* creates one at the clicked position, *New event at <ship>* one
at the latest position of a track. The dialog asks for name, type, start, end and comment and offers a station which is
less than 2 km away. It is the same form as in the device ``event``. An event is running (its end is open), a moment (e.g. a note) or has an end. It is shown as a
diamond: orange while it is running, grey afterwards, with a line to its end position. The menu of the
diamond (right click) ends, edits or removes it, a left click shows the details, a double click opens the form. Events at
a station which is on the map are shown by the station only, *Events* in the menu of the station edits them. An event that was started at a ship gets the position of the ship as its end position.

**One click.** The buttons below the map (*Events*, *Show buttons*) save an event of this moment (*Event now*) or start and stop a
measurement, with the position of the track. If there are several tracks, it is the followed one, else a menu asks which. If there
is a device ``event``, its live values are saved too. The part of a track during a measurement is marked: orange while
it is running, blue afterwards. It is the track with the position the measurement has as a datastream, as far as the map still has
its positions (*Number of positions* of the track).

*Events*, *List* shows all events, also the ones without a position, with their state and library. A double click opens
the form, *Show on the map* moves the view there. A right click on the table chooses the columns.

The device ``event`` (Measurement) has the same list and the same form. Above the list it shows the latest values of the
datastreams chosen there: a position (*Position* offers the ones found in the data) and any others, e.g. a temperature
(*Add datastream*). They stay subscribed and are saved in the configuration. A double click on a name changes it. *Event now* saves an event with the time, the
position and all values of this moment, a comment can be added later. Values older than a minute are grey, their age is saved with the
event. The form of a new event can follow datastreams until it is saved.

**Measurements.** A measurement is a period with datastreams which belong together: an event of the type ``measurement``
with a start, an end, datastreams and contacts. *Start measurement* in the device ``event`` starts one, *Stop* ends it. It takes the
datastreams and contacts of the last measurement, the first one the live values shown. All of it can be changed in the
form, also afterwards. The list shows for each event the measurements during which it started, according to the times.
A measurement only marks the period: the data are recorded by a writer (e.g. ``sqlite_writer``) which has to run.
*Data ...* in the list checks whether its data are complete and exports them, see :doc:`/project`.

New events go into the library chosen
there or on the map, e.g. ``EMB300_events.yaml``. It has to be saved, like a library of stations. With
*Database ...* they go into the SQLite database with the data instead and are saved at once, see :doc:`/project`. In the
device only new events follow the live position and time, an existing one is changed only by hand or with *Auto update*.

**CSV.** *Import CSV* reads tables with the separators comma, semicolon, tab or space, with or without a line with
the names of the columns. Separator and columns are found out and can be changed. A preview shows which
stations are new, changed (and how far they move) or unchanged, and which lines cannot be read. The positions can be in all
the forms above, also latitude and longitude in one column. Fields which are not in the file, or empty, keep their
values. Other columns are kept as further fields. The new stations go into a library, which can be created with the
import; it has to be saved afterwards.

*Export CSV* in the menu of a library (*Libraries*) or in the list writes a table which can be imported again.

.. code-block:: text

   station;latitude;longitude;depth;type
   TF271;57 19.2 N;20 03.0 E;240;CTD
   GB1;57,3667;20,3333;210;mooring

The name of a station is unique, also over several libraries: with the same name in two libraries it is the same
station. Use names like ``EMB300_TF271`` if two cruises have different stations of the same name.

Libraries of stations and events
--------------------------------

The menu *Libraries* shows all item libraries that are loaded in redvypr, also the ones loaded in the Metadata window:

- *New library* creates an empty file for stations, for events or for both. Sensors and other items are never saved
  into it. Separate files are useful if the same stations are used again on another cruise.
- *Load library* loads a file. Several libraries can be loaded, the stations of each have their own color.
- *Save all* writes all libraries with changes, also the ones with sensors or calibrations.

Each library has its own menu. *New stations go here* and *New events go here* choose where new ones are saved. The choice for
events is the same for all maps and the device ``event``. Both libraries are shown at the bottom right of the map, with
the number of changes that are not saved yet. A library which is made for other items only can be saved and
unloaded here, but not chosen. *Unload* takes a library and its contents out of redvypr. The file stays.

Color a track by a measured value
---------------------------------

*Color by value* in the settings of a track takes the address of a measured value, e.g.
``temp@d:'ctd'``. It can be sent by another device than the position. The color bar shows its unit, if
the metadata contain one, and the last value is written next to the name of the track.

If a packet has the position and the value, they belong together. Otherwise each position gets the value
nearest in time, if it is not farther away than *Largest time to the value* (10 s by default). Positions
without a value have the color of the track. Compared are the times at which redvypr has received the
packets, so the clocks of the devices do not need to agree.

The *Color range* is fitted to the values of the track or fixed. After choosing another value the old
positions stay without a value, only new ones are colored.

Raster layers: GeoTIFF, bathymetry, contour lines
-------------------------------------------------

Raster layers need the package rasterio, which is not installed with redvypr by default:

.. code-block:: bash

   pip install redvypr[map]

*Add layer*, *GeoTIFF or netCDF grid ...* adds a file. The files can have any coordinate system:

- **GeoTIFF** with values (heights, depths) or as a colored picture, e.g. a nautical chart
- **netCDF grids** like `GEBCO <https://www.gebco.net>`_ or `EMODnet bathymetry
  <https://emodnet.ec.europa.eu/en/bathymetry>`_
- all other formats of GDAL, e.g. ``.asc`` or ``.bag``

The settings of a layer:

- *Color map*: ``topography`` has the coast always at 0, ``bathymetry`` is made for depths.
- *Color range*: fitted to the values on the map, or fixed, so that the colors do not change with the zoom.
- *Show values from, to*: other values are transparent. *Water only* keeps the land of the map.
- *Contour lines*: ``off``, ``auto``, ``every 10`` or a list like ``-100, -50, -20``. The lines are
  computed from the values. For a layer with lines only switch off *Show colors*.

The value below the mouse is shown next to the position. The files stay where they are, the
configuration contains their path only.

Only the part of a file which is seen is read, in the background. Very large files are slow when the
whole file is seen, unless they contain overviews. They are added to a GeoTIFF with
``rio overview --build 2,4,8,16,32 file.tif`` (this changes the file).

CSV files
---------

*Add layer*, *CSV file ...* shows the positions of a table, e.g. samples, planned positions or a track of an earlier measurement:

- The delimiter, the header and the columns of latitude and longitude are found automatically, otherwise choose the columns.
  Positions can be decimal degrees (also with a decimal comma) or like ``54 30.5 N``.
- *Names* are shown at the points as far as there is space. *Color by value* colors points and line by a column.
- With a *Width of the line* the positions are connected in the order of the file. Lines without a position are gaps, their
  number is shown in the list of the layers when the mouse is over the name.
- The name and the value of a point are shown when the mouse is near it.

The file is only shown and stays as it is. When it has changed, right click on the layer, *Read the file again*. To work with the
positions, e.g. to start events there, import them as stations instead (*Stations*, *Import CSV ...*).

Download maps
-------------

*Add layer*, *Download ...* gets free maps from the internet and shows them as layers:

============================  ============  ==========================================  =====================
Data                          Resolution    What                                        License
============================  ============  ==========================================  =====================
EMODnet Bathymetry            115 m         depths of the European seas                 CC BY 4.0
ETOPO 2022                    450 m         depths and heights, whole earth             free
Copernicus DEM GLO-30         30 m          heights of the land                         free with attribution
Coastline of OpenStreetMap    very fine     lines of the coast, harbours, piers         ODbL
Sea marks of OpenStreetMap    points        buoys, beacons, wrecks, rocks               ODbL
GSHHG shoreline               up to 100 m   fine shorelines and land, whole earth       LGPL
============================  ============  ==========================================  =====================

#. Zoom to the region, then open the window. The region is the one of the map, it can be changed.
#. Select the data. The size of the download is estimated, a region which is too large is refused with the reason.
#. *Download*. It goes on in the background when the window is closed.

The files are saved in the folder ``maps/downloads`` of the project, without a project redvypr asks for a folder once. They are
used without internet afterwards. What is already there is not loaded again unless this is chosen. Beside each file is a text
``....source.txt`` with the source, the license and the date. The source is also shown at the lower right of the map, keep it
there in pictures which are published: the licenses require it.

**The maps are not made for navigation.** The sea marks of OpenStreetMap are neither complete nor checked.

The depths and heights need the package rasterio (``pip install redvypr[map]``). Together they show land and sea: EMODnet
shows the water only, Copernicus the land only. Land below the level of the sea stays transparent.

The GSHHG shorelines (119 MB, a slow server) replace the coarse ones of the map. An interrupted download goes on where it has
stopped.

Lines and points: GeoJSON, Shapefile, GeoPackage
------------------------------------------------

*Add layer*, *Lines and points ...* shows files of a GIS, e.g. the borders of an area, planned transects or cables. Draw them
in QGIS and export them as GeoJSON or GeoPackage.

- **Names on the map** are the texts of a property. The properties of a line or point are shown when the mouse is near it.
- Areas are shown with their outline, they are not filled.
- The coordinate system is read from the file. A Shapefile without its ``.prj`` and a GeoPackage without a known system
  need it in the settings, e.g. ``EPSG:4326`` for longitude and latitude. redvypr does not guess it.
- A Shapefile consists of several files (``.shp``, ``.shx``, ``.dbf``, ``.prj``), keep them together. *Collect files* in the tab
  *Project* does so.
- A GeoPackage can have several layers, choose one in the settings and add the file again for another one.
- Points with a property ``marker-color`` (e.g. ``#d00000``) have this color.

The files are only shown. After a change right click on the layer, *Read the file again*.

Shoreline
---------

The shorelines are from the `GSHHG <https://www.soest.hawaii.edu/pwessel/gshhg/>`_ data set (Wessel and
Smith, 1996, version 2.3.7, GNU Lesser General Public License). The resolutions *crude* and *low*
(details of about 5 km) are part of redvypr and work without internet.

For finer coasts choose *GSHHG shoreline* in *Add layer*, *Download ...*. Without internet on this computer get the *binary
files* (119 MB) from the GSHHG page elsewhere, unpack them and choose the folder with *Shoreline*, *Folder with higher resolutions ...*. The map then changes to a
finer resolution when zooming in.

Settings
--------

.. redvypr-device-settings:: map_plot
