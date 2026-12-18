"""Rod presets.

Most rods share Fisch's plain reel UI (white bar, slate-blue fish line on a dark
track); the "standard" preset reads that. Some rods (and some skins/cosmetics,
even on ordinary rods) draw their own reel UI, which needs its own reader and
maybe its own settings. Each of those gets a preset here, built one at a time
from screenshots of that rod.

A preset can:
  - pick the Detector that reads the screen (detector(cfg) -> Detector-like), and
  - override config values ({"reel": {"accel": 800}}) on top of config.toml.
"""
import copy
import logging
from dataclasses import dataclass, field
from typing import Callable

log = logging.getLogger(__name__)

DEFAULT = "standard"


def _standard_detector(cfg):
    from .fishing import Detector
    return Detector(cfg)


def _zanshin_detector(cfg):
    from .zanshin import ZanshinDetector
    return ZanshinDetector(cfg)


def _zanshin_helper(cfg, inputs, clock, sleep):
    from .zanshin import SoulJudgement
    return SoulJudgement(cfg, inputs, clock, sleep)


@dataclass(frozen=True)
class Preset:
    id: str
    name: str
    summary: str
    ready: bool = True
    detector: Callable | None = None
    reel_helper: Callable | None = None   # (cfg, inputs, clock, sleep) -> .on_frame(t, frame)
    overrides: dict = field(default_factory=dict)

    def configure(self, cfg: dict) -> dict:
        """config.toml values with this preset's overrides applied (a copy)."""
        out = copy.deepcopy(cfg)
        for section, values in self.overrides.items():
            out.setdefault(section, {}).update(values)
        out.setdefault("general", {})["preset"] = self.id
        return out

    def make_detector(self, cfg: dict):
        return (self.detector or _standard_detector)(cfg)

    def make_reel_helper(self, cfg, inputs, clock, sleep):
        """Something that watches each reel frame (e.g. Soul Judgement), or None."""
        return self.reel_helper(cfg, inputs, clock, sleep) if self.reel_helper else None


PRESETS = [
    Preset(
        id="standard",
        name="Standard",
        summary="Rods with Fisch's normal reel UI: white bar, thin slate-blue fish line "
                "on a dark track. Works for any rod without its own reel UI or a skin "
                "that changes it.",
    ),
    Preset(
        id="zanshin_zen",
        name="Black Fairy · Zanshin Zen skin",
        summary="The Zanshin Zen reel: black 禅 bar on a silver blade, the fish is a "
                "hanging kunai. Also does Soul Judgement: presses your special action "
                "key (Settings → Zanshin Zen) so the sliding bar stops on the black gem. "
                "Shaking is unchanged.",
        detector=_zanshin_detector,
        reel_helper=_zanshin_helper,
    ),
    Preset(
        id="black_fairy",
        name="Black Fairy (no skin)",
        summary="Has its own reel UI. Not built yet: needs a recording of its reel.",
        ready=False,
    ),
    Preset(
        id="pinions_aria",
        name="Pinion's Aria",
        summary="Has its own reel UI. Not built yet: needs a recording of its reel.",
        ready=False,
    ),
    Preset(
        id="santas_wishkeeper",
        name="Santa's Wishkeeper",
        summary="Has its own reel UI. Not built yet: needs a recording of its reel.",
        ready=False,
    ),
]
BY_ID = {p.id: p for p in PRESETS}


def get(preset_id: str | None) -> Preset:
    p = BY_ID.get(preset_id or DEFAULT)
    if p is None:
        log.warning("unknown preset %r, using Standard", preset_id)
        return BY_ID[DEFAULT]
    if not p.ready:
        log.warning("preset %s isn't built yet, using Standard", p.name)
        return BY_ID[DEFAULT]
    return p


def active(cfg: dict) -> Preset:
    return get(cfg.get("general", {}).get("preset"))
