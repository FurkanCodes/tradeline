"""Compatibility alias: the template workspace's product types as the old ``TAXONOMY`` dict.

Product types now live in the company's ``Workspace`` (``tradeline.core.workspace``); the
pipeline and validation take ``ws`` and read ``ws.product_types``. This module only mirrors
``workspace.TEMPLATE`` for code that still imports ``TAXONOMY`` or ``taxonomy_prompt``.
"""

from __future__ import annotations

from dataclasses import dataclass

from tradeline.core.workspace import TEMPLATE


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


TAXONOMY: dict[str, Category] = {
    t.key: Category(t.key, t.label, tuple(AttributeSpec(a.name, a.description, a.required) for a in t.attributes))
    for t in TEMPLATE.product_types
}


def taxonomy_prompt() -> str:
    """The template taxonomy as prompt text."""
    return TEMPLATE.taxonomy_prompt()
