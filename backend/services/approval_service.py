"""Public facade for the approval engine.

The implementation has been split into the private `services._approval`
package to keep individual files under 500 lines. All existing imports
remain identical — e.g.

    from services import approval_service
    await approval_service.approve(...)

still works exactly the same.

Note: This file MUST stay a thin re-export of the API contract; any logic
should live in services/_approval/*.
"""
from services._approval import (  # noqa: F401
    # constants
    ENTITY_COLLECTIONS,
    ENTITY_STATUS_FIELD,
    ENTITY_LABELS,
    ENTITY_LINK_BUILDERS,
    DEFAULT_WORKFLOWS,
    # delegations
    create_delegation,
    list_delegations,
    revoke_delegation,
    # workflow
    get_workflow,
    list_workflows,
    create_workflow,
    update_workflow,
    delete_workflow,
    seed_defaults,
    # evaluator
    compute_amount,
    evaluate,
    # permissions (G3: gerbang route approve/reject)
    may_approve_type,
    require_approver,
    require_reader_or_approver,
    # SoD dokumen keuangan (P2-5 / L-42): pembuat ≠ penyetuju/pemosting, kecuali izin eksplisit finance.sod.override
    SOD_OVERRIDE_PERM,
    FINANCE_SOD_TYPES,
    enforce_sod,
    load_actor,
    log_sod_override,
    # notifications
    notify_pending_approvers,
    notify_creator,
    _resolve_eligible_approvers,  # used by routers/approvals (eligible approver list)
    # runtime
    approve,
    reject,
    # escalation
    check_and_escalate,
    # queue — angka resmi "menunggu persetujuan" (Pusat Persetujuan, Beranda, Briefing, Digest, jadwal laporan)
    ENTITY_QUERY_PROFILES,
    NO_NOMINAL_TYPES,
    SELF_SERVICE_TYPES,
    QUEUE_ENTITY_LABELS,
    attach_funds,
    build_queue,
    counts_of,
    attach_viewer,
    decide,
    with_viewer,
    default_required_perms,
    document_amount,
    holds_required,
    legacy_amount,
    pending_count,
    pending_counts,
    scope_fields,
)
