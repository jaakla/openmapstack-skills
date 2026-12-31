"""The OSM features reference (osm-features.md).

The dedup section moved from analytics.md stays whole and linked, and the
shipped SQL snippets run offline on a synthetic extract: duplicate encodings of
one POI collapse, also across what was a grid-cell edge (#335), a building
inside a campus area joins the campus, a CRS whose unit is an angle is
refused before grouping, a projected unit that is not a metre on the ground
(a foot, Web Mercator's stretched metre) is measured and converted, and a CRS
whose unit varies across the data is refused, the kept feature is pinned, a multipolygon
assembles with its hole, and the output carries the extract date, the ODbL license and the
credit, each with its URL, and a provenance record; the text states
ODbL's share-alike terms. schools.osm.pbf, the fixture for ST_ReadOSM, holds the
same elements as schools.osm. The dedup table, the snippet and the
provenance record state one distance, and the text states the rule, the three
limits of distance grouping and the check against an independent register.
"""
from __future__ import annotations

from contextlib import contextmanager
from decimal import ROUND_HALF_UP, Decimal
from functools import lru_cache
import functools
import hashlib
import http.server
import itertools
import json
import math
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock
import urllib.request
from xml.etree import ElementTree

from openmapstack.checks.spatial import EXTENSION_DIR_ENV, connect_spatial

ROOT = Path(__file__).resolve().parents[1]
CANONICAL = ROOT / "skills/open-map-stack/references/osm-features.md"
ANALYTICS = ROOT / "skills/open-map-stack/references/analytics.md"
FIXTURE = ROOT / "evals/fixtures/osm-features/schools.osm"
# schools.osm as PBF, for ST_ReadOSM: evals/fixtures/osm-features/make_schools_pbf.py rebuilds it, and
# PbfFixtureTests checks that it holds the same elements.
PBF_FIXTURE = ROOT / "evals/fixtures/osm-features/schools.osm.pbf"
READ_OSM_SENTENCE = ("`ST_ReadOSM` reads a `.osm.pbf` file faster, but it returns raw nodes, ways and relations: "
                     "tags and member references, with no geometry for ways or relations. "
                     "Use `ST_Read` when areas or relations count.")
# One school as a node and a building 12 m apart, on both sides of an 80 m grid-cell edge: the grid the
# snippet used before #335. DistanceGroupingTests builds the same case from the snippet's own distance.
STRADDLE_FIXTURE = ROOT / "evals/fixtures/osm-features/straddle.osm"
# GDAL's osmconf.ini, for a DuckDB Spatial build without GDAL's data files.
OSM_CONFIG_FIXTURE = ROOT / "evals/fixtures/osm-features/gdal-data/osmconf.ini"
DEDUP_HEADING = "### OSM POIs need spatial dedup before counting"
DEDUP_ANCHOR = "osm-pois-need-spatial-dedup-before-counting"
DISTANCE_ROWS = (
    "| schools | 100 m (campus-sized) |",
    "| kindergartens | 80 m |",
    "| pharmacies | 30 m |",
    "| groceries | 30 m |",
    "| healthcare | 50 m |",
    "| public-transport stops | 30 m |",
)


def github_slug(heading: str) -> str:
    """GitHub's anchor for a Markdown heading line."""
    text = heading.lstrip("#").strip().lower()
    text = re.sub(r"[^\w\- ]", "", text)
    return text.replace(" ", "-")


def section_body(text: str, heading: str) -> list[str]:
    """Lines after ``heading`` up to the next heading of any level."""
    lines = text.splitlines()
    start = lines.index(heading) + 1
    body = []
    for line in lines[start:]:
        if line.startswith("#"):
            break
        body.append(line)
    return body


# The executed snippets: one ```sql block under each heading, run in this order.
SNIPPET_HEADINGS = (
    "## Tags, element types and geometry",
    DEDUP_HEADING,
    "## Count and write with provenance",
)
CACHE_INSTRUCTION = "Make a `cache` directory inside the output directory"
CWD_INSTRUCTION = "run the statements below with the output directory as the working directory"
OSM_CONFIG_ERROR = "Could not parse configuration file for OSM import"
OSM_CONFIG_REMEDY = "open_options = ['CONFIG_FILE=<path to osmconf.ini>']"
OSM_CONFIG_RECORD = "record its path and SHA-256 in `osm_config` in the provenance record"
OSM_CONFIG_DEFAULT = "'default' AS osm_config"
EXTRACT_DATE = "2026-01-01"
DEFAULT_SUBSTITUTIONS = {
    "'<pinned extract file>'": "'schools.osm'",
    "'<source URL>'": "'https://example.invalid/osm/schools.osm'",
    "'<extract date>'": f"'{EXTRACT_DATE}'",
}
PROVENANCE_KEYS = {
    "source_url", "extract_date", "sha256", "tag_filter", "raw_features", "features",
    "dedup_distance_m", "metric_crs", "metres_per_crs_unit", "dedup_distance_crs_units", "osm_config",
    "duckdb_version", "spatial_version", "license", "license_url", "attribution", "attribution_url",
}
ATTRIBUTION = "© OpenStreetMap contributors"
# The ODbL 1.0 text, and the page that the credit to OpenStreetMap contributors links to.
LICENSE_URL = "https://opendatacommons.org/licenses/odbl/1-0/"
ATTRIBUTION_URL = "https://www.openstreetmap.org/copyright"
SHARE_ALIKE = ("ODbL is share-alike. A derived database that is used publicly, such as the features file, "
               "must be offered under ODbL or a compatible license. A produced work, such as a map or a count in "
               "a report, needs the credit and a statement that the data is available under ODbL; when it comes "
               "from a derived database, also offer that database or the method that made it.")
# The snippet's tag filter and the table row that gives its distance.
SNIPPET_CATEGORY = ("amenity=school", "schools")
DISTANCE_LIMITS = (
    "Two distinct places within the distance of each other count once.",
    "A chain of features, each within the distance of the next, merges into one group however long it is.",
    "One place whose features lie farther apart than the distance counts more than once,",
)
# The rule, what to report and how to check the count, under the dedup heading of every shipped copy.
DEDUP_RULE_SENTENCES = (
    "A feature joins a group when it lies within the distance of any feature in that group.",
    "Each group counts once.",
    "Distance grouping has three limits.",
    "State the distance with the count.",
    "A group with many features is a sign that the distance is too large for the area, and it slows the "
    "query: check the size of the largest group.",
    "Check the count against an independent register of the same features for the same area, such as an "
    "official register of schools, and report both counts.",
    "A large gap means the distance or the tag filter does not fit the area.",
    "`merged_count` is the number of raw features in the group, the kept feature included.",
    "Among names of equal length it is the first in OSM file order: nodes before ways before relations, "
    "and within a type the smallest id, compared as a number.",
    "The id alone does not decide, because a node, a way and a relation can share one.",
)
# Before the dedup heading: distances are measured between the features, not their points.
DISTANCE_BASIS = ("The dedup below measures distances between the features themselves, so a building inside a "
                  "campus area lies at distance 0 from it.")


def sql_blocks_by_heading(text: str) -> dict[str, list[str]]:
    """Each heading line mapped to the ```sql blocks that follow it before the next heading."""
    blocks: dict[str, list[str]] = {}
    heading = None
    lines = text.splitlines()
    index = 0
    while index < len(lines):
        line = lines[index]
        if line.strip() == "```sql":
            end = lines.index("```", index + 1)
            blocks.setdefault(heading, []).append("\n".join(lines[index + 1:end]))
            index = end + 1
            continue
        if re.match(r"#{1,6} ", line):
            heading = line
        index += 1
    return blocks


def shipped_snippets(text: str, substitutions: dict[str, str]) -> list[str]:
    blocks = sql_blocks_by_heading(text)
    snippets = []
    for heading in SNIPPET_HEADINGS:
        found = blocks.get(heading, [])
        if len(found) != 1:
            raise AssertionError(f"expected one sql block under {heading!r}, found {len(found)}")
        snippets.append(found[0])
    joined = "\n".join(snippets)
    for placeholder in substitutions:
        if placeholder not in joined:
            raise AssertionError(f"placeholder {placeholder} is missing from the shipped snippets")
    resolved = []
    for snippet in snippets:
        for placeholder, value in substitutions.items():
            snippet = snippet.replace(placeholder, value)
        left = re.findall(r"'<[^'>]+>'", snippet)
        if left:
            raise AssertionError(f"placeholder(s) left after substitution: {left}")
        resolved.append(snippet)
    # The moved dedup query is a bare SELECT; the next section names it table pois.
    resolved[1] = "CREATE TABLE pois AS\n" + resolved[1]
    return resolved


