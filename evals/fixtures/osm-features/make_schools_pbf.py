#!/usr/bin/env python3
"""Rebuild schools.osm.pbf from schools.osm.

schools.osm is the source: edit it, then run this script. It copies every
element of schools.osm unchanged into schools.osm.pbf with pyosmium's
SimpleWriter. pyosmium 4.4.0 (libosmium 2.23.1) writes the committed file
byte for byte. CI does not need pyosmium: tests/test_osm_features.py
(PbfFixtureTests) reads both files and compares their elements.

    python make_schools_pbf.py   # needs: pip install osmium
"""
from pathlib import Path

import osmium

HERE = Path(__file__).resolve().parent


def main() -> None:
    target = HERE / "schools.osm.pbf"
    target.unlink(missing_ok=True)  # SimpleWriter does not overwrite a file
    with osmium.SimpleWriter(str(target)) as writer:
        for element in osmium.FileProcessor(str(HERE / "schools.osm")):
            writer.add(element)


if __name__ == "__main__":
    main()
