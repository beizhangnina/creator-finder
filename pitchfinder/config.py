"""Brand / campaign config — makes Creator Finder reusable across products.

A campaign is described by a small YAML file (see brands/example.yaml). The
`campaign` command reads it and drives the whole funnel. Everything has a
sensible default so a minimal config (just brand + positioning + themes) works.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


@dataclass
class DiscoveryCfg:
    # Glasser primary (Brave index) + supplement (Google via Serper), merged.
    # Also: "glasser-exa" (semantic), "brave" (legacy direct API, needs BRAVE_API_KEY).
    providers: list[str] = field(default_factory=lambda: ["glasser", "glasser-supplement"])
    per_platform_queries: int = 4
    # Run the search+LLM fallback discovery only when the web sweep returns fewer
    # than this many candidates.
    fallback_min: int = 60
    fallback_model: str = ""      # "" = PITCHFINDER_DISCOVERY_MODEL / provider default


@dataclass
class TieringCfg:
    # A/B/drop is a judgment task; "" = PITCHFINDER_CLASSIFY_MODEL / provider default
    # (picked in benchmarks/llm-models.md). Scoring (the high-volume filter) is separate.
    model: str = ""
    drop_content_farms: bool = True


@dataclass
class DeepDiveCfg:
    tier: str = "A"               # only deep-dive this tier
    top_n: int = 5                # …and only its top N
    model: str = ""               # "" = PITCHFINDER_DEEPDIVE_MODEL / provider default


@dataclass
class ContactsCfg:
    # LinkedIn + X only by default; email discovery (RSS/about page/personal site) is opt-in.
    email: bool = False
    # Which tiers get the paid LinkedIn people search when free sources found none:
    # "AB" (default, ~$0.002 each), "A", or "off".
    paid_linkedin: str = "AB"


@dataclass
class BudgetCfg:
    max_deepdive: int = 8         # hard cap on deep-dive calls / run
    pitch_b_top_n: int = 60       # pitch angles: all Tier-A + top-N Tier-B by score (cost cap)


@dataclass
class BrandConfig:
    brand: str
    display_name: str = ""        # optional pretty title for the report header
    one_liner: str = ""
    positioning: str = ""
    themes: list[str] = field(default_factory=list)
    competitors: list[str] = field(default_factory=list)
    do_not: list[str] = field(default_factory=list)
    platforms: list[str] = field(default_factory=lambda: ["substack", "blog", "podcast", "youtube"])
    discovery: DiscoveryCfg = field(default_factory=DiscoveryCfg)
    tiering: TieringCfg = field(default_factory=TieringCfg)
    deepdive: DeepDiveCfg = field(default_factory=DeepDiveCfg)
    budget: BudgetCfg = field(default_factory=BudgetCfg)
    contacts: ContactsCfg = field(default_factory=ContactsCfg)

    def report_meta(self) -> dict:
        """Structured metadata for the HTML report header / brief."""
        if self.display_name:
            title = self.display_name
        else:
            # brand (title-cased) + product line if the one-liner names one.
            title = self.brand.replace("-", " ").replace("_", " ").title()
            if "(" in self.one_liner and ")" in self.one_liner:
                inner = self.one_liner.split("(", 1)[1].split(")", 1)[0].strip()
                if inner and inner.lower() not in title.lower():
                    title = f"{title} · {inner}"
        return {
            "title": title,
            "one_liner": self.one_liner,
            "positioning": self.positioning,
            "themes": self.themes,
            "competitors": self.competitors,
        }

    def launch_description(self) -> str:
        """Compose the free-form launch description fed to search/scoring."""
        parts = [self.one_liner, self.positioning]
        if self.themes:
            parts.append("Themes: " + ", ".join(self.themes) + ".")
        if self.competitors:
            parts.append("Category peers: " + ", ".join(self.competitors) + ".")
        return " ".join(p for p in parts if p).strip()


def _sub(cls, data: Any):
    """Build a nested dataclass from a dict, ignoring unknown keys."""
    if not isinstance(data, dict):
        return cls()
    known = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
    return cls(**{k: v for k, v in data.items() if k in known})


def _migrate(raw: dict) -> dict:
    """Accept configs written for the Brave/Querit/Apodex version.

    apodex_fallback_min -> fallback_min; apodex_model -> fallback_model; apodex-* model
    ids are dropped (that API is gone, the default model is used instead); "querit"
    is removed from providers (if nothing usable is left, web discovery falls back to
    the Glasser defaults at run time)."""
    disc = dict(raw.get("discovery") or {})
    if "apodex_fallback_min" in disc:
        disc.setdefault("fallback_min", disc.pop("apodex_fallback_min"))
    if "apodex_model" in disc:
        disc.setdefault("fallback_model", disc.pop("apodex_model"))
    if str(disc.get("fallback_model", "")).startswith("apodex"):
        disc["fallback_model"] = ""
    if isinstance(disc.get("providers"), list):
        disc["providers"] = [p for p in disc["providers"] if p != "querit"] or ["glasser", "glasser-supplement"]
    dd = dict(raw.get("deepdive") or {})
    if str(dd.get("model", "")).startswith("apodex"):
        dd["model"] = ""
    return {**raw, "discovery": disc, "deepdive": dd}


def load_brand_config(path: str | Path) -> BrandConfig:
    raw = yaml.safe_load(Path(path).read_text()) or {}
    if "brand" not in raw:
        raise ValueError(f"{path}: brand config must have a 'brand' field")
    raw = _migrate(raw)
    return BrandConfig(
        brand=raw["brand"],
        display_name=raw.get("display_name", ""),
        one_liner=raw.get("one_liner", ""),
        positioning=raw.get("positioning", ""),
        themes=list(raw.get("themes", []) or []),
        competitors=list(raw.get("competitors", []) or []),
        do_not=list(raw.get("do_not", []) or []),
        platforms=list(raw.get("platforms", []) or []) or ["substack", "blog", "podcast", "youtube"],
        discovery=_sub(DiscoveryCfg, raw.get("discovery")),
        tiering=_sub(TieringCfg, raw.get("tiering")),
        deepdive=_sub(DeepDiveCfg, raw.get("deepdive")),
        budget=_sub(BudgetCfg, raw.get("budget")),
        contacts=_sub(ContactsCfg, raw.get("contacts")),
    )