# GDAL's own HTTP client, which DuckDB Spatial's ST_Read uses for /vsicurl/ and
# URLs, does not go through Python's sockets. GDAL reads these settings from the
# environment on each request: a dead proxy and an impossible file extension.
GDAL_OFFLINE = {
    "GDAL_HTTP_PROXY": "127.0.0.1:9",
    "CPL_VSIL_CURL_ALLOWED_EXTENSIONS": ".network-is-stubbed-out",
    "NO_PROXY": "",
    "no_proxy": "",
}
READ_TARGET = re.compile(r"(?:ST_Read|ST_ReadOSM|read_blob|read_parquet|read_csv|read_json)\('([^']*)'|FROM '([^']*)'")


@contextmanager
def no_network():
    def refuse(*args, **kwargs):
        raise OSError("network access is stubbed out in this test")

    with mock.patch.object(socket.socket, "connect", refuse), \
            mock.patch.object(socket, "create_connection", refuse), \
            mock.patch.dict(os.environ, GDAL_OFFLINE):
        yield


def network_reads(snippets: list[str]) -> list[str]:
    """The files the snippets read that are URLs or GDAL virtual network paths."""
    targets = [first or second for snippet in snippets for first, second in READ_TARGET.findall(snippet)]
    return [target for target in targets if "://" in target or target.startswith("/vsi")]


@contextmanager
def working_directory(path: Path):
    previous = Path.cwd()
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(previous)


def spatial_connection_or_skip():
    connection = connect_spatial(config={
        "autoinstall_known_extensions": False,
        "autoload_known_extensions": False,
    })
    if connection is None:
        if os.environ.get(EXTENSION_DIR_ENV):
            raise AssertionError(f"DuckDB Spatial did not load from {EXTENSION_DIR_ENV}")
        raise unittest.SkipTest("DuckDB Spatial is not available offline")
    return connection


_OSM_DRIVER_PROBE = """
import sys
from openmapstack.checks.spatial import connect_spatial
connection = connect_spatial(config={"autoinstall_known_extensions": False,
                                     "autoload_known_extensions": False})
try:
    connection.execute("SELECT count(*) FROM ST_Read(?, layer = 'points')", [sys.argv[1]])
except Exception as error:
    print(str(error).splitlines()[0])
"""


@lru_cache(maxsize=None)
def osm_driver_error() -> str:
    """The first error line of an OSM read in a fresh process, or '' if it works.

    A failed OSM open leaves GDAL unable to open that file again in the same
    process, so the probe runs apart.
    """
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(ROOT), env.get("PYTHONPATH")]))
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    result = subprocess.run(
        [sys.executable, "-c", _OSM_DRIVER_PROBE, str(FIXTURE)],
        capture_output=True, text=True, env=env, timeout=120, check=False,
    )
    if result.returncode != 0:
        raise AssertionError(f"OSM driver probe failed: {result.stderr.strip()[-500:]}")
    return result.stdout.strip()


def expected_osm_config() -> str:
    """The `osm_config` value the provenance record should hold on this DuckDB Spatial build."""
    if not osm_driver_error():
        return "default"
    digest = hashlib.sha256(OSM_CONFIG_FIXTURE.read_bytes()).hexdigest()
    return f"{OSM_CONFIG_FIXTURE} sha256:{digest}"


def apply_shipped_osm_config_remedy(text: str, snippets: list[str]) -> list[str]:
    """Follow the shipped remedy when this DuckDB Spatial build lacks GDAL's data files.

    Builds differ (see docs/maintainers/debugging.md, "Some DuckDB Spatial builds
    cannot read an OSM file"), so the build is probed in a fresh process first.
    """
    error = osm_driver_error()
    if not error:
        return snippets
    if OSM_CONFIG_ERROR not in error:
        raise AssertionError(f"DuckDB Spatial cannot read the OSM fixture: {error}")
    if OSM_CONFIG_ERROR not in text or OSM_CONFIG_REMEDY not in text or OSM_CONFIG_RECORD not in text:
        raise AssertionError(f"the shipped text does not say how to recover from: {error}")
    option = OSM_CONFIG_REMEDY.replace("<path to osmconf.ini>", str(OSM_CONFIG_FIXTURE))
    pattern = re.compile(r"(ST_Read\('[^']*', layer = '[a-z_]+')\)")
    fixed = [pattern.sub(lambda match: f"{match.group(1)}, {option})", snippet) for snippet in snippets]
    if fixed == snippets:
        raise AssertionError("no ST_Read(..., layer = ...) call to apply the remedy to")
    if not any(OSM_CONFIG_DEFAULT in snippet for snippet in fixed):
        raise AssertionError(f"no {OSM_CONFIG_DEFAULT} in the provenance snippet to record the remedy in")
    recorded = expected_osm_config().replace("'", "''")
    return [snippet.replace(OSM_CONFIG_DEFAULT, f"'{recorded}' AS osm_config") for snippet in fixed]


def dedup_parameters(text: str) -> tuple[int, str]:
    """The distance and the metric CRS that the shipped dedup snippets use."""
    blocks = sql_blocks_by_heading(text)
    distances = set(re.findall(r"ST_DWithin\(a\.geom_m, b\.geom_m, (\d+)\)", blocks[DEDUP_HEADING][0]))
    # Matched with or without always_xy, so that dropping it fails on coordinates, not here.
    crs = set(re.findall(r"ST_Transform\((?:ST_PointOnSurface\(geom\)|geom), '([^']+)'(?:, always_xy := true)?\)",
                         blocks["## Tags, element types and geometry"][0]))
    if len(distances) != 1 or len(crs) != 1:
        raise AssertionError(f"expected one distance and one metric CRS, found {distances} and {crs}")
    return int(distances.pop()), crs.pop()


def raw_pois_statement(text: str) -> str:
    """The shipped statement that makes table raw_pois from the cached features."""
    block = sql_blocks_by_heading(text)["## Tags, element types and geometry"][0]
    found = re.findall(r"^CREATE TABLE raw_pois AS\n.*?;", block, re.M | re.S)
    if len(found) != 1:
        raise AssertionError(f"expected one CREATE TABLE raw_pois statement, found {len(found)}")
    return found[0]


def dedup_rows(connection, text: str, raw_pois_sql: str, parameters: dict,
               columns: str = "osm_id, name") -> list[tuple]:
    """``columns`` per group: the shipped dedup query run on a synthetic raw_pois table."""
    connection.execute(f"CREATE OR REPLACE TABLE raw_pois AS {raw_pois_sql}", parameters)
    query = sql_blocks_by_heading(text)[DEDUP_HEADING][0].rstrip().rstrip(";")
    return connection.execute(f"SELECT {columns} FROM ({query}) ORDER BY 1").fetchall()


def table_distances(text: str) -> dict[str, int]:
    """Category to distance in metres, from the table under the dedup heading."""
    rows = re.findall(r"^\| ([^|]+?) \| (\d+) m\b[^|]*\|$", "\n".join(section_body(text, DEDUP_HEADING)), re.M)
    return {category: int(metres) for category, metres in rows}


def recorded_distance(text: str) -> int:
    """The dedup distance that the provenance snippet writes, in metres and converted to units of the CRS."""
    block = sql_blocks_by_heading(text)["## Count and write with provenance"][0]
    found = re.findall(r"^\s*(\d+) AS dedup_distance_m,", block, re.M)
    converted = re.findall(r"^\s*(\d+) / \(SELECT any_value\(metres_per_crs_unit\) FROM pois\) AS dedup_distance_crs_units,",
                           block, re.M)
    if len(found) != 1 or found != converted:
        raise AssertionError(f"expected one dedup_distance_m and the same distance converted to CRS units in the "
                             f"provenance snippet, found {found} and {converted}")
    return int(found[0])


