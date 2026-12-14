from dataclasses import replace
from uuid import UUID

import pytest

from app.cache import CacheDecision, CacheMode, CachePolicy, canonical_request_hash
from app.providers.base import ProviderMessage, ProviderRequest
from app.security.auth import TenantContext

TENANT = TenantContext(UUID(int=1), UUID(int=2), "2", frozenset({"faq"}))
REQUEST = ProviderRequest(
    "faq",
    (
        ProviderMessage("system", "Answer the approved FAQ."),
        ProviderMessage("user", "When do you open?"),
    ),
    0,
    32,
    "request",
)


def test_exact_is_opt_in_and_requires_tenant_approval_and_determinism() -> None:
    policy = CachePolicy(
        version="v1",
        exact_allowlist={TENANT.tenant_id: {canonical_request_hash(REQUEST)}},
    )
    assert policy.evaluate(TENANT, REQUEST) == CacheDecision()
    assert policy.evaluate(TENANT, REQUEST, mode=CacheMode.EXACT).exact_allowed
    for tenant, request in (
        (replace(TENANT, tenant_id=UUID(int=3)), REQUEST),
        (replace(TENANT, allowed_models=frozenset()), REQUEST),
        (TENANT, replace(REQUEST, temperature=0.5)),
        (TENANT, replace(REQUEST, max_tokens=33)),
    ):
        assert policy.evaluate(tenant, request, mode=CacheMode.EXACT) == CacheDecision()


def test_approved_faq_maps_only_listed_single_turn_paraphrases() -> None:
    paraphrase = replace(
        REQUEST,
        messages=(
            REQUEST.messages[0],
            ProviderMessage("user", "What time do you open?"),
        ),
    )
    unrelated = replace(
        REQUEST,
        messages=(
            REQUEST.messages[0],
            ProviderMessage("user", "Do you not open until 10?"),
        ),
    )
    multi_turn = replace(
        REQUEST,
        messages=REQUEST.messages
        + (
            ProviderMessage("assistant", "Nine"),
            ProviderMessage("user", "And in summer?"),
        ),
    )
    policy = CachePolicy(
        version="v1",
        faq_allowlist={
            TENANT.tenant_id: {
                canonical_request_hash(request): "hours"
                for request in (REQUEST, paraphrase, multi_turn)
            }
        },
    )

    for request in (REQUEST, paraphrase):
        assert policy.evaluate(TENANT, request, mode=CacheMode.SEMANTIC) == (
            CacheDecision(exact_allowed=True, approved_intent="hours")
        )
    for request in (unrelated, multi_turn, replace(REQUEST, max_tokens=33)):
        assert (
            policy.evaluate(TENANT, request, mode=CacheMode.SEMANTIC) == CacheDecision()
        )
    assert (
        policy.evaluate(
            replace(TENANT, tenant_id=UUID(int=4)), REQUEST, mode=CacheMode.SEMANTIC
        )
        == CacheDecision()
    )


def test_policy_copies_configuration_and_bounds_faq_paraphrases() -> None:
    approvals = {canonical_request_hash(REQUEST): "hours"}
    policy = CachePolicy(version="v1", faq_allowlist={TENANT.tenant_id: approvals})
    approvals.clear()
    assert (
        policy.evaluate(TENANT, REQUEST, mode=CacheMode.SEMANTIC).approved_intent
        == "hours"
    )

    with pytest.raises(ValueError, match="paraphrases"):
        CachePolicy(
            version="v1",
            faq_allowlist={TENANT.tenant_id: {str(i): "hours" for i in range(33)}},
        )
