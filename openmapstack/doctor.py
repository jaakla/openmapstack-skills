"""Read-only environment and tool readiness probe (``openmapstack doctor``).

Reports host resources and probes heavy geospatial/QA tools in seconds without
installing or downloading anything, so agents and scripts can pick the fastest
working method upfront instead of discovering broken tools mid-pipeline.
"""

from __future__ import annotations

import importlib.metadata
import importlib.util
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from . import __version__

SCHEMA = "openmapstack-doctor/v1"

# Minimal reference-complete OSM XML (3 nodes, 1 footway) used to probe
# valhalla_build_tiles in <1 s without any network or external fixture.
_TINY_OSM_XML = """<?xml version="1.0" encoding="UTF-8"?>
<osm version="0.6" generator="openmapstack-doctor">
  <node id="1" lat="58.3800" lon="26.7220"/>
  <node id="2" lat="58.3805" lon="26.7225"/>
  <node id="3" lat="58.3810" lon="26.7230"/>
  <way id="10">
    <nd ref="1"/><nd ref="2"/><nd ref="3"/>
    <tag k="highway" v="footway"/>
  </way>
</osm>
"""


def _memory_gb() -> float | None:
    try:
        if hasattr(os, "sysconf") and "SC_PAGE_SIZE" in os.sysconf_names and "SC_PHYS_PAGES" in os.sysconf_names:
            total = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
            if total > 0:
                return round(total / (1024 ** 3), 2)
    except (OSError, ValueError):
        pass
    meminfo = Path("/proc/meminfo")
    if meminfo.is_file():
        for line in meminfo.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("MemTotal:"):
                parts = line.split()
                if len(parts) >= 2 and parts[1].isdigit():
                    return round(int(parts[1]) / (1024 ** 2), 2)
    return None


def _host_info(path: Path) -> dict[str, Any]:
    disk_free_gb: float | None = None
    try:
        usage = shutil.disk_usage(path)
        disk_free_gb = round(usage.free / (1024 ** 3), 2)
    except OSError:
        pass
    return {
        "cpu_count": os.cpu_count(),
        "memory_gb": _memory_gb(),
        "disk_free_gb": disk_free_gb,
        "python_version": platform.python_version(),
        "python_executable": sys.executable,
        "platform": platform.platform(),
    }


def _pkg_version(name: str) -> str | None:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return None


def _probe_duckdb_spatial() -> dict[str, Any]:
    started = time.perf_counter()
    if importlib.util.find_spec("duckdb") is None:
        return {
            "status": "unavailable",
            "version": None,
            "duration_ms": round((time.perf_counter() - started) * 1000, 1),
            "detail": "duckdb is not installed (install openmapstack[geo])",
            "capabilities": {},
        }
    try:
        import duckdb  # type: ignore

        con = duckdb.connect(":memory:")
        try:
            con.execute("LOAD spatial;")
            has_readosm = bool(
                con.execute(
                    "SELECT count(*) FROM duckdb_functions() WHERE lower(function_name) = 'st_readosm'"
                ).fetchone()[0]
            )
            has_httpfs = False
            try:
                con.execute("LOAD httpfs;")
                has_httpfs = True
            except Exception:  # noqa: BLE001
                pass
        finally:
            con.close()
        return {
            "status": "available",
            "version": _pkg_version("duckdb") or getattr(duckdb, "__version__", None),
            "duration_ms": round((time.perf_counter() - started) * 1000, 1),
            "detail": "DuckDB spatial extension loaded"
            + (" (ST_ReadOSM available)" if has_readosm else " (ST_ReadOSM absent)"),
            "capabilities": {"st_readosm": has_readosm, "httpfs": has_httpfs},
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "status": "broken",
            "version": _pkg_version("duckdb"),
            "duration_ms": round((time.perf_counter() - started) * 1000, 1),
            "detail": f"duckdb spatial extension failed to load without downloading: {exc}",
            "capabilities": {},
        }