def force_spill(connection) -> list[str]:
    """Make DuckDB write temporary files, and return their paths as DuckDB reports them.

    DuckDB creates its temp directory only when a query spills, and the fixture
    is too small to spill. A sort larger than a small memory limit does. DuckDB
    removes the files and the directory it made when the connection closes.
    """
    connection.execute("SET memory_limit = '32MB'; SET threads = 1")
    connection.execute("CREATE TEMP TABLE spill_probe AS "
                       "SELECT md5(i::VARCHAR) AS h FROM range(2000000) r(i) ORDER BY h")
    paths = [row[0] for row in connection.execute("SELECT path FROM duckdb_temporary_files()").fetchall()]
    if not paths:
        raise AssertionError("the sort did not spill: DuckDB wrote no temporary file")
    return paths


def run_shipped_snippets(out_dir: Path, text: str | None = None,
                         substitutions: dict[str, str] = DEFAULT_SUBSTITUTIONS,
                         working_dir: Path | None = None, while_open=None, fixture: Path = FIXTURE):
    """Run the osm-features.md snippets in ``out_dir`` on the fixture extract.

    The fixture copied into ``out_dir`` stands in for the downloaded, pinned
    extract. The statements run with ``out_dir`` as the working directory, as
    the text says; ``working_dir`` overrides that for a negative control.
    ``while_open(connection)`` runs after the snippets, in the same working
    directory, before the caller sees the connection. Returns the open DuckDB
    connection.
    """
    if text is None:
        text = CANONICAL.read_text(encoding="utf-8")
    snippets = shipped_snippets(text, substitutions)
    for instruction in (CACHE_INSTRUCTION, CWD_INSTRUCTION):
        if instruction not in text:
            raise AssertionError(f"the text no longer says: {instruction}")
    remote = network_reads(snippets)
    if remote:
        raise AssertionError(f"a shipped snippet reads from the network: {remote}")
    connection = spatial_connection_or_skip()
    try:
        snippets = apply_shipped_osm_config_remedy(text, snippets)
        connection.execute("SET disabled_filesystems = 'HTTPFileSystem'")
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(fixture, out_dir / fixture.name)
        (out_dir / "cache").mkdir(exist_ok=True)
        with no_network(), working_directory(out_dir if working_dir is None else working_dir):
            for snippet in snippets:
                connection.execute(snippet)
            if while_open is not None:
                while_open(connection)
    except BaseException:
        connection.close()
        raise
    return connection


class MovedSectionTests(unittest.TestCase):
    def test_every_shipped_copy_holds_the_moved_section(self):
        copies = sorted(ROOT.glob("skills/*/references/osm-features.md"))
        self.assertIn(CANONICAL, copies)
        for path in copies:
            with self.subTest(path=str(path.relative_to(ROOT))):
                text = path.read_text(encoding="utf-8")
                self.assertTrue(DEDUP_HEADING in text.splitlines(), f"heading line missing: {DEDUP_HEADING}")
                for row in DISTANCE_ROWS:
                    self.assertIn(row, text)
                self.assertIn("ST_Union_Agg", text)

    def test_analytics_keeps_a_short_stub_that_links_to_the_section(self):
        text = ANALYTICS.read_text(encoding="utf-8")
        self.assertIn(DEDUP_HEADING, text.splitlines())
        body = [line for line in section_body(text, DEDUP_HEADING) if line.strip()]
        self.assertLessEqual(len(body), 3, body)
        self.assertIn(f"osm-features.md#{DEDUP_ANCHOR}", "\n".join(body))

    def test_only_the_osm_features_rows_claim_poi_dedup(self):
        # The generalist routing table and the README reference list send POI dedup to one file.
        for path in (ROOT / "skills/open-map-stack/SKILL.md", ROOT / "README.md"):
            with self.subTest(path=path.name):
                rows = [line for line in path.read_text(encoding="utf-8").splitlines() if "POI dedup" in line]
                self.assertTrue(rows)
                self.assertEqual([row for row in rows if "osm-features.md" not in row], [])

    def test_stub_anchor_matches_the_heading_slug(self):
        text = ANALYTICS.read_text(encoding="utf-8")
        body = "\n".join(section_body(text, DEDUP_HEADING))
        links = re.findall(r"\]\(([^)#]+)#([^)]+)\)", body)
        self.assertTrue(links, body)
        for target, anchor in links:
            path = ANALYTICS.parent / target
            self.assertTrue(path.is_file(), target)
            slugs = {
                github_slug(line)
                for line in path.read_text(encoding="utf-8").splitlines()
                if re.match(r"#{1,6} ", line)
            }
            self.assertIn(anchor, slugs, f"{target}#{anchor} names no heading")


class ExecutedSnippetTests(unittest.TestCase):
    """Run the shipped snippets offline on a synthetic extract with one school in three encodings."""

    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.out = Path(cls.temp.name) / "osm-schools"
        try:
            cls.db = run_shipped_snippets(cls.out)
        except BaseException:
            cls.temp.cleanup()
            raise

    @classmethod
    def tearDownClass(cls):
        cls.db.close()
        cls.temp.cleanup()

    def test_raw_features_keep_every_encoding(self):
        ids = {row[0] for row in self.db.execute(
            "SELECT osm_type || '/' || osm_id FROM raw_features").fetchall()}
        self.assertEqual(ids, {"node/9", "way/120", "relation/200", "node/30"})

    def test_duplicate_encodings_collapse(self):
        count = self.db.execute("SELECT count(*) FROM pois").fetchone()[0]
        self.assertEqual(count, 2, "the node, way and relation of School A must count once")

    def test_the_representative_has_the_longest_name(self):
        # School A's node is named "School A", its campus relation "School A campus", its building nothing.
        rows = set(self.db.execute("SELECT osm_id, name FROM read_parquet(?)",
                                   [str(self.out / "schools.parquet")]).fetchall())
        self.assertEqual(rows, {("relation/200", "School A campus"), ("node/30", "School B")})

    def test_each_kept_feature_states_how_many_raw_features_it_stands_for(self):
        # The campus relation stands for itself, the node and the building of School A.
        rows = dict(self.db.execute("SELECT osm_id, merged_count FROM read_parquet(?)",
                                    [str(self.out / "schools.parquet")]).fetchall())
        self.assertEqual(rows, {"relation/200": 3, "node/30": 1})
        raw = self.db.execute("SELECT count(*) FROM raw_features").fetchone()[0]
        self.assertEqual(sum(rows.values()), raw, "the merged counts must sum to the raw count")

    def test_each_area_is_reduced_to_a_point_on_its_surface(self):
        # The campus relation's centroid falls in its courtyard, outside the area.
        outside = self.db.execute("""
            SELECT p.osm_id FROM raw_pois p
            JOIN raw_features f ON f.osm_type || '/' || f.osm_id = p.osm_id
            WHERE ST_GeometryType(f.geom)::VARCHAR <> 'POINT'
              AND NOT ST_Intersects(ST_Transform(f.geom, 'EPSG:4326', 'EPSG:3301', always_xy := true), p.point_3301)
            ORDER BY 1
        """).fetchall()
        self.assertEqual(outside, [], "the point that stands for an area lies outside it")
        kinds = dict(self.db.execute(
            "SELECT osm_id, ST_GeometryType(geom_3301)::VARCHAR FROM raw_pois ORDER BY 1").fetchall())
        self.assertEqual(kinds["relation/200"], "MULTIPOLYGON", "the dedup must measure from the area itself")

    def test_multipolygon_assembles_with_its_hole(self):
        row = self.db.execute("""
            SELECT ST_GeometryType(geom)::VARCHAR, ST_NumGeometries(geom),
                   ST_NInteriorRings((ST_Dump(geom))[1].geom),
                   ST_Area(ST_Transform(geom, 'EPSG:4326', 'EPSG:3301', always_xy := true))
            FROM raw_features WHERE osm_type = 'relation' AND osm_id = '200'
        """).fetchone()
        self.assertIsNotNone(row, "relation/200 was not read as a feature")
        geometry_type, parts, holes, area = row
        self.assertEqual((geometry_type, parts, holes), ("MULTIPOLYGON", 1, 1))
        # The fixture campus is 60 m x 60 m with a 20 m x 20 m courtyard.
        self.assertAlmostEqual(area, 60 * 60 - 20 * 20, delta=0.01 * (60 * 60 - 20 * 20))

    def test_output_carries_extract_date_and_attribution(self):
        metadata = {
            bytes(key).decode(): bytes(value).decode()
            for key, value in self.db.execute(
                "SELECT key, value FROM parquet_kv_metadata(?)",
                [str(self.out / "schools.parquet")],
            ).fetchall()
        }
        self.assertEqual(metadata.get("osm_extract_date"), EXTRACT_DATE)
        self.assertEqual(metadata.get("license"), "ODbL-1.0")
        self.assertEqual(metadata.get("attribution"), ATTRIBUTION)
        self.assertEqual(metadata.get("license_url"), LICENSE_URL)
        self.assertEqual(metadata.get("attribution_url"), ATTRIBUTION_URL)
        rows = self.db.execute("SELECT count(*) FROM read_parquet(?)",
                               [str(self.out / "schools.parquet")]).fetchone()[0]
        self.assertEqual(rows, 2)

    def test_provenance_record(self):
        lines = (self.out / "provenance.json").read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 1, lines)
        record = json.loads(lines[0])
        self.assertEqual(set(record), PROVENANCE_KEYS)
        self.assertEqual(record["sha256"], hashlib.sha256(FIXTURE.read_bytes()).hexdigest())
        self.assertEqual(record["tag_filter"], "amenity=school")
        self.assertEqual(record["extract_date"], EXTRACT_DATE)
        self.assertEqual((record["raw_features"], record["features"]), (4, 2))
        self.assertEqual((record["license"], record["attribution"]), ("ODbL-1.0", ATTRIBUTION))
        self.assertEqual((record["license_url"], record["attribution_url"]), (LICENSE_URL, ATTRIBUTION_URL))
        self.assertTrue(record["duckdb_version"] and record["spatial_version"], record)
        # The record states the dedup that produced the count, as the query ran it.
        distance, crs = dedup_parameters(CANONICAL.read_text(encoding="utf-8"))
        self.assertEqual((record["dedup_distance_m"], record["metric_crs"]), (distance, crs))
        # EPSG:3301 at Tartu: one unit is a metre on the ground to within 0.01%, and the record says so.
        self.assertAlmostEqual(record["metres_per_crs_unit"], 1, delta=1e-4)
        self.assertAlmostEqual(record["dedup_distance_crs_units"], distance / record["metres_per_crs_unit"], places=9)
        self.assertEqual(record["osm_config"], expected_osm_config())


