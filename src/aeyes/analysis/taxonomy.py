from __future__ import annotations

from enum import StrEnum
from types import MappingProxyType
from typing import Final


TAXONOMY_ID: Final = "aeyes-content-detection"
TAXONOMY_VERSION: Final = "1.0.0"


class FindingCategory(StrEnum):
    """Top-level content categories defined by the AEyes taxonomy."""

    NUDITY = "nudity"
    SEXUAL_ACTIVITY = "sexual_activity"
    VIOLENCE = "violence"
    GORE = "gore"


class FindingSubcategory(StrEnum):
    """Specific labels supported beneath a top-level finding category."""

    FEMALE_BREAST = "female_breast"
    MALE_GENITALIA = "male_genitalia"
    FEMALE_GENITALIA = "female_genitalia"
    BUTTOCKS = "buttocks"
    PUBIC_HAIR = "pubic_hair"
    SAME_SEX_KISSING = "same_sex_kissing"


SUBCATEGORIES_BY_CATEGORY: Final = MappingProxyType(
    {
        FindingCategory.NUDITY: frozenset(
            {
                FindingSubcategory.FEMALE_BREAST,
                FindingSubcategory.MALE_GENITALIA,
                FindingSubcategory.FEMALE_GENITALIA,
                FindingSubcategory.BUTTOCKS,
                FindingSubcategory.PUBIC_HAIR,
            }
        ),
        FindingCategory.SEXUAL_ACTIVITY: frozenset(
            {
                FindingSubcategory.SAME_SEX_KISSING,
            }
        ),
        FindingCategory.VIOLENCE: frozenset(),
        FindingCategory.GORE: frozenset(),
    }
)


def normalize_category(value: FindingCategory | str) -> FindingCategory:
    """Return a validated category enum from an enum value or its string label."""
    try:
        return FindingCategory(value)
    except (TypeError, ValueError):
        raise ValueError(f"Unknown finding category: {value!r}") from None


def normalize_subcategory(
    category: FindingCategory,
    value: FindingSubcategory | str | None,
) -> FindingSubcategory | None:
    """Validate a subcategory and ensure it belongs to the supplied category."""
    if value is None:
        return None

    try:
        subcategory = FindingSubcategory(value)
    except (TypeError, ValueError):
        raise ValueError(f"Unknown finding subcategory: {value!r}") from None

    if subcategory not in SUBCATEGORIES_BY_CATEGORY[category]:
        raise ValueError(
            f"Finding subcategory {subcategory.value!r} is not valid "
            f"for category {category.value!r}."
        )

    return subcategory