def _probe_binary(name: str, version_args: list[str], *, missing_detail: str) -> dict[str, Any]:
    started = time.perf_counter()
    binary = shutil.which(name)
    if not binary:
        return {
            "status": "unavailable",
            "version": None,
            "path": None,
            "duration_ms": round((time.perf_counter() - started) * 1000, 1),
            "detail": missing_detail,
        }
    try:
        proc = subprocess.run([binary, *version_args], capture_output=True, text=True, timeout=5)
        output = (proc.stdout or proc.stderr or "").strip().splitlines()
        first_line = output[0].strip() if output else ""
        if proc.returncode != 0:
            return {
                "status": "broken",
                "version": first_line or None,
                "path": binary,
                "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                "detail": f"{name} exited with status {proc.returncode}: {first_line}",
            }
        return {
            "status": "available",
            "version": first_line or None,
            "path": binary,
            "duration_ms": round((time.perf_counter() - started) * 1000, 1),
            "detail": first_line or f"{name} available at {binary}",
        }
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {
            "status": "broken",
            "version": None,
            "path": binary,
            "duration_ms": round((time.perf_counter() - started) * 1000, 1),
            "detail": f"{name} probe failed: {exc}",
        }


def _probe_pyosmium() -> dict[str, Any]:
    started = time.perf_counter()
    if importlib.util.find_spec("osmium") is None:
        return {
            "status": "unavailable",
            "version": None,
            "duration_ms": round((time.perf_counter() - started) * 1000, 1),
            "detail": "pyosmium (osmium) is not installed",
        }
    try:
        import osmium  # type: ignore # noqa: F401

        version = _pkg_version("osmium")
        return {
            "status": "available",
            "version": version,
            "duration_ms": round((time.perf_counter() - started) * 1000, 1),
            "detail": f"pyosmium {version or 'installed'} importable",
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "status": "broken",
            "version": _pkg_version("osmium"),
            "duration_ms": round((time.perf_counter() - started) * 1000, 1),
            "detail": f"pyosmium import failed: {exc}",
        }


def _probe_valhalla(timeout_s: float = 15.0) -> dict[str, Any]:
    started = time.perf_counter()
    if importlib.util.find_spec("valhalla") is None:
        return {
            "status": "unavailable",
            "version": None,
            "duration_ms": round((time.perf_counter() - started) * 1000, 1),
            "detail": "pyvalhalla is not installed",
        }
    version = _pkg_version("pyvalhalla")
    try:
        import valhalla  # type: ignore

        with tempfile.TemporaryDirectory(prefix="openmapstack-doctor-valhalla-") as tmp:
            root = Path(tmp)
            osm_file = root / "probe.osm"
            osm_file.write_text(_TINY_OSM_XML, encoding="utf-8")
            tiles = root / "tiles"
            tiles.mkdir()
            config = valhalla.get_config(tile_dir=tiles, tile_extract="")
            config["mjolnir"].update(
                concurrency=1,
                max_cache_size=33554432,
                id_table_size=100000,
                admin="",
                timezone="",
                traffic_extract="",
                landmarks="",
            )
            config["mjolnir"]["data_processing"]["use_admin_db"] = False
            cfg_file = root / "valhalla.json"
            cfg_file.write_text(json.dumps(config), encoding="utf-8")
            search_path = os.pathsep.join([str(Path(sys.executable).parent), os.environ.get("PATH", "")])
            proc = subprocess.run(
                [sys.executable, "-m", "valhalla", "valhalla_build_tiles", "-c", str(cfg_file), "-j", "1", str(osm_file)],
                capture_output=True,
                text=True,
                timeout=timeout_s,
                env={**os.environ, "PATH": search_path},
            )
            produced = list(tiles.rglob("*.gph"))
            if proc.returncode != 0 or not produced:
                tail = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip().splitlines()[-3:]
                return {
                    "status": "broken",
                    "version": version,
                    "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                    "detail": f"valhalla_build_tiles probe failed (exit {proc.returncode}): {' | '.join(tail)}",
                }
        return {
            "status": "available",
            "version": version,
            "duration_ms": round((time.perf_counter() - started) * 1000, 1),
            "detail": f"pyvalhalla {version or ''} built {len(produced)} tile(s) on synthetic OSM probe".strip(),
        }
    except (Exception, subprocess.TimeoutExpired) as exc:  # noqa: BLE001
        return {
            "status": "broken",
            "version": version,
            "duration_ms": round((time.perf_counter() - started) * 1000, 1),
            "detail": f"valhalla probe failed: {exc}",
        }