class LicenceTextTests(unittest.TestCase):
    def test_every_shipped_copy_states_share_alike(self):
        for path in sorted(ROOT.glob("skills/*/references/osm-features.md")):
            with self.subTest(path=str(path.relative_to(ROOT))):
                body = " ".join(" ".join(section_body(path.read_text(encoding="utf-8"),
                                                      "## Count and write with provenance")).split())
                self.assertIn(SHARE_ALIKE, body)


class ReadOsmTests(unittest.TestCase):
    """The shipped claim that ST_ReadOSM gives raw elements, so ST_Read is the reader for areas."""

    def test_every_shipped_copy_states_the_claim(self):
        for path in sorted(ROOT.glob("skills/*/references/osm-features.md")):
            with self.subTest(path=str(path.relative_to(ROOT))):
                self.assertIn(READ_OSM_SENTENCE, " ".join(path.read_text(encoding="utf-8").split()))

    def test_st_readosm_returns_raw_elements_without_geometry(self):
        connection = spatial_connection_or_skip()
        try:
            columns = connection.execute("DESCRIBE SELECT * FROM ST_ReadOSM(?)", [str(PBF_FIXTURE)]).fetchall()
            schools = connection.execute("""
                SELECT kind::VARCHAR, id, refs, lat FROM ST_ReadOSM(?)
                WHERE tags['amenity'] = 'school' ORDER BY kind, id  -- kind sorts as node, way, relation
            """, [str(PBF_FIXTURE)]).fetchall()
        finally:
            connection.close()
        types = {name: str(kind) for name, kind, *_ in columns}
        self.assertNotIn("GEOMETRY", " ".join(types.values()), types)
        self.assertEqual([row[:2] for row in schools],
                         [("node", 9), ("node", 30), ("way", 120), ("relation", 200)])
        relation = schools[3]
        # The campus relation is only its member way ids, with no coordinates.
        self.assertEqual((list(relation[2]), relation[3]), ([110, 111], None))


def osm_xml_elements(path: Path) -> list[tuple]:
    """(kind, id, tags, coordinates or refs, member roles, member types) per element of an .osm file.

    Coordinates are whole units of 1e-7 degree, the precision a .osm.pbf file
    stores. A coordinate with more decimals is rounded half away from zero, as
    libosmium rounds it when it writes the .pbf.
    """
    elements = []
    for element in ElementTree.parse(path).getroot():
        if element.tag not in ("node", "way", "relation"):
            continue
        tags = {tag.get("k"): tag.get("v") for tag in element.findall("tag")}
        if element.tag == "node":
            body = tuple(int(Decimal(element.get(axis)).scaleb(7).to_integral_value(ROUND_HALF_UP))
                         for axis in ("lat", "lon"))
            roles = types = None
        elif element.tag == "way":
            body, roles, types = tuple(int(nd.get("ref")) for nd in element.findall("nd")), None, None
        else:
            members = element.findall("member")
            body = tuple(int(member.get("ref")) for member in members)
            roles = tuple(member.get("role") for member in members)
            types = tuple(member.get("type") for member in members)
        elements.append((element.tag, int(element.get("id")), tags, body, roles, types))
    return sorted(elements, key=lambda item: (("node", "way", "relation").index(item[0]), item[1]))


def pbf_elements(connection, path: Path) -> list[tuple]:
    """The same tuples as osm_xml_elements, read from a .osm.pbf file with ST_ReadOSM."""
    rows = connection.execute("""
        SELECT kind::VARCHAR, id, tags, refs, round(lat * 1e7)::BIGINT, round(lon * 1e7)::BIGINT,
               ref_roles, ref_types::VARCHAR[]
        FROM ST_ReadOSM(?) ORDER BY kind, id  -- kind sorts as node, way, relation
    """, [str(path)]).fetchall()
    elements = []
    for kind, osm_id, tags, refs, lat, lon, roles, types in rows:
        body = (lat, lon) if kind == "node" else tuple(refs)
        elements.append((kind, osm_id, dict(tags or {}), body,
                         tuple(roles) if roles is not None else None,
                         tuple(types) if types is not None else None))
    return elements


class PbfFixtureTests(unittest.TestCase):
    """schools.osm.pbf holds exactly the elements of schools.osm.

    evals/fixtures/osm-features/make_schools_pbf.py rebuilds the .pbf from the
    .osm with pyosmium; this test needs only DuckDB Spatial.
    """

    @classmethod
    def setUpClass(cls):
        connection = spatial_connection_or_skip()
        try:
            cls.pbf = pbf_elements(connection, PBF_FIXTURE)
        finally:
            connection.close()
        cls.osm = osm_xml_elements(FIXTURE)

    def test_the_fixtures_hold_every_element_type(self):
        self.assertEqual({kind for kind, *_ in self.osm}, {"node", "way", "relation"})
        self.assertEqual(len(self.osm), 19)

    def test_the_pbf_holds_the_same_elements_as_the_osm_file(self):
        self.assertEqual(self.pbf, self.osm)

    def test_xml_coordinates_round_as_libosmium_rounds_them(self):
        # Values that pyosmium 4.4.0 (libosmium 2.23.1) wrote to a .pbf as 583772076, 583772077, -1 and 2.
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "round.osm"
            path.write_text('<osm version="0.6">'
                            '<node id="1" lat="58.37720755" lon="58.37720765"/>'
                            '<node id="2" lat="-0.00000005" lon="0.00000015"/></osm>', encoding="utf-8")
            bodies = [body for _, _, _, body, _, _ in osm_xml_elements(path)]
        self.assertEqual(bodies, [(583772076, 583772077), (-1, 2)])


