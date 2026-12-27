"""Loader and validator for G2 brand configuration files."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ndr_rescue.domain.models import BrandConfig

DEFAULT_BRANDS_PATH = Path(__file__).with_name("brands.json")


def load_brand_configs(path: Path = DEFAULT_BRANDS_PATH) -> dict[str, BrandConfig]:
    """Load and strictly validate brand configs; fails fast on safety-override keys."""
    raw_data: Any = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw_data, dict) or not isinstance(raw_data.get("brands"), list):
        raise ValueError("brands.json must contain a top-level 'brands' list")
    registry: dict[str, BrandConfig] = {}
    for item in raw_data["brands"]:
        if not isinstance(item, dict):
            raise ValueError("Each brand config entry must be a JSON object")
        cfg = BrandConfig.from_dict(item)
        registry[cfg.brand_id] = cfg
    if "default" not in registry:
        raise ValueError("brands.json must define a 'default' brand")
    return registry


def resolve_brand(brand_name_or_id: str, registry: dict[str, BrandConfig]) -> BrandConfig:
    """Resolve brand slug safely, falling back to 'default'."""
    slug = brand_name_or_id.strip().lower().replace(" ", "_")
    return registry.get(slug, registry["default"])
