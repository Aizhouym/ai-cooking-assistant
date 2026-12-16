"""Pinned UniTools recipe snapshot and serving-size helpers."""

from __future__ import annotations

import json
import math
from functools import lru_cache
from pathlib import Path

CATALOG_PATH = Path(__file__).resolve().parent.parent / "data" / "unitools-recipes-v2.0.0.json"
CATALOG_URL = "https://theunitools.com/en/data"


@lru_cache(maxsize=1)
def catalog_data() -> dict:
    data = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    if data.get("version") != "2.0.0" or data.get("license") != "CC BY-SA 4.0":
        raise ValueError("The local UniTools snapshot has an unexpected version or license.")
    return data


@lru_cache(maxsize=1)
def catalog_recipes() -> tuple[dict, ...]:
    return tuple(catalog_data()["recipes"])


@lru_cache(maxsize=1)
def catalog_countries() -> tuple[dict, ...]:
    return tuple(catalog_data()["countries"])


def scaled_amount(item: dict, servings: int, base_servings: int) -> str:
    """Scale measured ingredients; dampen seasoning changes and keep fixed items fixed."""
    quantity = item.get("quantity")
    unit = item.get("unit", "")
    if quantity is None or unit == "toTaste":
        return "to taste"
    factor = servings / base_servings
    scaling = item.get("scaling")
    if scaling == "damped":
        factor = math.sqrt(factor)
    elif scaling == "fixed":
        factor = 1
    value = quantity * factor
    if unit in {"piece", "clove", "slice", "sprig"}:
        value = round(value * 2) / 2
    elif unit in {"g", "ml"} and value >= 10:
        value = round(value)
    else:
        value = round(value, 1)
    value_text = f"{value:g}"
    return value_text if unit == "piece" else f"{value_text} {unit}".strip()


def usable_photo(photo: dict | None) -> bool:
    if not photo or not photo.get("url") or not photo.get("author"):
        return False
    license_name = photo.get("license", "")
    return license_name.startswith("CC ") or license_name == "CC0" or license_name.casefold() == "public domain"