class DistanceGroupingTests(unittest.TestCase):
    """The dedup groups features within the stated distance of each other (#335).

    The grid-cell dedup it replaced split the encodings of one POI that fell on
    both sides of a cell edge. straddle.osm puts one school's node and building
    12 m apart across an edge of the 80 m grid used before #335; the synthetic
    cases below take the snippet's own distance, so a grid at that distance fails them too.
    """

    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        out = Path(cls.temp.name) / "osm-schools"
        substitutions = {**DEFAULT_SUBSTITUTIONS, "'<pinned extract file>'": f"'{STRADDLE_FIXTURE.name}'"}
        try:
            cls.db = run_shipped_snippets(out, substitutions=substitutions, fixture=STRADDLE_FIXTURE)
        except BaseException:
            cls.temp.cleanup()
            raise

    @classmethod
    def tearDownClass(cls):
        cls.db.close()
        cls.temp.cleanup()

    def test_the_fixture_holds_one_school_in_two_encodings(self):
        ids = {row[0] for row in self.db.execute("SELECT osm_id FROM raw_pois").fetchall()}
        self.assertEqual(ids, {"node/1", "way/20"})
        distance = self.db.execute("""
            SELECT ST_Distance(a.point_3301, b.point_3301) FROM raw_pois a, raw_pois b
            WHERE a.osm_id = 'node/1' AND b.osm_id = 'way/20'
        """).fetchone()[0]
        self.assertAlmostEqual(distance, 12, delta=0.5)

    def test_duplicates_on_both_sides_of_a_cell_edge_collapse(self):
        count = self.db.execute("SELECT count(*) FROM pois").fetchone()[0]
        self.assertEqual(count, 1, "the node and the building of one school, 12 m apart, must count once")

    def test_the_kept_feature_states_both_encodings(self):
        rows = self.db.execute("SELECT osm_id, merged_count FROM pois").fetchall()
        self.assertEqual(rows, [("node/1", 2)], "the named node stands for itself and the building")
        raw = self.db.execute("SELECT count(*) FROM raw_pois").fetchone()[0]
        self.assertEqual(sum(count for _, count in rows), raw)

    def test_a_chain_within_the_distance_merges_as_the_text_states(self):
        # Points 0.9 d apart on a line: the ends are 2.7 d apart, and still one group. The smallest id sits
        # at one end, so its label must travel three pairs; a one-step label would leave two groups. The line
        # lies in Tartu, where one unit of the CRS is a metre on the ground: the dedup measures it there.
        text = CANONICAL.read_text(encoding="utf-8")
        distance, crs = dedup_parameters(text)
        connection = spatial_connection_or_skip()
        try:
            rows = dedup_rows(connection, text, f"""
                SELECT osm_id, name, ST_SetCRS(geom, '{crs}') AS geom_3301, ST_SetCRS(geom, '{crs}') AS point_3301
                FROM (VALUES
                  ('node/1', '', ST_Point($x, $y)), ('node/3', 'A', ST_Point($x + 0.9 * $d, $y)),
                  ('node/4', '', ST_Point($x + 1.8 * $d, $y)), ('node/2', 'B', ST_Point($x + 2.7 * $d, $y)),
                  ('node/5', 'C', ST_Point($x + 10 * $d, $y))
                ) AS t(osm_id, name, geom)
            """, {"d": distance, "x": 659000, "y": 6474500}, columns="osm_id, name, merged_count")
        finally:
            connection.close()
        # Equal name lengths: the smaller id represents the group, which stands for the four chained features.
        self.assertEqual(rows, [("node/2", "B", 4), ("node/5", "C", 1)])

    def test_encodings_on_both_sides_of_a_multiple_of_the_distance_count_once(self):
        # A grid with cells of the snippet's distance would put these 12 m apart points in two cells.
        text = CANONICAL.read_text(encoding="utf-8")
        distance, crs = dedup_parameters(text)
        connection = spatial_connection_or_skip()
        try:
            rows = dedup_rows(connection, text, f"""
                SELECT osm_id, name, ST_SetCRS(geom, '{crs}') AS geom_3301, ST_SetCRS(geom, '{crs}') AS point_3301
                FROM (VALUES
                  ('node/1', 'School C', ST_Point(6590 * $d - 6, 64745 * $d - 6)),
                  ('node/2', '', ST_Point(6590 * $d + 6, 64745 * $d + 6))
                ) AS t(osm_id, name, geom)
            """, {"d": distance})
        finally:
            connection.close()
        self.assertEqual(rows, [("node/1", "School C")],
                         "two encodings 17 m apart, across a multiple of the distance, must count once")

    def test_a_building_inside_a_campus_area_joins_the_campus(self):
        # The shipped raw_pois statement runs on a cached features file. The campus is 4 d wide, so its
        # point lies 1.5 d from each building inside it; the distance between the areas is 0. The two
        # buildings with no campus area, 1.5 d apart, count twice: the third limit the text states.
        text = CANONICAL.read_text(encoding="utf-8")
        distance, crs = dedup_parameters(text)
        connection = spatial_connection_or_skip()
        try:
            with tempfile.TemporaryDirectory() as temp, working_directory(Path(temp)):
                Path("cache").mkdir()
                connection.execute(f"""
                    CREATE TABLE raw_features AS
                      SELECT osm_type, osm_id, name,
                             ST_Transform(geom, '{crs}', 'EPSG:4326', always_xy := true) AS geom
                      FROM (VALUES
                        ('relation', 1, 'Big campus', ST_MakeEnvelope($x - 2 * $d, $y - 2 * $d, $x + 2 * $d, $y + 2 * $d)),
                        ('way', 2, '', ST_MakeEnvelope($x + 1.4 * $d, $y - 0.1 * $d, $x + 1.6 * $d, $y + 0.1 * $d)),
                        ('way', 3, '', ST_MakeEnvelope($x - 0.1 * $d, $y + 1.4 * $d, $x + 0.1 * $d, $y + 1.6 * $d)),
                        ('way', 4, 'Site', ST_MakeEnvelope($x + 9.9 * $d, $y - 0.1 * $d, $x + 10.1 * $d, $y + 0.1 * $d)),
                        ('way', 5, '', ST_MakeEnvelope($x + 11.4 * $d, $y - 0.1 * $d, $x + 11.6 * $d, $y + 0.1 * $d))
                      ) AS t(osm_type, osm_id, name, geom)
                """, {"d": distance, "x": 659000, "y": 6474500})
                connection.execute("COPY raw_features TO 'cache/raw-features.parquet' (FORMAT parquet)")
                rows = dedup_rows(connection, text, raw_pois_statement(text)
                                  .removeprefix("CREATE TABLE raw_pois AS").rstrip(";"), {},
                                  columns="osm_id, name, merged_count")
        finally:
            connection.close()
        self.assertEqual(rows, [("relation/1", "Big campus", 3), ("way/4", "Site", 1), ("way/5", "", 1)],
                         "the buildings inside the campus area must join it; separate buildings stay apart")
        self.assertEqual(sum(row[2] for row in rows), 5, "the merged counts must sum to the five raw features")


class RepresentativeTests(unittest.TestCase):
    """The feature kept for a group is pinned and does not depend on the order of its members (#336 review).

    Among names of equal length: nodes before ways before relations, then the smallest id as a number.
    """

    GROUPS = (
        # Unnamed. Ordered as text, "node/10" < "node/9"; ordered by id alone, relation/2 comes first.
        ((("node/10", ""), ("node/9", ""), ("way/3", ""), ("relation/2", "")), ("node/9", "")),
        # One id in two types: the id alone does not decide. As text, "relation/7" < "way/7".
        ((("relation/7", ""), ("way/7", "")), ("way/7", "")),
        # Names of equal length: the type decides before the id.
        ((("way/5", "School B"), ("node/8", "School A")), ("node/8", "School A")),
    )

    def test_the_kept_feature_does_not_depend_on_the_order_of_the_members(self):
        text = CANONICAL.read_text(encoding="utf-8")
        _, crs = dedup_parameters(text)
        connection = spatial_connection_or_skip()
        try:
            for members, expected in self.GROUPS:
                for order in itertools.permutations(members):
                    # All members on one spot, in the order given.
                    values = ", ".join(f"('{osm_id}', '{name}', ST_Point(659000 + {index}, 6474500))"
                                       for index, (osm_id, name) in enumerate(order))
                    with self.subTest(order=[osm_id for osm_id, _ in order]):
                        rows = dedup_rows(connection, text, f"""
                            SELECT osm_id, name, ST_SetCRS(geom, '{crs}') AS geom_3301,
                                   ST_SetCRS(geom, '{crs}') AS point_3301
                            FROM (VALUES {values}) AS t(osm_id, name, geom)
                        """, {}, columns="osm_id, name, merged_count")
                        self.assertEqual(rows, [(*expected, len(members))])
        finally:
            connection.close()


