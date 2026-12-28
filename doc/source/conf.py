# Configuration file for the Sphinx documentation builder.
#
# This file only contains a selection of the most common options. For a full
# list see the documentation:
# https://www.sphinx-doc.org/en/master/usage/configuration.html

# -- Path setup --------------------------------------------------------------

# If extensions (or modules to document with autodoc) are in another directory,
# add these directories to sys.path here. If the directory is relative to the
# documentation root, use os.path.abspath to make it absolute, like shown here.
#
import os
import sys
# Before the import: the redvypr of this repository, not an installed version
sys.path.insert(0, os.path.abspath("../.."))
sys.path.insert(0, os.path.abspath("_ext"))
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import redvypr
print('PATH',sys.path)

redvypr_versionfile = '../../redvypr/VERSION'
redvypr_version_f = open(redvypr_versionfile)
redvypr_version = redvypr_version_f.read().strip()
# -- Project information -----------------------------------------------------

project = 'redvypr'
copyright = '2021-2026, Peter Holtermann'
author = 'Peter Holtermann'

# The full version, including alpha/beta/rc tags
version = redvypr_version
release = redvypr_version


# -- General configuration ---------------------------------------------------

# Add any Sphinx extension module names here, as strings. They can be
# extensions coming with Sphinx (named 'sphinx.ext.*') or your custom
# ones.
# Peter: from here https://pypi.org/project/sphinx-autopackagesummary/
#extensions = ['sphinx.ext.napoleon','sphinx.ext.autosectionlabel','sphinx.ext.autosummary', 'sphinx_autopackagesummary','sphinx.ext.autodoc',]
extensions = ['sphinx.ext.napoleon',
              'sphinx.ext.autosummary',
              'sphinx.ext.viewcode',
              'sphinx.ext.autodoc',
              'myst_parser',  # the changelog is Markdown
              'redvypr_devices']  # doc/source/_ext: table of the devices
              #'sphinxcontrib.autodoc_pydantic',]


autosummary_generate = True

autodoc_mock_imports = ["time", "serial","serial.tools","datetime","logging","queue","yaml","PyQt5","pkg_resources","pyqtgraph","numpy","inspect","threading","multiprocessing","socket","argparse","importlib","glob","pathlib","signal","QtWidgets", "QtCore", "QtGui","netCDF4","copy","threading","socket","serial.tools.list_ports","redvypr.version","redvypr.files","pyqtconsole","qtawesome"]
autodoc_mock_imports.append("QTextCursor")
#autodoc_mock_imports.append("numpy.core")
autodoc_mock_imports.append("scipy")
#autodoc_mock_imports.append("numpy._core.multiarray")
autodoc_mock_imports.append("zmq")
#autodoc_mock_imports.append("redvypr.redvypr.device")
#autodoc_mock_imports.append("redvypr")
#autodoc_mock_imports.append("redvypr.redvypr")
#autodoc_mock_imports.append("redvypr.redvypr")
#autodoc_mock_imports.append("redvypr.utils")
#autodoc_mock_imports.append("redvypr.devices")
#autodoc_mock_imports.append("redvypr.devices.fileio")
#autodoc_mock_imports.append("redvypr.devices.db")
#autodoc_mock_imports.append("redvypr.devices.develop")
#autodoc_mock_imports.append("redvypr.devices.plot")
#autodoc_mock_imports.append("redvypr.devices.processing")
#autodoc_mock_imports.append("redvypr.devices.interface")
#autodoc_mock_imports.append("redvypr.devices.network")
#autodoc_mock_imports.append("redvypr.devices.test")

# Add any paths that contain templates here, relative to this directory.
templates_path = ['_templates']

# List of patterns, relative to source directory, that match files and
# directories to ignore when looking for source files.
# This pattern also affects html_static_path and html_extra_path.
exclude_patterns = ['*~']


# -- Options for HTML output -------------------------------------------------

# The theme to use for HTML and HTML Help pages.  See the documentation for
# a list of builtin themes.
#
html_theme = 'furo'
html_title = f'redvypr {version}'
html_favicon = '_static/favicon.png'
# The red of the logo as the accent color, lighter in dark mode
html_theme_options = {
    'light_logo': 'logo_light.png',
    'dark_logo': 'logo_dark.png',  # same logo with light lettering
    'sidebar_hide_name': True,  # the logo contains the name
    'light_css_variables': {'color-brand-primary': '#aa0000',
                            'color-brand-content': '#aa0000',
                            'color-brand-visited': '#aa0000'},
    'dark_css_variables': {'color-brand-primary': '#ff6b6b',
                           'color-brand-content': '#ff6b6b',
                           'color-brand-visited': '#ff6b6b'},
}

# Add any paths that contain custom static files (such as style sheets) here,
# relative to this directory. They are copied after the builtin static files,
# so a file named "default.css" will overwrite the builtin "default.css".
html_static_path = ['_static']
html_css_files = ['custom.css']
