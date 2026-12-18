"""Platterdex — inspired by DiskTracker 2.4.7.

Built on this project's ``disktracker.py`` library. The library owns the
`.dtc` byte format. This package owns the document,
item tree and user interface. Metadata that lives in a catalog resource
fork is not available on Linux; the UI reports it as unavailable rather
than showing it as empty.
"""

__version__ = "0.1.0"
