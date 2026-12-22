"""Run the shipped PostGIS distance pattern for a schema that cannot change (#204).

`spatial-sql.md` Option 3 prefilters with a bounding box in degrees that the
existing GIST index on `geom` serves, then decides with the exact geography
test. These tests run the query as shipped, on temporary tables only, and check
that it returns exactly the rows of the exact test, that a box as narrow in
longitude as in latitude loses rows, and that the plan uses the index.

Opt in with OPENMAPSTACK_TEST_POSTGIS_DSN (the warehouse workflow sets it). The
role needs only CONNECT and the default TEMPORARY privilege.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
GUIDE = REPO_ROOT / "skills/open-map-stack/references/spatial-sql.md"
DSN = os.environ.get("OPENMAPSTACK_TEST_POSTGIS_DSN", "")

# Points at known geodesic distances around each stop, in metres; 500 is the query distance.
RING = (100, 480, 499, 501, 520)
STOP_LATITUDES = (58.0, 58.5, 59.0)  # the snippet's example data reaches 59°N


def ring_id(stop: int, d: int, bearing: int) -> int:
    return 1000000 + stop * 100000 + d * 10 + bearing // 45


def option3_query(text: str | None = None) -> str:
    """The Option 3 statement exactly as the shipped guide gives it."""
    text = GUIDE.read_text(encoding="utf-8") if text is None else text
    match = re.search(r"-- Option 3:.*?\n(SELECT DISTINCT p\.id\n.*?;)", text, flags=re.S)
    if match is None:
        raise AssertionError("spatial-sql.md no longer ships Option 3")
    return match.group(1)


def index_conditions(plan: dict) -> list[tuple[str, str]]:
    """(index name, index condition) for every index scan in an EXPLAIN (FORMAT JSON) plan."""
    found = []
    if plan.get("Index Name"):
        found.append((plan["Index Name"], plan.get("Index Cond", "")))
    for child in plan.get("Plans", []):
        found.extend(index_conditions(child))
    return found


@unittest.skipUnless(DSN, "set OPENMAPSTACK_TEST_POSTGIS_DSN to run against PostGIS")
class Option3Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        import psycopg

        cls.connection = psycopg.connect(DSN, autocommit=True)
        cls.query = option3_query()
        with cls.connection.cursor() as cursor:
            cursor.execute("SELECT setseed(0.204)")
            cursor.execute("CREATE TEMP TABLE stops (id int PRIMARY KEY, geom geometry(Point, 4326))")
            cursor.execute("CREATE TEMP TABLE parcels (id int PRIMARY KEY, geom geometry(Point, 4326))")
            cursor.executemany("INSERT INTO stops VALUES (%s, ST_SetSRID(ST_MakePoint(26.5, %s), 4326))",
                               list(enumerate(STOP_LATITUDES, start=1)))
            # Ring points: eight bearings, each at every RING distance, on the spheroid.
            cursor.execute("""
                CREATE FUNCTION pg_temp.ring_id(stop int, d int, a int) RETURNS int
                LANGUAGE sql IMMUTABLE AS 'SELECT 1000000 + stop * 100000 + d * 10 + a / 45'
            """)
            cursor.execute("""
                INSERT INTO parcels
                SELECT pg_temp.ring_id(s.id, d, a), ST_Project(s.geom::geography, d, radians(a))::geometry
                FROM stops s, unnest(%s::int[]) AS d, generate_series(0, 315, 45) AS a
            """, (list(RING),))
            # Background parcels across the example area, enough for the planner to want the index.
            cursor.execute("""
                INSERT INTO parcels
                SELECT n, ST_SetSRID(ST_MakePoint(26 + random(), 58 + random()), 4326)
                FROM generate_series(1, 40000) AS n
            """)
            cursor.execute("CREATE INDEX parcels_geom_gix ON parcels USING GIST (geom)")
            cursor.execute("ANALYZE stops")
            cursor.execute("ANALYZE parcels")

    @classmethod
    def tearDownClass(cls) -> None:
        cls.connection.close()

    def ids(self, sql: str) -> set[int]:
        with self.connection.cursor() as cursor:
            cursor.execute(sql)
            return {row[0] for row in cursor.fetchall()}

    def exact(self) -> set[int]:
        return self.ids("SELECT DISTINCT p.id FROM stops s JOIN parcels p "
                        "ON ST_DWithin(p.geom::geography, s.geom::geography, 500)")

    def test_the_shipped_query_returns_the_rows_of_the_exact_test(self) -> None:
        exact = self.exact()
        self.assertEqual(self.ids(self.query), exact)
        ring = {i for i in exact if i >= 1000000}
        self.assertEqual(len(ring), len(STOP_LATITUDES) * 8 * sum(1 for d in RING if d < 500))

    def test_one_width_for_both_axes_loses_rows(self) -> None:
        narrow = self.query.replace("500 / (111319 * cos(radians(59.1)))", "500 / 110574.0")
        self.assertNotEqual(narrow, self.query)
        found, exact = self.ids(narrow), self.exact()
        self.assertTrue(found < exact, "a box as narrow in longitude as in latitude should lose matches")
        lost = exact - found
        # Ring points due east and west at 480 and 499 m are lost; those due north and south are not.
        for stop in range(1, len(STOP_LATITUDES) + 1):
            for d in (480, 499):
                self.assertTrue({ring_id(stop, d, 90), ring_id(stop, d, 270)} <= lost, (stop, d))
                self.assertFalse({ring_id(stop, d, 0), ring_id(stop, d, 180)} & lost, (stop, d))

    def test_the_plan_uses_the_geom_index_with_the_box(self) -> None:
        with self.connection.cursor() as cursor:
            cursor.execute("EXPLAIN (FORMAT JSON) " + self.query.rstrip(";"))
            plan = cursor.fetchone()[0]
        plan = plan if isinstance(plan, list) else json.loads(plan)
        conditions = index_conditions(plan[0]["Plan"])
        self.assertIn("parcels_geom_gix", [name for name, _ in conditions], conditions)
        self.assertTrue(any(name == "parcels_geom_gix" and "&&" in cond for name, cond in conditions), conditions)


class ShippedTextTests(unittest.TestCase):
    """Runs without PostGIS: the statement the database tests execute is the shipped one."""

    def test_option3_is_found_in_every_shipped_copy(self) -> None:
        expected = option3_query()
        for path in sorted((REPO_ROOT / "skills").glob("*/references/spatial-sql.md")):
            with self.subTest(path=str(path.relative_to(REPO_ROOT))):
                self.assertEqual(option3_query(path.read_text(encoding="utf-8")), expected)
        self.assertIn("p.geom && ST_Expand(s.geom, 500 / (111319 * cos(radians(59.1))), 500 / 110574.0)", expected)
        self.assertIn("ST_DWithin(p.geom::geography, s.geom::geography, 500)", expected)


if __name__ == "__main__":
    unittest.main()
