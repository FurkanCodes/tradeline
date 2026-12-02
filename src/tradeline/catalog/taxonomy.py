"""The product taxonomy the enrichment agent fills in.

Each category lists the attributes a B2B buyer filters on. ``required``
attributes must be present before a product can publish without review.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class AttributeSpec:
    name: str
    description: str
    required: bool = False


@dataclass(frozen=True)
class Category:
    key: str
    label: str
    attributes: tuple[AttributeSpec, ...]

    def names(self) -> set[str]:
        return {a.name for a in self.attributes}

    def required(self) -> set[str]:
        return {a.name for a in self.attributes if a.required}


A = AttributeSpec

TAXONOMY: dict[str, Category] = {
    c.key: c
    for c in (
        Category("ball_valve", "Ball Valves", (
            A("size", "Nominal pipe size, e.g. 1/2 in, DN15", True),
            A("body_material", "e.g. 316 stainless steel, brass, carbon steel", True),
            A("end_connection", "e.g. FNPT threaded, socket weld, flanged ANSI 150", True),
            A("pressure_rating", "e.g. 1000 psi WOG, PN40", True),
            A("max_temperature", "Maximum service temperature"),
            A("seat_material", "e.g. PTFE, RPTFE"),
            A("port", "full port or standard port"),
            A("operation", "e.g. lever, pneumatic actuator, gear"),
        )),
        Category("hydraulic_fitting", "Hydraulic Fittings", (
            A("fitting_type", "e.g. straight adapter, 90 degree elbow, tee", True),
            A("end_1", "First end: thread type and size, e.g. -08 JIC male", True),
            A("end_2", "Second end: thread type and size, e.g. -08 ORB male", True),
            A("material", "e.g. zinc-plated steel, 316 stainless", True),
            A("max_pressure", "Maximum working pressure"),
        )),
        Category("bearing", "Bearings", (
            A("bearing_type", "e.g. deep groove ball, tapered roller, needle", True),
            A("bore_diameter", "Inner diameter", True),
            A("outer_diameter", "Outer diameter", True),
            A("width", "Width", True),
            A("seal_type", "e.g. 2RS rubber seals, ZZ metal shields, open"),
            A("dynamic_load_rating", "Basic dynamic load rating, e.g. 14 kN"),
            A("designation", "Bearing number, e.g. 6205-2RS"),
        )),
        Category("fastener", "Bolts & Screws", (
            A("fastener_type", "e.g. hex head cap screw, socket head cap screw", True),
            A("thread_size", "e.g. M10 x 1.5, 3/8-16 UNC", True),
            A("length", "Length", True),
            A("material", "e.g. alloy steel, 18-8 stainless", True),
            A("grade", "Strength grade or property class, e.g. Grade 8, 10.9"),
            A("finish", "e.g. zinc plated, black oxide, plain"),
            A("standard", "e.g. DIN 933, ISO 4017, ASME B18.2.1"),
        )),
        Category("electric_motor", "Electric Motors", (
            A("power", "Rated output, e.g. 2 HP, 1.5 kW", True),
            A("voltage", "e.g. 208-230/460 V", True),
            A("phase", "single phase or three phase", True),
            A("speed", "Rated speed, e.g. 1800 rpm", True),
            A("frame", "e.g. NEMA 56C, IEC 90L"),
            A("enclosure", "e.g. TEFC, ODP"),
            A("frequency", "e.g. 60 Hz"),
            A("efficiency_class", "e.g. NEMA Premium, IE3"),
        )),
    )
}


def taxonomy_prompt() -> str:
    """The taxonomy as text for the system prompt (stable, so it caches)."""
    lines = []
    for c in TAXONOMY.values():
        lines.append(f"## {c.key} ({c.label})")
        for a in c.attributes:
            req = " [required]" if a.required else ""
            lines.append(f"- {a.name}{req}: {a.description}")
        lines.append("")
    return "\n".join(lines)
