"""Lending controls: lifecycle and separation of duties (app/loan_policy.py)."""

from decimal import Decimal

import loan_policy as policy

MAKER = {"user_id": 1, "username": "maker"}
CHECKER = {"user_id": 2, "username": "checker"}
OPERATOR = {"user_id": 3, "username": "operator"}


def event(kind, actor, new_status=None):
    return {
        "event_type": kind,
        "actor_user_id": actor["user_id"],
        "actor_username": actor["username"],
        "new_status": new_status,
    }


def loan(status="PENDING", amount="1000"):
    return {"loan_status": status, "loan_amount": Decimal(amount)}


def test_maker_cannot_approve_own_application():
    events = [event("CREATED", MAKER, "PENDING")]
    assert policy.blocked_reason("APPROVED", loan(), events, MAKER)
    assert policy.blocked_reason("APPROVED", loan(), events, CHECKER) is None


def test_approver_cannot_disburse():
    events = [event("CREATED", MAKER, "PENDING"), event("STATUS_CHANGE", CHECKER, "APPROVED")]
    assert policy.blocked_reason("DISBURSED", loan("APPROVED"), events, CHECKER)
    assert policy.blocked_reason("DISBURSED", loan("APPROVED"), events, OPERATOR) is None


def test_final_states_cannot_change():
    for status in ("REJECTED", "CANCELLED", "DISBURSED"):
        assert policy.blocked_reason("APPROVED", loan(status), [], CHECKER)


def test_pending_change_request_blocks_decisions():
    assert policy.blocked_reason("APPROVED", loan(), [], CHECKER, change_pending=True)


def test_dual_approval_threshold():
    assert policy.approvals_required(policy.DUAL_APPROVAL_THRESHOLD) == 1
    assert policy.approvals_required(policy.DUAL_APPROVAL_THRESHOLD + 1) == 2


def test_first_approver_cannot_give_second_approval():
    events = [event("CREATED", MAKER), event("FIRST_APPROVAL", CHECKER)]
    assert policy.blocked_reason("APPROVED", loan(amount="900000"), events, CHECKER)
    assert policy.blocked_reason("APPROVED", loan(amount="900000"), events, OPERATOR) is None


def test_amendment_voids_earlier_approvals():
    events = [event("FIRST_APPROVAL", CHECKER), event("EDITED", MAKER)]
    assert policy.current_approvals(events) == []


def test_decided_applications_are_retained():
    assert policy.delete_blocked_reason(loan("APPROVED"), [])
    assert policy.delete_blocked_reason(loan(), [event("FIRST_APPROVAL", CHECKER)])
    assert policy.delete_blocked_reason(loan("CANCELLED"), []) is None
    assert policy.edit_blocked_reason(loan("APPROVED"))


def test_phone_masking():
    assert policy.mask_phone("012345678") == "••••••678"
    assert policy.mask_phone("") == "•••"