class GeographicCrsTests(unittest.TestCase):
    """The dedup refuses a CRS whose unit is an angle, such as a degree (#336 review).

    One school in each of Tartu, Tallinn and Pärnu, each as a node and a building
    about 20 m apart. In lon/lat the distance counts in degrees, and before the
    guard the three cities, 70 to 190 km apart, merged into one group with no error.
    """

    CITIES = (
        ("node", 1, "Tartu school", 26.7290, 58.3780), ("way", 11, "", 26.7293, 58.3781),
        ("node", 2, "Tallinn school", 24.7536, 59.4370), ("way", 12, "", 24.7539, 59.4371),
        ("node", 3, "Pärnu school", 24.4970, 58.3859), ("way", 13, "", 24.4973, 58.3860),
    )
    REFUSAL = "dedup refused: {crs} is not a metric CRS: one unit spans 1.0 degrees of latitude"

    def run_dedup(self, raw_pois_sql: str, *, always_xy: bool = True,
                  columns: str = "osm_id, name") -> list[tuple]:
        """The shipped dedup on raw_pois made by ``raw_pois_sql`` from a cached features file of the three cities.

        ``always_xy`` is the session's `geometry_always_xy`; a rerun from the cache can be a session without it.
        """
        text = CANONICAL.read_text(encoding="utf-8")
        values = ", ".join(f"('{kind}', '{number}', '{name}', ST_Point({x}, {y}))"
                           for kind, number, name, x, y in self.CITIES)
        connection = spatial_connection_or_skip()
        try:
            connection.execute(f"SET geometry_always_xy = {str(always_xy).lower()}")
            with tempfile.TemporaryDirectory() as temp, working_directory(Path(temp)):
                Path("cache").mkdir()
                # As ST_Read gives it: lon/lat geometry that carries EPSG:4326.
                connection.execute(f"""
                    COPY (SELECT osm_type, osm_id, name, ST_SetCRS(geom, 'EPSG:4326') AS geom
                          FROM (VALUES {values}) AS t(osm_type, osm_id, name, geom))
                    TO 'cache/raw-features.parquet' (FORMAT parquet)""")
                return dedup_rows(connection, text, raw_pois_sql, {}, columns=columns)
        finally:
            connection.close()

    def assert_refused(self, raw_pois_sql: str, message: str) -> None:
        try:
            rows = self.run_dedup(raw_pois_sql)
        except Exception as error:  # duckdb.Error; the message is what matters
            self.assertIn(message, str(error))
        else:
            self.fail(f"the dedup ran in a CRS that is not metric and grouped the three cities as {rows}")

    def shipped_raw_pois(self) -> tuple[str, str]:
        text = CANONICAL.read_text(encoding="utf-8")
        _, crs = dedup_parameters(text)
        return raw_pois_statement(text).removeprefix("CREATE TABLE raw_pois AS").rstrip(";"), crs

    def test_the_metric_crs_keeps_the_three_cities_apart(self):
        sql, _ = self.shipped_raw_pois()
        self.assertEqual(self.run_dedup(sql), [("node/1", "Tartu school"), ("node/2", "Tallinn school"),
                                               ("node/3", "Pärnu school")])

    def test_the_metric_crs_keeps_longitude_first_without_the_session_setting(self):
        # Without always_xy, a session with geometry_always_xy = false reads EPSG:4326 as lat/lon: Tartu lands
        # at (3767234, 4229316) in EPSG:3301, far outside Estonia, and distances stretch.
        sql, crs = self.shipped_raw_pois()
        self.assertEqual(crs, "EPSG:3301", "the bounds below are Estonia's in EPSG:3301")
        rows = self.run_dedup(sql, always_xy=False,
                              columns="osm_id, round(ST_X(centroid_3301)), round(ST_Y(centroid_3301))")
        self.assertEqual([row[0] for row in rows], ["node/1", "node/2", "node/3"])
        for osm_id, x, y in rows:
            with self.subTest(osm_id=osm_id):
                self.assertTrue(300_000 < x < 800_000 and 6_300_000 < y < 6_700_000,
                                f"{osm_id} at ({x}, {y}) lies outside Estonia: the axes were swapped")

    def test_a_geographic_target_crs_is_refused(self):
        sql, crs = self.shipped_raw_pois()
        self.assertIn(f"'{crs}'", sql)
        self.assert_refused(sql.replace(f"'{crs}'", "'EPSG:4326'"), self.REFUSAL.format(crs="EPSG:4326"))

    def test_untransformed_lon_lat_is_refused(self):
        # The cached geometry as read, with its EPSG:4326, fed in without ST_Transform.
        self.assert_refused("""SELECT osm_type || '/' || osm_id AS osm_id, name, geom AS geom_3301,
                                      ST_PointOnSurface(geom) AS point_3301
                               FROM 'cache/raw-features.parquet'""", self.REFUSAL.format(crs="EPSG:4326"))

    def labelled_raw_pois(self, rows: list[str], crs: str = "EPSG:4326") -> str:
        """raw_pois from ``rows`` of (osm_id, name, geom), untransformed and labelled ``crs``, in the order given."""
        return f"""SELECT osm_id, name, ST_SetCRS(geom, '{crs}') AS geom_3301, ST_SetCRS(geom, '{crs}') AS point_3301
                   FROM (VALUES {', '.join(rows)}) AS t(osm_id, name, geom)"""

    def city_rows(self) -> list[str]:
        return [f"('{kind}/{number}', '{name}', ST_Point({x}, {y}))" for kind, number, name, x, y in self.CITIES]

    def test_a_first_feature_without_a_point_does_not_skip_the_check(self):
        # The check measures one point. Before the fix a NULL first point gave no measure, and the three cities
        # merged into one group with no error.
        for first in ("NULL::GEOMETRY", "ST_GeomFromText('POINT EMPTY')"):
            with self.subTest(first=first):
                self.assert_refused(self.labelled_raw_pois([f"('way/9', '', {first})"] + self.city_rows()),
                                    self.REFUSAL.format(crs="EPSG:4326"))

    def test_features_without_any_point_are_refused(self):
        self.assert_refused(self.labelled_raw_pois(["('way/9', '', NULL::GEOMETRY)", "('way/10', '', NULL::GEOMETRY)"]),
                            "dedup refused: one unit of the CRS cannot be measured: no feature has a point")

    def test_a_point_outside_the_area_of_use_of_its_crs_is_refused_as_unmeasurable(self):
        # EPSG:32635 is metric; PROJ gives NaN for a point 50 000 km west of its zone.
        self.assert_refused(self.labelled_raw_pois(["('node/1', '', ST_Point(-5e7, 6474500))"], "EPSG:32635"),
                            "dedup refused: one unit of the CRS cannot be measured: no feature has a point, or the "
                            "first lies outside the area of use of the CRS")

    def test_no_features_give_no_groups(self):
        sql, _ = self.shipped_raw_pois()
        self.assertEqual(self.run_dedup(sql + " WHERE false"), [])

    def test_lon_lat_without_a_crs_is_refused(self):
        # A geometry with no CRS cannot be measured; DuckDB refuses to transform it.
        self.assert_refused("""SELECT osm_type || '/' || osm_id AS osm_id, name,
                                      ST_Point(ST_X(geom), ST_Y(geom)) AS geom_3301,
                                      ST_Point(ST_X(geom), ST_Y(geom)) AS point_3301
                               FROM 'cache/raw-features.parquet'""",
                            "Source geometry must have a coordinate reference system")

    def test_the_four_argument_form_runs_once_labelled_as_the_text_states(self):
        text = CANONICAL.read_text(encoding="utf-8")
        self.assertIn("returns a geometry with no CRS, which the dedup cannot read: wrap it in "
                      "`ST_SetCRS(…, '<metric CRS>')`.", text)
        sql, crs = self.shipped_raw_pois()
        transform = f"ST_Transform(geom, '{crs}', always_xy := true)"
        point_transform = f"ST_Transform(ST_PointOnSurface(geom), '{crs}', always_xy := true)"
        self.assertIn(transform, sql)
        self.assertIn(point_transform, sql)

        def four_argument(label: bool) -> str:
            result = sql
            for old in (transform, point_transform):
                new = old.replace(f", '{crs}'", f", 'EPSG:4326', '{crs}'")
                result = result.replace(old, f"ST_SetCRS({new}, '{crs}')" if label else new)
            return result

        with self.subTest(label=False):
            self.assert_refused(four_argument(False), "Source geometry must have a coordinate reference system")
        with self.subTest(label=True):
            self.assertEqual(self.run_dedup(four_argument(True)),
                             [("node/1", "Tartu school"), ("node/2", "Tallinn school"), ("node/3", "Pärnu school")])

    def test_other_angular_crs_are_refused(self):
        # Lon/lat on other datums and axis conventions, and grads, all labelled on untransformed coordinates.
        wkt = ('GEOGCRS["WGS 84",DATUM["World Geodetic System 1984",ELLIPSOID["WGS 84",6378137,298.257223563,'
               'LENGTHUNIT["metre",1]]],PRIMEM["Greenwich",0,ANGLEUNIT["degree",0.0174532925199433]],'
               'CS[ellipsoidal,2],AXIS["geodetic latitude (Lat)",north,ORDER[1],'
               'ANGLEUNIT["degree",0.0174532925199433]],AXIS["geodetic longitude (Lon)",east,ORDER[2],'
               'ANGLEUNIT["degree",0.0174532925199433]]]')
        for crs in ("EPSG:4258", "OGC:CRS84", "EPSG:4807", wkt, "+proj=longlat +datum=WGS84 +no_defs"):
            with self.subTest(crs=crs[:30]):
                self.assert_refused(self.labelled_raw_pois(self.city_rows(), crs),
                                    " is not a metric CRS: one unit spans ")

