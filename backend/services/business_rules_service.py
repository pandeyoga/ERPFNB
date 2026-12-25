"""Public facade for business_rules_service.

The implementation has been split into the private `services._business_rules`
package to keep individual files under ~300 lines. All existing imports remain
identical — e.g.

    from services import business_rules_service as svc
    eff = await svc.resolve("petty_cash_policy", outlet_id=...)     # digabung per isian: toko → brand → Group → bawaan
"""
from services._business_rules import (  # noqa: F401
    # Constants
    SUPPORTED_RULE_TYPES,
    RULE_TYPE_LABELS,
    VALID_SCOPE_TYPES,
    DEFAULT_RULES,
    # Overlap detection
    detect_overlaps,
    # Read / list / timeline / resolve
    list_rules,
    list_rules_admin,
    get_rule,
    get_active_rule,
    ANOMALY_DEFAULTS,
    overview,
    resolve,
    get_timeline,
    # CRUD / lifecycle
    create_rule,
    update_rule,
    duplicate_rule,
    archive_rule,
    activate_rule,
    delete_rule,
    # Seeds
    seed_defaults,
)