def _probe_playwright_chromium(*, launch_browser: bool = True, timeout_s: float = 10.0) -> dict[str, Any]:
    started = time.perf_counter()
    if importlib.util.find_spec("playwright") is None:
        return {
            "status": "unavailable",
            "version": None,
            "duration_ms": round((time.perf_counter() - started) * 1000, 1),
            "detail": "playwright is not installed (install openmapstack[visual])",
        }
    version = _pkg_version("playwright")
    if not launch_browser:
        return {
            "status": "available",
            "version": version,
            "duration_ms": round((time.perf_counter() - started) * 1000, 1),
            "detail": "playwright importable (browser launch probe skipped)",
        }
    try:
        from playwright.sync_api import sync_playwright  # type: ignore

        with sync_playwright() as pw:
            browser = pw.chromium.launch(timeout=int(timeout_s * 1000))
            browser_version = browser.version
            browser.close()
        return {
            "status": "available",
            "version": f"playwright {version or '?'} / chromium {browser_version}",
            "duration_ms": round((time.perf_counter() - started) * 1000, 1),
            "detail": f"headless Chromium launched cleanly ({browser_version})",
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "status": "broken",
            "version": version,
            "duration_ms": round((time.perf_counter() - started) * 1000, 1),
            "detail": f"headless Chromium unavailable: {exc}",
        }


def _recommendations(host: dict[str, Any], tools: dict[str, dict[str, Any]]) -> dict[str, str]:
    mem = host.get("memory_gb")
    duck = tools["duckdb_spatial"]
    osmium_tool = tools["osmium_tool"]
    valhalla = tools["valhalla"]
    browser = tools["playwright_chromium"]

    if duck["status"] == "available" and duck.get("capabilities", {}).get("st_readosm"):
        osm_lookup = "duckdb_st_readosm (sub-second SQL scan directly on local PBF, ~400 MB RAM)"
    elif osmium_tool["status"] == "available":
        osm_lookup = "osmium tags-filter / extract (fast C++ CLI)"
    else:
        osm_lookup = "pyosmium (slower pure-Python streaming fallback; install duckdb spatial or osmium-tool)"

    if osmium_tool["status"] == "available" and (mem is None or mem >= 6.0):
        osm_clip = "osmium-tool extract --strategy smart (seconds, ~3.8 GB peak RAM on country PBF)"
    elif osmium_tool["status"] == "available":
        osm_clip = "pyosmium fallback recommended on <6 GB RAM (osmium-tool needs ~3.8 GB on country PBF)"
    else:
        osm_clip = "pyosmium fallback (slow on country PBF; install osmium-tool for PBF-to-PBF clipping, or use DuckDB ST_ReadOSM if PBF output is not needed)"

    if valhalla["status"] == "available":
        routing = "valhalla (tile build probe passed; or DuckDB ST_ReadOSM + plain-graph Dijkstra for simple city-scale walking catchments)"
    elif duck["status"] == "available" and duck.get("capabilities", {}).get("st_readosm"):
        routing = "duckdb_st_readosm + plain-graph Dijkstra (Valhalla unavailable/broken in this environment)"
    else:
        routing = "plain-graph Dijkstra on clipped OSM network (Valhalla unavailable/broken)"

    if browser["status"] == "available":
        browser_qa = "ready (run `openmapstack verify --fast` first for <1 s static hook checks, then `openmapstack verify`)"
    else:
        browser_qa = "unavailable (browser checks will report not_testable; install openmapstack[visual] and `python -m playwright install chromium`)"

    return {
        "osm_poi_and_graph_read": osm_lookup,
        "osm_pbf_clip": osm_clip,
        "pedestrian_routing": routing,
        "browser_qa": browser_qa,
    }


def run_doctor(*, probe_browser: bool = True, path: str | Path = ".") -> dict[str, Any]:
    """Run all read-only environment and tool probes and return an ``openmapstack-doctor/v1`` payload."""
    started = time.perf_counter()
    target = Path(path).resolve()
    host = _host_info(target if target.exists() else Path.cwd())
    tools = {
        "duckdb_spatial": _probe_duckdb_spatial(),
        "osmium_tool": _probe_binary("osmium", ["--version"], missing_detail="osmium-tool CLI not found on PATH"),
        "pyosmium": _probe_pyosmium(),
        "valhalla": _probe_valhalla(),
        "playwright_chromium": _probe_playwright_chromium(launch_browser=probe_browser),
        "gdal": _probe_binary("ogr2ogr", ["--version"], missing_detail="ogr2ogr (GDAL CLI) not found on PATH"),
        "qgis": _probe_binary("qgis_process", ["--version"], missing_detail="qgis_process not found on PATH"),
    }
    broken = [name for name, info in tools.items() if info["status"] == "broken"]
    status = "degraded" if broken or tools["duckdb_spatial"]["status"] != "available" else "ok"
    return {
        "schema": SCHEMA,
        "package_version": __version__,
        "status": status,
        "duration_ms": round((time.perf_counter() - started) * 1000, 1),
        "host": host,
        "tools": tools,
        "recommendations": _recommendations(host, tools),
    }
