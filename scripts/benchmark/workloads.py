import random
from dataclasses import dataclass

from scripts.benchmark.config import BenchmarkConfig, BenchmarkScenario

_SYSTEM_PROMPT = "You are a concise support assistant for AegisGate."

_EXACT_PROMPTS: tuple[str, ...] = (
    "What are the standard support hours?",
    "How do I reset my workspace API key?",
    "What is the default request timeout?",
    "Where are audit logs stored?",
)

# Deterministic canonical FAQ answers so every cache hit/miss can be checked for correctness.
FAQ_ANSWERS: dict[str, str] = {
    "faq.support_hours": "Support is open Monday to Friday, 09:00-17:00 UTC.",
    "faq.password_reset": "Use the Account Settings -> Reset Password workflow.",
    "faq.refund_window": "Annual plans include a 30-day refund window.",
}

EXACT_ANSWERS: dict[str, str] = {
    "What are the standard support hours?": "Standard support hours are 09:00-17:00 UTC.",
    "How do I reset my workspace API key?": "Provision a new key via scripts/provision_key.py.",
    "What is the default request timeout?": "The default total request deadline is 12 seconds.",
    "Where are audit logs stored?": "Audit metrics are stored in PostgreSQL request_metrics.",
}

# Curated FAQ paraphrases vs negative/ambiguous/negated/number-changed controls (TEST_STRATEGY.md)
_FAQ_PARAPHRASES: tuple[tuple[str, str], ...] = (
    ("faq.support_hours", "What are your customer support hours?"),
    ("faq.support_hours", "What are the customer support hours?"),
    ("faq.support_hours", "Could you tell me your customer support hours?"),
    ("faq.password_reset", "How do I reset my account password?"),
    ("faq.password_reset", "How can I reset my account password?"),
    ("faq.refund_window", "What is the refund window for annual plans?"),
    ("faq.refund_window", "What is the refund policy window for annual plans?"),
)

_NEGATIVE_SEMANTIC_CASES: tuple[tuple[str, str], ...] = (
    ("negative_negation", "When is customer support NOT open?"),
    (
        "negative_number_change",
        "What is the refund window for 90-day enterprise plans?",
    ),
    (
        "negative_different_intent",
        "Delete my account and revoke all keys immediately.",
    ),
    ("negative_ambiguous", "How do I change the limit for order #48291?"),
)

_ALL_FAQ_ANSWER_VALUES: tuple[str, ...] = tuple(FAQ_ANSWERS.values())


@dataclass(frozen=True, slots=True)
class WorkloadRequest:
    """Deterministic OpenAI-shaped request generated for a benchmark step."""

    label: str
    case_kind: str
    cache_mode: str
    api_key: str
    payload: dict[str, object]
    headers: dict[str, str]
    is_negative_semantic_case: bool = False
    expected_intent: str | None = None
    expected_answer: str | None = None
    forbidden_answers: tuple[str, ...] = ()
    expect_cache_hit: bool | None = None


