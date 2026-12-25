# Blender Plugin: 3DCityDB / CityGML - Importer / Exporter
# Author: Virtual City Systems
# Year: 2026
# common/import_auto.py
"""CityGML import with version detection, by the shared builder (``common/unified_builder.py``), the only importer."""

from __future__ import annotations


def import_citygml_auto(filepath: str, context=None, *, import_appearance: bool = True, data: bytes | None = None) -> list:
    """Import a CityGML file (or ``data``, its content) now; returns notices for the user (large file, skipped content).

    Raises ``ImportTooLarge`` above the Load-all limit and ``ImportNotSupported`` when the file is not CityGML 2.0/3.0
    or holds nothing the add-on imports; the scene is untouched then. The add-on's own operators run the same steps as
    a job (``unified_builder.open_steps``)."""
    from .unified_builder import import_with_builder
    return import_with_builder(filepath, context, import_appearance=import_appearance, data=data)