class GroundUnitTests(unittest.TestCase):
    """The dedup counts its distance in metres on the ground, whatever the unit of the CRS (#336 review).

    Before, a CRS whose unit is a length but not a metre on the ground passed the angle check, and
    100 units grouped at about 30 m in EPSG:2263 (US survey feet) and about 52 m in EPSG:3857 at
    Tartu, with no word. Four features laid out on the ground in metres, in the UTM zone of the
    place: A, B 60 m east of A, C 140 m east of B and D 90 m north of C. At the snippet's 100 m,
    A and B form one group and C and D another, in every CRS.
    """

    # crs, UTM zone of the place, lon/lat of A, metres on the ground per unit at A, and the tolerance for
    # it. The metres are the mean of the shortest and longest length of one unit in any direction, measured
    # apart from DuckDB with pyproj 3.8.0 (PROJ 9.8.1) over 1800 directions: Transformer with always_xy,
    # then Geod("WGS84").inv. EPSG:3035 is not conformal: at Tartu one unit is 1.0006794 m east and
    # 0.9993729 m north, and from 0.9948805 m to 1.0051458 m by direction.
    PLACES = (
        ("EPSG:3301", "EPSG:32635", 26.729, 58.378, 1.0000548, 1e-4),
        ("EPSG:32635", "EPSG:32635", 26.729, 58.378, 1.0003971, 1e-4),
        ("EPSG:3035", "EPSG:32635", 26.729, 58.378, 1.0000132, 1e-4),
        ("EPSG:3857", "EPSG:32635", 26.729, 58.378, 0.5251041, 1e-3),
        ("EPSG:2263", "EPSG:32618", -73.98, 40.75, 0.3048017, 1e-4),
        # UTM with x counted westward: the steps turn the other way round, and the length must not change sign.
        ("+proj=utm +zone=35 +ellps=WGS84 +axis=wnu +units=m +no_defs", "EPSG:32635", 26.729, 58.378, 1.0003971, 1e-4),
    )
    LAYOUT = (("node/1", "School A", 0, 0), ("node/2", "", 60, 0), ("node/3", "School C", 200, 0),
              ("node/4", "", 200, 90))

    def dedup(self, raw_pois_sql: str, text: str | None = None) -> list[tuple]:
        text = CANONICAL.read_text(encoding="utf-8") if text is None else text
        connection = spatial_connection_or_skip()
        try:
            connection.execute("SET geometry_always_xy = true")
            return dedup_rows(connection, text, raw_pois_sql, {},
                              columns="osm_id, name, merged_count, metres_per_crs_unit")
        finally:
            connection.close()

    def laid_out(self, crs: str, utm: str, lon: float, lat: float, layout=LAYOUT) -> str:
        """raw_pois for ``layout`` (osm_id, name, metres east, metres north of lon/lat), in ``crs``."""
        values = ", ".join(f"('{osm_id}', '{name}', {east}, {north})" for osm_id, name, east, north in layout)
        return f"""
            SELECT osm_id, name, p AS geom_3301, p AS point_3301 FROM (
              SELECT osm_id, name,
                     ST_Transform(ST_Translate(o.origin, east, north), '{utm}', '{crs}', always_xy := true) AS p0
              FROM (VALUES {values}) AS t(osm_id, name, east, north),
                   (SELECT ST_Transform(ST_SetCRS(ST_Point({lon}, {lat}), 'EPSG:4326'), '{utm}',
                                        always_xy := true) AS origin) AS o
            ), LATERAL (SELECT ST_SetCRS(p0, '{crs}') AS p)"""

    def test_the_text_states_the_ground_length_of_a_unit(self):
        text = " ".join(CANONICAL.read_text(encoding="utf-8").split())
        self.assertIn("in EPSG:2263 it is a US survey foot, about 0.3048 m, and in EPSG:3857 about 0.52 m at Tartu, "
                      "so a distance of 100 units would be about 30 m or 52 m.", text)
        self.assertIn("derives from the two steps the shortest and longest length of one unit in any direction there,",
                      text)
        self.assertIn("It stops when the shortest and longest differ by more than 2% across the features and "
                      "directions, as in EPSG:3857 across Estonia or EPSG:3035 in the Canary Islands,", text)
        stated = {"EPSG:2263": 0.3048, "EPSG:3857": 0.52}
        for crs, _, _, _, metres, _ in self.PLACES:
            if crs in stated:
                with self.subTest(crs=crs):
                    self.assertAlmostEqual(metres, stated[crs], delta=0.01)

    def test_every_crs_gives_the_groups_of_the_ground_distance(self):
        for crs, utm, lon, lat, metres, tolerance in self.PLACES:
            with self.subTest(crs=crs):
                rows = self.dedup(self.laid_out(crs, utm, lon, lat))
                measured = rows[0][3] if rows else None
                self.assertEqual([row[:3] for row in rows], [("node/1", "School A", 2), ("node/3", "School C", 2)],
                                 f"{crs}: features 60 m and 90 m apart must merge and 140 m apart stay apart at "
                                 f"100 m; one unit of {crs} is {metres} m on the ground, so 100 units are "
                                 f"{100 * metres:.0f} m; the dedup measured {measured}")
                self.assertTrue(all(row[3] == measured for row in rows), rows)
                self.assertAlmostEqual(measured, metres, delta=tolerance)

    def test_a_unit_that_varies_across_the_data_is_refused(self):
        # EPSG:3857 from Tartu (58.4 N) to Tallinn (59.4 N): one unit is 0.525 m at one end and 0.508 m at the other.
        tartu = self.laid_out("EPSG:3857", "EPSG:32635", 26.729, 58.378)
        tallinn = self.laid_out("EPSG:3857", "EPSG:32635", 24.7536, 59.4370,
                                layout=(("node/5", "Tallinn school", 0, 0),))
        try:
            rows = self.dedup(f"{tartu} UNION ALL {tallinn}")
        except Exception as error:  # duckdb.Error; the message is what matters
            self.assertIn("dedup refused: one unit of EPSG:3857 spans 0.5", str(error))
            self.assertIn(" m on the ground across the features and directions, more than 2% apart; transform the "
                          "features to a local metric CRS with little distortion over them, such as their UTM zone",
                          str(error))
        else:
            self.fail(f"the dedup used one factor for a unit that varies by 3% across the data: {rows}")
        # Across a city the unit varies by less than 2%, and the dedup runs.
        self.assertEqual(len(self.dedup(tartu)), 2)

    def test_a_unit_that_differs_between_directions_is_refused(self):
        # EPSG:4087, equidistant cylindrical: at Tartu one unit is 0.526 m east and 1.000 m north. One factor
        # would make the distance east twice the distance north.
        try:
            rows = self.dedup(self.laid_out("EPSG:4087", "EPSG:32635", 26.729, 58.378))
        except Exception as error:  # duckdb.Error; the message is what matters
            # Rounded to 0.001 m: the unit north is 1.000 or 1.001 m, as the PROJ build develops the ellipsoid.
            self.assertIn("dedup refused: one unit of EPSG:4087 spans 0.526 to 1.0", str(error))
            self.assertIn(" m on the ground across the features and directions, more than 2% apart", str(error))
        else:
            self.fail(f"the dedup used one factor for a unit that is 0.526 m east and 1 m north: {rows}")

    # Pairs 103 m apart on a bearing of 45 degrees and 97 m apart on a bearing of 120 degrees, 1.5 km from each
    # other: at 100 m the first pair stays apart and the second merges.
    DIAGONAL = (("node/1", "Pair 103 m", 0, 0), ("node/2", "", 72.832, 72.832),
                ("node/3", "Pair 97 m", 1500, 0), ("node/4", "", 1584.004, -48.5))

    def test_a_unit_that_differs_between_diagonal_directions_is_refused(self):
        # EPSG:3035 (equal-area) at Las Palmas, inside its area of use: one unit is 1.006 m east and 0.997 m north,
        # 0.9% apart, but 0.965 m on a bearing of about 131 degrees and 1.036 m on about 41 degrees (pyproj).
        # Measured east and north only, one factor read the 103 m pair as within 100 m and the 97 m pair as beyond it.
        try:
            rows = self.dedup(self.laid_out("EPSG:3035", "EPSG:32628", -15.43, 28.1, layout=self.DIAGONAL))
        except Exception as error:  # duckdb.Error; the message is what matters
            self.assertIn("dedup refused: one unit of EPSG:3035 spans 0.965 to 1.036 m on the ground across the "
                          "features and directions, more than 2% apart", str(error))
        else:
            self.fail(f"the dedup used one factor for a unit that is 0.965 m to 1.036 m by direction: {rows}")
        # At Tartu, near the centre of EPSG:3035, the unit varies by 1% with direction, and the pairs group right.
        rows = self.dedup(self.laid_out("EPSG:3035", "EPSG:32635", 26.729, 58.378, layout=self.DIAGONAL))
        self.assertEqual([row[:3] for row in rows],
                         [("node/1", "Pair 103 m", 1), ("node/2", "", 1), ("node/3", "Pair 97 m", 2)])

    def test_a_later_feature_outside_the_area_of_use_is_refused(self):
        # The first feature measures; the second lies 50 000 km west of the zone, where PROJ gives no length.
        sql = """SELECT osm_id, name, ST_SetCRS(geom, 'EPSG:32635') AS geom_3301, ST_SetCRS(geom, 'EPSG:32635') AS point_3301
                 FROM (VALUES ('node/1', '', ST_Point(659000, 6474500)), ('node/2', '', ST_Point(-5e7, 6474500)))
                      AS t(osm_id, name, geom)"""
        with self.assertRaises(Exception) as caught:
            self.dedup(sql)
        self.assertIn("dedup refused: one unit of EPSG:32635 cannot be measured at every feature: one lies outside "
                      "the area of use of the CRS", str(caught.exception))


