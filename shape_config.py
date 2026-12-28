"""Shape-parameter resolution for procedural 3D model generation.

Every organism gets a cell + colony shape, via a fallback chain so 3D
generation never silently does nothing:

  1. a per-organism custom override stored in organisms.shape_config (JSON)
  2. a built-in config for well-known (genus, species) pairs
  3. a generic default inferred from gram_stain / morphology hints, or a
     plain default if nothing is known

Colony entries describe a cluster scene (see microbe3d.colony_cluster_scene):
color, how many individual colonies to scatter, their size range, a growth
profile (how the dome rises), a texture_style (granular/dry/glossy/mucoid,
which drives surface bump height and whether a specular highlight is baked
in), and an edge style (entire/undulate/rhizoid/filamentous, which drives
how irregular the colony boundary is). Cell entries carry a color too, kept
close to the real Gram-stain reaction (crystal-violet purple for positive,
safranin pink-red for negative) since that's the one coloring cue with an
actual biological basis here; everything else is illustrative, chosen so
distinct colonies and strains are easy to tell apart at a glance, not a
claim about a specific strain's real-world pigmentation.
"""
import json

# (genus, species) -> cell + colony shape params (illustrative morphologies).
BUILTIN_SHAPES = {
    ("Saccharomyces", "cerevisiae"): dict(
        cell=dict(kind="ellipsoid", rx=8.0, ry=7.0, rz=9.0, color=(0.92, 0.88, 0.74)),
        colony=dict(profile="convex", n_colonies=16, colony_radius_mm=(6.0, 13.0),
                    texture_style="glossy", edge="entire",
                    color=(0.93, 0.90, 0.80))),
    ("Saccharomyces", "pastorianus"): dict(
        cell=dict(kind="ellipsoid", rx=8.0, ry=7.0, rz=8.5, color=(0.90, 0.87, 0.80)),
        colony=dict(profile="raised", n_colonies=14, colony_radius_mm=(6.0, 12.0),
                    texture_style="glossy", edge="entire",
                    color=(0.88, 0.86, 0.84))),
    ("Brettanomyces", "spp."): dict(
        cell=dict(kind="ellipsoid", rx=7.0, ry=6.0, rz=11.0, color=(0.80, 0.70, 0.60)),
        colony=dict(profile="raised", n_colonies=12, colony_radius_mm=(5.0, 11.0),
                    texture_style="dry", edge="undulate",
                    color=(0.78, 0.66, 0.56))),
    ("Lactobacillus", "brevis"): dict(
        cell=dict(kind="rod", radius=2.5, length=16.0, color=(0.46, 0.27, 0.56)),
        colony=dict(profile="flat", n_colonies=22, colony_radius_mm=(3.0, 7.0),
                    texture_style="granular", edge="entire",
                    color=(0.90, 0.87, 0.80))),
    ("Pediococcus", "damnosus"): dict(
        cell=dict(kind="coccus", radius=7.0, color=(0.48, 0.26, 0.58)),
        colony=dict(profile="raised", n_colonies=20, colony_radius_mm=(2.5, 6.0),
                    texture_style="mucoid", edge="entire",
                    color=(0.91, 0.89, 0.83))),
    ("Acetobacter", "spp."): dict(
        cell=dict(kind="rod", radius=2.2, length=10.0, color=(0.83, 0.37, 0.42)),
        colony=dict(profile="flat", n_colonies=10, colony_radius_mm=(6.0, 15.0),
                    texture_style="mucoid", edge="undulate",
                    color=(0.86, 0.83, 0.74))),
    ("Bacillus", "subtilis"): dict(
        cell=dict(kind="rod", radius=2.8, length=14.0, color=(0.47, 0.28, 0.57)),
        colony=dict(profile="umbonate", n_colonies=9, colony_radius_mm=(8.0, 18.0),
                    texture_style="dry", edge="rhizoid",
                    color=(0.84, 0.80, 0.68))),
}

GENERIC_DEFAULT = dict(
    cell=dict(kind="coccus", radius=6.0, color=(0.75, 0.72, 0.68)),
    colony=dict(profile="raised", n_colonies=14, colony_radius_mm=(5.0, 13.0),
               texture_style="granular", edge="entire",
               color=(0.87, 0.84, 0.76)),
)

_COLONY_DEFAULTS = dict(profile="raised", n_colonies=14, colony_radius_mm=(5.0, 13.0),
                        texture_style="granular", edge="entire",
                        color=(0.87, 0.84, 0.76))

GRAM_POSITIVE_COLOR = (0.47, 0.27, 0.57)   # crystal-violet retained -- purple
GRAM_NEGATIVE_COLOR = (0.83, 0.35, 0.42)   # safranin counterstain -- pink/red


def resolve_shape_config(org):
    """org: a sqlite3.Row or dict with genus/species/shape_config/gram_stain."""
    custom = org["shape_config"] if "shape_config" in org.keys() else None
    if custom:
        try:
            cfg = json.loads(custom)
            if "cell" in cfg and "colony" in cfg:
                cfg["colony"] = dict(_COLONY_DEFAULTS, **cfg["colony"])
                return cfg
        except (ValueError, TypeError):
            pass

    key = (org["genus"], org["species"])
    if key in BUILTIN_SHAPES:
        return BUILTIN_SHAPES[key]

    gram = (org["gram_stain"] if "gram_stain" in org.keys() else None) or ""
    if gram.lower().startswith("neg"):
        return dict(cell=dict(kind="rod", radius=2.3, length=12.0, color=GRAM_NEGATIVE_COLOR),
                   colony=dict(_COLONY_DEFAULTS, profile="flat", n_colonies=12,
                              colony_radius_mm=(6.0, 15.0), texture_style="mucoid"))
    if gram.lower().startswith("pos"):
        return dict(cell=dict(kind="coccus", radius=6.5, color=GRAM_POSITIVE_COLOR),
                   colony=dict(_COLONY_DEFAULTS, profile="raised", n_colonies=18,
                              colony_radius_mm=(3.0, 8.0), texture_style="granular"))

    return GENERIC_DEFAULT
