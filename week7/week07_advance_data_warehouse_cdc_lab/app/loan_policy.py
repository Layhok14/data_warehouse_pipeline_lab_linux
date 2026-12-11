"""Lending control policy: lifecycle, segregation of duties and retention.

Pure rules with no database access. See docs/SOP-LOAN-PROCESSING.md.
"""

import os
from decimal import Decimal

# Applications above this amount need two different approvers.
DUAL_APPROVAL_THRESHOLD = Decimal(os.getenv("DUAL_APPROVAL_THRESHOLD", "50000"))

# Rejected, cancelled and disbursed applications are final.
TRANSITIONS = {
    "PENDING": ("APPROVED", "REJECTED", "CANCELLED"),
    "APPROVED": ("DISBURSED", "CANCELLED"),
    "REJECTED": (),
    "CANCELLED": (),
    "DISBURSED": (),
}

# Who may perform each action: built-in roles, or a role holding the permission.
AUTHORITY = {
    "APPROVED": (("ADMIN",), ("loans", "approve")),
    "REJECTED": (("ADMIN",), ("loans", "approve")),
    "DISBURSED": (("ADMIN",), ("loans", "disburse")),
    "CANCELLED": (("ADMIN", "LOAN_OFFICER"), ("loans", "edit")),
}

REASON_CODES = {
    "REJECTED": {
        "INSUFFICIENT_INCOME": "Insufficient income or repayment capacity",
        "CREDIT_HISTORY": "Adverse credit history",
        "INCOMPLETE_DOCUMENTS": "Incomplete or unverifiable documents",
        "POLICY_EXCEPTION": "Outside lending policy",
        "SUSPECTED_FRAUD": "Suspected fraud or misrepresentation",
        "OTHER": "Other (explain in the comment)",
    },
    "CANCELLED": {
        "CUSTOMER_WITHDREW": "Customer withdrew the application",
        "DUPLICATE": "Duplicate application",
        "ENTRY_ERROR": "Entered in error",
        "OFFER_EXPIRED": "Offer expired or not accepted",
        "OTHER": "Other (explain in the comment)",
    },
}

# Built-in business roles, seeded with fixed permissions.
BUSINESS_ROLES = {
    "CREDIT_MANAGER": (
        "Credit Manager",
        "Independent credit decision",
        {"loans": ["view", "approve"], "products": ["view"], "analytics": ["view"]},
    ),
    "LOAN_OPERATIONS": (
        "Loan Operations",
        "Disbursement of approved loans",
        {"loans": ["view", "disburse"], "products": ["view"]},
    ),
}

# Roles that work with customers directly; everyone else sees masked phones.
PHONE_VISIBLE_ROLES = {"SUPERADMIN", "ADMIN", "LOAN_OFFICER", "CREDIT_MANAGER", "LOAN_OPERATIONS"}


def mask_phone(phone: str) -> str:
    phone = str(phone or "")
    return "•" * max(len(phone) - 3, 3) + phone[-3:]


def approvals_required(amount) -> int:
    return 2 if Decimal(amount) > DUAL_APPROVAL_THRESHOLD else 1


def current_approvals(events):
    """First approvals still valid: an amendment voids earlier ones."""
    valid = []
    for event in events:
        if event["event_type"] == "EDITED":
            valid = []
        elif event["event_type"] == "FIRST_APPROVAL":
            valid.append(event)
    return valid


def _same_person(event, user) -> bool:
    if event["actor_user_id"] is not None:
        return int(event["actor_user_id"]) == int(user["user_id"])
    return event["actor_username"] == user["username"]


def blocked_reason(new_status, loan, events, user, change_pending=False):
    """Why this user may not perform the action, or None when allowed.

    Person-level checks apply to everyone, including SUPERADMIN.
    """
    if new_status not in TRANSITIONS.get(loan["loan_status"], ()):
        return f"An application that is {loan['loan_status']} cannot become {new_status}."
    if change_pending:
        return "An amendment or deletion request is awaiting approval. Resolve it first."
    if new_status in ("APPROVED", "REJECTED"):
        if any(e["event_type"] in ("CREATED", "EDITED") and _same_person(e, user) for e in events):
            return "You created or amended this application. A different person must decide."
    if new_status == "APPROVED":
        if any(_same_person(e, user) for e in current_approvals(events)):
            return "You gave the first approval. A second person must complete it."
    if new_status == "DISBURSED":
        if any(
            (e["event_type"] == "FIRST_APPROVAL" or e["new_status"] == "APPROVED") and _same_person(e, user)
            for e in events
        ):
            return "You approved this application. A different person must disburse it."
    return None


def edit_blocked_reason(loan):
    if loan["loan_status"] != "PENDING":
        return "Only a pending application can be amended. Decided records are locked."
    return None


def delete_blocked_reason(loan, events):
    """Decided credit records are retained."""
    if loan["loan_status"] not in ("PENDING", "CANCELLED"):
        return f"{loan['loan_status'].title()} applications must be retained and cannot be deleted."
    if any(e["event_type"] == "FIRST_APPROVAL" or e["new_status"] in ("APPROVED", "REJECTED") for e in events):
        return "A credit decision was recorded. Cancel the application instead of deleting it."
    return None
