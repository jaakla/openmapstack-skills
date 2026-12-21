#!/usr/bin/env python3
"""Deterministic healthy/mutated project fixtures for scientific-methodology checks."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import yaml

DEFECTS = (
    "season",
    "baseline",
    "vertical_datum",
    "lisa",
    "kriging",
    "privacy",
    "series_breaks",
    "metric_units",
)


def build_project(output: Path, defect: str | None) -> None:
    output.mkdir(parents=True, exist_ok=True)
    derived = output / "data" / "derived"
    derived.mkdir(parents=True, exist_ok=True)

    # 1. Elevation output + vertical datum sidecar
    (derived / "dtm.tif").write_bytes(b"II*\x00synthetic-dtm")
    vdatum_sidecar = derived / "dtm.vertical.json"
    if defect != "vertical_datum":
        vdatum_sidecar.write_text(
            json.dumps({"compound_crs": "EPSG:3301+5705", "geoid_model": "EST-GEOID2017"}, indent=2),
            encoding="utf-8",
        )

    # 2. Local spatial statistics (LISA) output
    if defect == "lisa":
        # Row 2 classified significant on raw p_sim=0.030 despite lisa_p_fdr=0.090 >= 0.05
        lisa_csv = "id,p_sim,lisa_p_fdr,lisa_q\n1,0.001,0.004,1\n2,0.030,0.090,1\n3,0.400,0.600,0\n"
    else:
        lisa_csv = "id,p_sim,lisa_p_fdr,lisa_q\n1,0.001,0.004,1\n2,0.030,0.090,0\n3,0.400,0.600,0\n"
    (derived / "lisa.csv").write_text(lisa_csv, encoding="utf-8")

    # 3. Interpolation prediction + kriging SD companion
    (derived / "temp_pred.csv").write_text("cell_id,temp_c\n1,21.5\n2,22.1\n3,20.8\n", encoding="utf-8")
    if defect != "kriging":
        (derived / "temp_sd.csv").write_text("cell_id,kriging_sd\n1,0.45\n2,0.82\n3,0.61\n", encoding="utf-8")

    # 4. Aggregated trajectory zones
    if defect == "privacy":
        od_csv = "zone_id,n_objects,mean_speed_kmh\nA,12,34.2\nB,3,28.1\nC,9,31.0\n"
    else:
        od_csv = "zone_id,n_objects,mean_speed_kmh\nA,12,34.2\nB,7,28.1\nC,9,31.0\n"
    (derived / "od_zones.csv").write_text(od_csv, encoding="utf-8")

    # 5. Metric columns (explicit unit suffixes vs bare ambiguous names)
    (derived / "parcels_named.csv").write_text("id,area_m2,dist_m\n1,1200.0,150.0\n", encoding="utf-8")
    (derived / "parcels_bare.csv").write_text("id,area,distance\n1,1200.0,150.0\n", encoding="utf-8")

    obs_t1 = {
        "sensor": "sentinel-2",
        "processing_level": "L2A",
        "processing_baseline": "03.01" if defect == "baseline" else "05.09",
        "acquired_at": "2021-07-10" if defect == "baseline" else ("2024-05-10" if defect == "season" else "2024-07-10"),
    }
    obs_t2 = {
        "sensor": "sentinel-2",
        "processing_level": "L2A",
        "processing_baseline": "05.09",
        "acquired_at": "2025-09-18" if defect == "season" else "2025-07-14",
    }

    series_breaks_2025 = [0.15, 0.38, 0.62, 0.84] if defect == "series_breaks" else [0.1, 0.3, 0.5, 0.7]

    dtm_output: dict = {
        "path": "data/derived/dtm.tif",
        "format": "COG (EPSG:3301)",
        "vertical_datum": {
            "crs": "EPSG:3301+5705",
            "geoid_model": "EST-GEOID2017",
        },
    }
    if defect != "vertical_datum":
        dtm_output["vertical_datum"]["sidecar_path"] = "data/derived/dtm.vertical.json"

    temp_output: dict = {
        "path": "data/derived/temp_pred.csv",
        "kind": "table",
        "analysis_type": "interpolation",
    }
    if defect != "kriging":
        temp_output["uncertainty_output"] = "temp_sd"

    project = {
        "schema": "openmapstack-project/v1",
        "project": {
            "id": "methodology-fixture",
            "title": "Methodology check fixture",
            "question": "Verify scientific methodology invariants.",
            "created_at": "2026-01-01T00:00:00Z",
            "updated_at": "2026-01-01T00:00:00Z",
            "status": "validated",
        },
        "interpretation": {
            "objective": "Synthetic methodology verification fixture",
            "assumptions": [{"id": "a1", "statement": "Synthetic test data", "rationale": "Eval fixture"}],
        },
        "sources": {
            "s2_t1": {
                "provider": "Copernicus",
                "access": {"method": "stac", "retrieved_at": "2026-01-01T00:00:00Z"},
                "version": {"identifier": "S2A_T1"},
                "license": {"name": "Copernicus Open"},
                "rationale": "Baseline scene",
                "observation": obs_t1,
            },
            "s2_t2": {
                "provider": "Copernicus",
                "access": {"method": "stac", "retrieved_at": "2026-01-01T00:00:00Z"},
                "version": {"identifier": "S2A_T2"},
                "license": {"name": "Copernicus Open"},
                "rationale": "Comparison scene",
                "observation": obs_t2,
            },
        },
        "overrides": [],
        "processing": {
            "analysis_crs": "EPSG:3301",
            "storage_crs": "EPSG:4326",
            "steps": [{"id": "step_1", "inputs": ["s2_t1", "s2_t2"], "outputs": ["dtm", "lisa", "temp_surface", "od_zones"]}],
        },
        "outputs": {
            "dtm": dtm_output,
            "lisa": {
                "path": "data/derived/lisa.csv",
                "kind": "table",
                "analysis_type": "local_spatial_stats",
                "table": {"columns": ["id", "p_sim", "lisa_p_fdr", "lisa_q"]},
            },
            "temp_surface": temp_output,
            "temp_sd": {
                "path": "data/derived/temp_sd.csv",
                "kind": "table",
                "table": {"columns": ["cell_id", "kriging_sd"]},
            },
            "od_zones": {
                "path": "data/derived/od_zones.csv",
                "kind": "table",
                "analysis_type": "trajectory_aggregate",
                "disclosure_control": {"min_k": 5, "count_column": "n_objects", "endpoints_truncated": True},
                "table": {"columns": ["zone_id", "n_objects", "mean_speed_kmh"]},
            },
        },
        "validation": {"required": [], "domain_checks": []},
        "presentation": {
            "map": {
                "basemap": {
                    "id": "osm",
                    "kind": "raster-xyz",
                    "tiles": ["https://tile.openstreetmap.org/{z}/{x}/{y}.png"],
                    "attribution": "OpenStreetMap",
                },
                "series": [
                    {
                        "id": "ndvi_series",
                        "panels": [
                            {"id": "2024", "breaks": [0.1, 0.3, 0.5, 0.7], "ramp": "YlGn"},
                            {"id": "2025", "breaks": series_breaks_2025, "ramp": "YlGn"},
                        ],
                    }
                ],
            }
        },
        "runtime": {"implementation": {"pipeline": "pipeline.py"}},
        "runs": {
            "latest": {
                "id": "run-1",
                "started_at": "2026-01-01T00:00:00Z",
                "completed_at": "2026-01-01T00:01:00Z",
                "status": "passed",
                "inputs_hash": "sha256:" + "0" * 64,
                "outputs_hash": "sha256:" + "0" * 64,
                "validation_report": "validation/latest-report.json",
            }
        },
    }
    (output / "project.yaml").write_text(yaml.safe_dump(project, sort_keys=False), encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("--break", dest="defect", choices=DEFECTS, default=None)
    args = parser.parse_args()
    build_project(args.output, args.defect)


if __name__ == "__main__":
    main()
