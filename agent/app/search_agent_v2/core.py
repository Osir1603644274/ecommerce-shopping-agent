"""Compatibility exports. Rules live in focused modules; no duplicated implementations."""

from .language import (
    norm, _NUMBER, _CAPACITY, _CAPACITY_PHRASE
)

from .contracts import (
    Strict, Budget, Brand, Compatibility, Constraints, Change, Delta, Decision
)

from .budget import (
    _price_text, _committed_price_text, quoted_amounts, explicit_budget_bounds, approximate_budget, validate_budget_change
)

from .product_rules import (
    CATALOG_TYPES, _volumes_ml, filter_product
)

from .ranking import (
    fuse, minmax, final_rank
)

from .evidence import (
    validate_citations, simulated_price
)

from .requirements import (
    fresh_state, reference_ordinals, explicit_replacement, _initial_constraints, keep_capacity, _SHOPPING_INTRO, _keep_product_description, _accessory_brand, _NEW_REQUEST, _USED_REQUEST, _CONDITION_RESET, _GAMING_REQUEST, _EXPLICIT_PHONE_BRAND, _BROAD_CATEGORIES, _FILTER_RELEASE, ground_delta, apply_delta
)
