"""Deterministic builder & SHA-256 freezer for the 80-case Tier-1 North-Star Suite."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from . import BLIND_CASES_PATH, BLIND_MANIFEST_PATH, DEV_CASES_PATH
from .dataset_stage12 import (
    build_stage1_digital_twin_cases,
    build_stage2_objective_diagnosis_cases,
)
from .dataset_stage34 import (
    build_stage3_jd_gap_cases,
    build_stage4_pedagogical_transfer_cases,
)
from .schema import NorthStarCase, compute_file_sha256, validate_northstar_suite


def build_all_northstar_cases() -> tuple[list[NorthStarCase], list[NorthStarCase]]:
    raw = [
        *build_stage1_digital_twin_cases(),
        *build_stage2_objective_diagnosis_cases(),
        *build_stage3_jd_gap_cases(),
        *build_stage4_pedagogical_transfer_cases(),
    ]
    dev: list[NorthStarCase] = []
    blind: list[NorthStarCase] = []
    for item in raw:
        case = NorthStarCase.model_validate(item)
        if case.split == "dev":
            dev.append(case)
        else:
            blind.append(case)
    return dev, blind


def write_frozen_northstar_catalogs(
    *,
    dev_path: Path = DEV_CASES_PATH,
    blind_path: Path = BLIND_CASES_PATH,
    manifest_path: Path = BLIND_MANIFEST_PATH,
) -> dict[str, Any]:
    dev_cases, blind_cases = build_all_northstar_cases()
    dev_path.parent.mkdir(parents=True, exist_ok=True)
    blind_path.parent.mkdir(parents=True, exist_ok=True)

    dev_path.write_text(
        "\n".join(json.dumps(c.model_dump(mode="json"), ensure_ascii=False) for c in dev_cases) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    blind_path.write_text(
        "\n".join(json.dumps(c.model_dump(mode="json"), ensure_ascii=False) for c in blind_cases) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    sha = compute_file_sha256(blind_path)
    manifest_path.write_text(f"{sha}  {blind_path.name}\n", encoding="utf-8", newline="\n")

    summary = validate_northstar_suite(dev_path, blind_path, manifest_path)
    if not summary["ok"]:
        raise RuntimeError(f"Generated North-Star suite failed validation: {summary['errors']}")
    return summary


if __name__ == "__main__":
    print(json.dumps(write_frozen_northstar_catalogs(), ensure_ascii=False, indent=2))