class WorkloadGenerator:
    """Seeded deterministic request generator aligned with CONTRACTS.md."""

    def __init__(self, config: BenchmarkConfig, *, worker_index: int = 0) -> None:
        self._config = config
        self._rng = random.Random(config.seed + worker_index * 10_007)
        self._counter = 0

    def next_request(self) -> WorkloadRequest:
        self._counter += 1
        scenario = self._config.scenario
        if scenario is BenchmarkScenario.CACHE_OFF:
            return self._build_cache_off()
        if scenario is BenchmarkScenario.L1_EXACT:
            return self._build_l1_exact()
        if scenario is BenchmarkScenario.L2_SEMANTIC:
            return self._build_l2_semantic()
        if scenario is BenchmarkScenario.CHAOS_FALLBACK:
            return self._build_chaos_fallback()
        if scenario is BenchmarkScenario.CONCURRENT_RATE_LIMIT:
            return self._build_rate_limit()
        return self._build_mixed()

    def _pick_key(self) -> str:
        keys = self._config.api_keys
        return keys[self._rng.randrange(len(keys))]

    def _make_request(
        self,
        *,
        label: str,
        case_kind: str,
        cache_mode: str,
        user_prompt: str,
        api_key: str | None = None,
        cache_scope: str | None = None,
        is_negative_semantic_case: bool = False,
        expected_intent: str | None = None,
        expected_answer: str | None = None,
        forbidden_answers: tuple[str, ...] = (),
        expect_cache_hit: bool | None = None,
    ) -> WorkloadRequest:
        key = self._pick_key() if api_key is None else api_key
        headers = {
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "X-Cache-Mode": cache_mode,
        }
        if cache_scope is not None:
            headers["X-Cache-Scope"] = cache_scope
        payload: dict[str, object] = {
            "model": self._config.logical_model,
            "messages": [
                {"role": "system", "content": _SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": self._config.temperature,
            "max_tokens": self._config.max_tokens,
            "stream": False,
        }
        return WorkloadRequest(
            label=label,
            case_kind=case_kind,
            cache_mode=cache_mode,
            api_key=key,
            payload=payload,
            headers=headers,
            is_negative_semantic_case=is_negative_semantic_case,
            expected_intent=expected_intent,
            expected_answer=expected_answer,
            forbidden_answers=forbidden_answers,
            expect_cache_hit=expect_cache_hit,
        )

    def _build_cache_off(self) -> WorkloadRequest:
        prompt = (
            f"Summarize status check #{self._counter} with seed {self._config.seed}."
        )
        return self._make_request(
            label="cache_off_unique",
            case_kind="baseline",
            cache_mode="off",
            user_prompt=prompt,
            expect_cache_hit=False,
        )

    def _build_l1_exact(self) -> WorkloadRequest:
        # 80% repeated canonical prompts, 20% unique misses
        if self._rng.random() < 0.80:
            prompt = self._rng.choice(_EXACT_PROMPTS)
            return self._make_request(
                label="l1_exact_repeat",
                case_kind="exact_positive",
                cache_mode="exact",
                user_prompt=prompt,
                expected_answer=EXACT_ANSWERS.get(prompt),
                expect_cache_hit=True,
            )
        prompt = f"Unique exact-cache miss query #{self._counter}."
        return self._make_request(
            label="l1_exact_miss",
            case_kind="exact_miss",
            cache_mode="exact",
            user_prompt=prompt,
            expect_cache_hit=False,
        )

    def _build_l2_semantic(self) -> WorkloadRequest:
        # 70% curated FAQ paraphrases, 30% negative/ambiguous/negated controls
        if self._rng.random() < 0.70:
            intent, prompt = self._rng.choice(_FAQ_PARAPHRASES)
            return self._make_request(
                label=f"l2_paraphrase:{intent}",
                case_kind="semantic_positive",
                cache_mode="semantic",
                user_prompt=prompt,
                expected_intent=intent,
                expected_answer=FAQ_ANSWERS[intent],
                expect_cache_hit=True,
            )
        neg_label, prompt = self._rng.choice(_NEGATIVE_SEMANTIC_CASES)
        return self._make_request(
            label=neg_label,
            case_kind="semantic_negative",
            cache_mode="semantic",
            user_prompt=prompt,
            is_negative_semantic_case=True,
            forbidden_answers=_ALL_FAQ_ANSWER_VALUES,
            expect_cache_hit=False,
        )

    def _build_chaos_fallback(self) -> WorkloadRequest:
        prompt = f"Chaos resilience probe #{self._counter} (seed={self._config.seed})."
        return self._make_request(
            label="chaos_fallback_probe",
            case_kind="chaos",
            cache_mode="off",
            user_prompt=prompt,
            expect_cache_hit=False,
        )

    def _build_rate_limit(self) -> WorkloadRequest:
        prompt = f"Concurrent rate-limit burst #{self._counter}."
        return self._make_request(
            label="concurrent_rate_burst",
            case_kind="rate_limit",
            cache_mode="off",
            user_prompt=prompt,
            expect_cache_hit=False,
        )

    def _build_mixed(self) -> WorkloadRequest:
        roll = self._rng.random()
        if roll < 0.30:
            return self._build_cache_off()
        if roll < 0.65:
            return self._build_l1_exact()
        return self._build_l2_semantic()
