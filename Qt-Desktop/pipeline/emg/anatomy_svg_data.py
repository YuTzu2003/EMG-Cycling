"""Bundled anatomy artwork used by the body map."""
from __future__ import annotations

import json
from importlib.resources import files

ANATOMY_SVG = json.loads(files(__package__).joinpath("anatomy_svg.json").read_text(encoding="utf-8"))
for view in ANATOMY_SVG.values():
    view["viewBox"] = tuple(view["viewBox"])