class DistanceAgreementTests(unittest.TestCase):
    """The table, the snippet and the provenance record state one distance, and the text states its limits."""

    def test_the_snippet_and_the_record_use_the_table_distance(self):
        tag_filter, category = SNIPPET_CATEGORY
        for path in sorted(ROOT.glob("skills/*/references/osm-features.md")):
            with self.subTest(path=str(path.relative_to(ROOT))):
                text = path.read_text(encoding="utf-8")
                self.assertIn(f"'{tag_filter}' AS tag_filter", text)
                table = table_distances(text)
                self.assertEqual(len(table), len(DISTANCE_ROWS), table)
                snippet, _ = dedup_parameters(text)
                self.assertEqual(snippet, table[category],
                                 f"the snippet groups {category} within {snippet} m, the table says {table[category]} m")
                self.assertEqual(recorded_distance(text), snippet,
                                 "the provenance record states another distance than the snippet uses")

    def test_every_shipped_copy_states_the_limits_of_distance_grouping(self):
        for path in sorted(ROOT.glob("skills/*/references/osm-features.md")):
            body = " ".join(" ".join(section_body(path.read_text(encoding="utf-8"), DEDUP_HEADING)).split())
            for sentence in DISTANCE_LIMITS:
                with self.subTest(path=str(path.relative_to(ROOT)), sentence=sentence):
                    self.assertIn(sentence, body)

    def test_every_shipped_copy_states_the_rule_and_the_check(self):
        for path in sorted(ROOT.glob("skills/*/references/osm-features.md")):
            text = path.read_text(encoding="utf-8")
            body = " ".join(" ".join(section_body(text, DEDUP_HEADING)).split())
            for sentence in DEDUP_RULE_SENTENCES:
                with self.subTest(path=str(path.relative_to(ROOT)), sentence=sentence):
                    self.assertIn(sentence, body)
            with self.subTest(path=str(path.relative_to(ROOT)), sentence=DISTANCE_BASIS):
                self.assertIn(DISTANCE_BASIS, " ".join(text.split()))


class NetworkStubTests(unittest.TestCase):
    """no_network() stops Python and GDAL from reaching a server; without it, both do."""

    @classmethod
    def setUpClass(cls):
        cls.requests = []
        cls.calls = 0

        class Handler(http.server.SimpleHTTPRequestHandler):
            def log_message(self, *args):
                cls.requests.append(args)

        cls.server = http.server.ThreadingHTTPServer(
            ("127.0.0.1", 0), functools.partial(Handler, directory=str(FIXTURE.parent)))
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.server.server_address[1]}/{FIXTURE.name}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def gdal_requests(self, stubbed: bool) -> int:
        self.requests.clear()
        connection = spatial_connection_or_skip()
        try:
            connection.execute("SET disabled_filesystems = 'HTTPFileSystem'")
            # GDAL caches what it fetched per URL for the whole process, so each call asks for a new one.
            self.__class__.calls += 1
            query = f"SELECT count(*) FROM ST_Read('/vsicurl/{self.url}?call={self.calls}', layer = 'points')"
            with (no_network() if stubbed else mock.patch.dict(os.environ, {})):
                try:
                    connection.execute(query).fetchall()
                except Exception:
                    pass  # A build may lack GDAL's data files; the request count is what matters.
        finally:
            connection.close()
        return len(self.requests)

    def test_gdal_reaches_the_server_without_the_stub(self):
        self.assertGreater(self.gdal_requests(stubbed=False), 0)

    def test_the_stub_stops_gdal(self):
        self.assertEqual(self.gdal_requests(stubbed=True), 0, "GDAL reached the server through no_network()")

    def test_the_stub_stops_python(self):
        with no_network(), self.assertRaisesRegex(OSError, "stubbed out"):
            urllib.request.urlopen(self.url, timeout=5)

    def test_a_snippet_that_reads_a_url_is_refused(self):
        self.assertEqual(network_reads(["SELECT * FROM ST_Read('/vsicurl/https://example.invalid/x.pbf')",
                                        "SELECT * FROM 'https://example.invalid/x.parquet'",
                                        "SELECT 'https://example.invalid/osm' AS source_url",
                                        "SELECT * FROM ST_Read('schools.osm')"]),
                         ["/vsicurl/https://example.invalid/x.pbf", "https://example.invalid/x.parquet"])
        text = CANONICAL.read_text(encoding="utf-8")
        substitutions = {**DEFAULT_SUBSTITUTIONS, "'<pinned extract file>'": "'/vsicurl/https://example.invalid/x.osm'"}
        with tempfile.TemporaryDirectory() as temp, \
                self.assertRaisesRegex(AssertionError, "a shipped snippet reads from the network"):
            run_shipped_snippets(Path(temp) / "out", text=text, substitutions=substitutions)


class SnippetHelperTests(unittest.TestCase):
    def test_a_missing_placeholder_is_reported(self):
        text = CANONICAL.read_text(encoding="utf-8").replace("'<source URL>'", "'https://example.invalid/x'")
        with self.assertRaisesRegex(AssertionError, "placeholder '<source URL>' is missing"):
            shipped_snippets(text, DEFAULT_SUBSTITUTIONS)

    def test_an_unknown_placeholder_is_reported(self):
        text = CANONICAL.read_text(encoding="utf-8").replace("'cache/duckdb'", "'<cache dir>'")
        with self.assertRaisesRegex(AssertionError, "placeholder.*left after substitution"):
            shipped_snippets(text, DEFAULT_SUBSTITUTIONS)


if __name__ == "__main__":
    unittest.main()
