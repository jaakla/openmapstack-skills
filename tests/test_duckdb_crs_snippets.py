"""Run the shipped DuckDB Spatial CRS snippets against the installed DuckDB (#204).

`formats-and-crs.md` ("DuckDB Spatial CRS strictness — the rule") and its summary
in `processing.md` make claims about how DuckDB Spatial labels and transforms
geometries. A downstream copy of `spatial-sql` (EOStage, MIT) corrected two of
them; these tests run the snippets as shipped and check each claim against the
engine. The earlier text fails them: `ST_SetCRS` on a WKB column raised a
binder error, and `ST_Transform` does not check its source argument against
the geometry's label. The duckdb-compatibility CI job runs this module on every
DuckDB version OpenMapStack supports.
"""

from __future__ import annotations

import json
from pathlib import Path
import re
import tempfile
import unittest

from openmapstack.checks.spatial import connect_spatial

REPO_ROOT = Path(__file__).resolve().parents[1]
REFERENCES = REPO_ROOT / "skills/open-map-stack/references"
GUIDE = REFERENCES / "formats-and-crs.md"
PROCESSING = REFERENCES / "processing.md"
SECTION = "## DuckDB Spatial CRS strictness — the rule"

# Tartu, lon/lat, and the same point in EPSG:3301 (PROJ cs2cs gives 6474284.184742 N, 659081.552395 E).
LON, LAT = 26.72, 58.38
EASTING, NORTHING = 659081.552395, 6474284.184742

# Earlier shipped text that the engine contradicts.
EARLIER_WKB = "SELECT ST_SetCRS(geom_wkb, 'OGC:CRS84') AS geom FROM read_parquet('layer.parquet');"
EARLIER_TRANSFORM = "The third argument is a label match against the source geometry"
EARLIER_GEOJSON = "GeoJSON readers tag `OGC:CRS84`"
EARLIER_PROCESSING = ("Reads from GeoJSON tag geometries `OGC:CRS84`",
                      "the column comes back typed as `GEOMETRY('OGC:CRS84')` — not `BLOB`")


def sql_blocks(text: str, heading: str = SECTION) -> list[str]:
    """The ```sql blocks of one level-2 section, with list indentation removed."""
    start = text.index(heading + "\n")
    end = text.find("\n## ", start + len(heading))
    section = text[start:end if end != -1 else None]
    blocks = re.findall(r"^( *)```sql\n(.*?)^\1```", section, flags=re.S | re.M)
    return ["\n".join(line[len(indent):] for line in body.splitlines()) for indent, body in blocks]


def statements(block: str) -> list[str]:
    code = "\n".join(line for line in block.splitlines() if not line.lstrip().startswith("--"))
    return [part.strip() for part in code.split(";") if part.strip()]


class ShippedSnippetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.duck = connect_spatial()
        if cls.duck is None:
            raise unittest.SkipTest("duckdb with the Spatial extension is required")
        cls.duck.execute("SET geometry_always_xy = true")
        cls.work = Path(tempfile.mkdtemp(prefix="openmapstack-crs-snippets-"))
        feature = {"type": "Feature", "properties": {"id": 1}, "geometry": {"type": "Point", "coordinates": [LON, LAT]}}
        (cls.work / "layer.geojson").write_text(json.dumps({"type": "FeatureCollection", "features": [feature]}))
        (cls.work / "crs84.geojson").write_text(json.dumps({
            "type": "FeatureCollection", "features": [feature],
            "crs": {"type": "name", "properties": {"name": "urn:ogc:def:crs:OGC:1.3:CRS84"}}}))
        cls.duck.execute(f"COPY (SELECT 1 AS id, ST_AsWKB(ST_Point({LON}, {LAT})) AS geom_wkb) "
                         f"TO '{(cls.work / 'layer.parquet').as_posix()}' (FORMAT PARQUET)")
        cls.blocks = sql_blocks(GUIDE.read_text(encoding="utf-8"))

    @classmethod
    def tearDownClass(cls) -> None:
        cls.duck.close()
        for path in sorted(cls.work.iterdir()):
            path.unlink()
        cls.work.rmdir()

    def one(self, sql: str):
        """Run SQL with the snippets' relative file names pointed at the fixture files."""
        for name in ("layer.geojson", "crs84.geojson", "layer.parquet"):
            sql = sql.replace(f"'{name}'", f"'{(self.work / name).as_posix()}'")
        return self.duck.execute(sql).fetchone()

    def assertAtKnownPoint(self, wkt: str) -> None:
        x, y = map(float, re.fullmatch(r"POINT \(([-\d.]+) ([-\d.]+)\)", wkt).groups())
        self.assertAlmostEqual(x, EASTING, delta=0.001)
        self.assertAlmostEqual(y, NORTHING, delta=0.001)

    def test_the_section_has_the_three_blocks_it_documents(self) -> None:
        self.assertEqual(len(self.blocks), 3, self.blocks)

    def test_reading_block_labels_each_layer_crs84(self) -> None:
        """Rule 1, as shipped: both statements run and label the point OGC:CRS84."""
        reads = statements(self.blocks[0])
        self.assertEqual(len(reads), 2, reads)
        for sql in reads:
            with self.subTest(sql=sql):
                labelled, wkt = self.one(f"SELECT typeof(geom), ST_AsText(geom) FROM ({sql})")
                self.assertEqual(labelled, "GEOMETRY('OGC:CRS84')")
                self.assertEqual(wkt, f"POINT ({LON} {LAT})")

    def test_the_earlier_wkb_snippet_fails_because_the_column_is_a_blob(self) -> None:
        self.assertEqual(self.one("SELECT typeof(geom_wkb) FROM read_parquet('layer.parquet')")[0], "BLOB")
        with self.assertRaisesRegex(Exception, r"(?i)st_setcrs\(BLOB"):
            self.one(EARLIER_WKB.rstrip(";"))
        self.assertNotIn(EARLIER_WKB, GUIDE.read_text(encoding="utf-8"))

    def test_st_read_labels_geojson_epsg4326_with_or_without_a_crs_member(self) -> None:
        for name in ("layer.geojson", "crs84.geojson"):
            with self.subTest(name=name):
                self.assertEqual(self.one(f"SELECT typeof(geom) FROM ST_Read('{name}')")[0], "GEOMETRY('EPSG:4326')")
        guide, processing = GUIDE.read_text(encoding="utf-8"), PROCESSING.read_text(encoding="utf-8")
        self.assertIn("`ST_Read` labels GeoJSON `EPSG:4326`", guide)
        self.assertIn("`ST_Read` labels GeoJSON `EPSG:4326`", processing)
        self.assertNotIn(EARLIER_GEOJSON, guide)
        for earlier in EARLIER_PROCESSING:
            self.assertNotIn(earlier, processing)

    def test_transform_block_gives_the_known_point(self) -> None:
        """Rule 2, as shipped: the expression transforms a CRS84-labelled point correctly."""
        expression = self.blocks[1].strip()
        self.assertTrue(expression.startswith("ST_Transform("), expression)
        wkt, = self.one(f"SELECT ST_AsText({expression}) FROM (SELECT ST_SetCRS(ST_Point({LON}, {LAT}), 'OGC:CRS84') AS geom)")
        self.assertAtKnownPoint(wkt)

    def test_transform_uses_its_source_argument_without_checking_the_label(self) -> None:
        # Lon/lat numbers mislabelled EPSG:3301: the source argument wins, with no error.
        wkt, = self.one(f"SELECT ST_AsText(ST_Transform(ST_SetCRS(ST_Point({LON}, {LAT}), 'EPSG:3301'), "
                        f"'EPSG:4326', 'EPSG:3301', always_xy := true))")
        self.assertAtKnownPoint(wkt)
        guide = GUIDE.read_text(encoding="utf-8")
        self.assertIn("DuckDB does not check `source_crs` against the geometry's label", guide)
        self.assertNotIn(EARLIER_TRANSFORM, guide)

    def test_the_two_argument_form_takes_the_source_from_the_label(self) -> None:
        wkt, = self.one(f"SELECT ST_AsText(ST_Transform(ST_SetCRS(ST_Point({LON}, {LAT}), 'OGC:CRS84'), "
                        f"'EPSG:3301', always_xy := true))")
        self.assertAtKnownPoint(wkt)
        with self.assertRaisesRegex(Exception, "must have a coordinate reference system"):
            self.one(f"SELECT ST_Transform(ST_Point({LON}, {LAT}), 'EPSG:3301', always_xy := true)")
        self.assertIn("`ST_Transform(geom, 'EPSG:3301', always_xy := true)`", GUIDE.read_text(encoding="utf-8"))
        # Unlike the four-argument form (rule 3), it labels its result with the target.
        labelled, = self.one(f"SELECT typeof(ST_Transform(ST_SetCRS(ST_Point({LON}, {LAT}), 'OGC:CRS84'), "
                             f"'EPSG:3301', always_xy := true))")
        self.assertEqual(labelled, "GEOMETRY('EPSG:3301')")
        self.assertIn("The four-argument `ST_Transform` returns a `GEOMETRY` with no CRS label; the two-argument "
                      "form labels its result with the target CRS.", GUIDE.read_text(encoding="utf-8"))

    def test_a_transformed_column_needs_its_label_before_it_is_written(self) -> None:
        """Rule 3, as shipped: without ST_SetCRS the file reads back as CRS84 with projected numbers."""
        self.duck.execute(f"CREATE OR REPLACE TEMP TABLE layer AS SELECT ST_SetCRS(ST_Point({LON}, {LAT}), 'OGC:CRS84') AS geom")
        bare = (self.work / "bare.parquet").as_posix()
        self.assertEqual(self.one(f"SELECT typeof({self.blocks[1].strip()}) FROM layer")[0], "GEOMETRY")
        self.duck.execute(f"COPY (SELECT {self.blocks[1].strip()} AS geom FROM layer) TO '{bare}' (FORMAT PARQUET)")
        labelled, wkt = self.one(f"SELECT typeof(geom), ST_AsText(geom) FROM read_parquet('{bare}')")
        self.assertEqual(labelled, "GEOMETRY('OGC:CRS84')")
        self.assertAtKnownPoint(wkt)

        statement, = statements(self.blocks[2])
        kept = (self.work / "kept.parquet").as_posix()
        self.duck.execute(f"COPY ({statement}) TO '{kept}' (FORMAT PARQUET)")
        labelled, wkt = self.one(f"SELECT typeof(geom), ST_AsText(geom) FROM read_parquet('{kept}')")
        self.assertEqual(labelled, "GEOMETRY('EPSG:3301')")
        self.assertAtKnownPoint(wkt)


if __name__ == "__main__":
    unittest.main()
