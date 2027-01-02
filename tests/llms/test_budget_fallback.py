"""Budget fallback tracking, cooldown expiry, and structured budget detection."""

from __future__ import annotations

import httpx
import pytest

from omnigent.llms.budget_fallback import (
    BudgetExhaustedNotice,
    ModelBudgetFallback,
    ModelSwitch,
    gateway_error_from_body,
    is_budget_exhausted_llm_error,
    is_gateway_budget_denial,
)
from omnigent.llms.errors import LLMErrorDetail, PermanentLLMError, RetryableLLMError


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class TestModelBudgetFallback:
    def test_next_model_follows_chain_order_and_skips_spent_models(self) -> None:
        fallback = ModelBudgetFallback("primary", ("second", "third"))

        assert fallback.next_model() == ModelSwitch(model="primary")
        fallback.mark_exhausted("primary")
        assert fallback.next_model() == ModelSwitch(model="second")

    def test_attempted_models_are_not_offered_again_in_the_same_call(self) -> None:
        fallback = ModelBudgetFallback("primary", ("second", "third"))

        assert fallback.next_model({"primary"}) == ModelSwitch(model="second")
        assert fallback.next_model({"primary", "second"}) == ModelSwitch(model="third")
        assert fallback.next_model({"primary", "second", "third"}) is None

    def test_dedupes_a_fallback_that_repeats_the_primary(self) -> None:
        fallback = ModelBudgetFallback("primary", ("primary", "backup"))

        assert fallback.chain == ("primary", "backup")

    def test_unknown_model_is_a_caller_bug(self) -> None:
        fallback = ModelBudgetFallback("primary", ("backup",))

        with pytest.raises(ValueError, match="not in this model chain"):
            fallback.mark_exhausted("elsewhere")

    def test_rejects_an_empty_primary(self) -> None:
        with pytest.raises(ValueError, match="primary_model"):
            ModelBudgetFallback("", ())

    def test_rejects_a_negative_cooldown(self) -> None:
        with pytest.raises(ValueError, match="cooldown_seconds"):
            ModelBudgetFallback("primary", (), cooldown_seconds=-1)

    def test_all_spent_returns_the_notice_once_until_a_model_recovers(self) -> None:
        clock = _Clock()
        fallback = ModelBudgetFallback("primary", ("backup",), cooldown_seconds=300, clock=clock)
        fallback.mark_exhausted("primary")
        fallback.mark_exhausted("backup")

        notice = fallback.next_model()
        assert isinstance(notice, BudgetExhaustedNotice)
        assert notice.exhausted_models == ("primary", "backup")
        assert fallback.next_model() is None
        assert fallback.next_model() is None

    def test_notice_copy_offers_a_switch_or_asks_whoever_manages_the_budget(self) -> None:
        fallback = ModelBudgetFallback("primary", ())
        fallback.mark_exhausted("primary")

        notice = fallback.next_model()

        assert isinstance(notice, BudgetExhaustedNotice)
        assert "Switch models, or ask whoever manages the budget to raise it." in notice.message
        assert "admin" not in notice.message.lower()

    def test_spent_model_becomes_usable_again_after_cooldown(self) -> None:
        clock = _Clock()
        fallback = ModelBudgetFallback("primary", ("backup",), cooldown_seconds=300, clock=clock)
        fallback.mark_exhausted("primary")

        clock.now += 299
        assert fallback.next_model() == ModelSwitch(model="backup")
        clock.now += 1
        assert fallback.next_model() == ModelSwitch(model="primary")

    def test_notice_is_issued_again_for_a_new_exhaustion_after_recovery(self) -> None:
        clock = _Clock()
        fallback = ModelBudgetFallback("only", (), cooldown_seconds=60, clock=clock)
        fallback.mark_exhausted("only")
        assert isinstance(fallback.next_model(), BudgetExhaustedNotice)

        clock.now += 60
        assert fallback.next_model() == ModelSwitch(model="only")
        fallback.mark_exhausted("only")
        assert isinstance(fallback.next_model(), BudgetExhaustedNotice)


def _llm_403(body: str, *, status: int = 403) -> PermanentLLMError:
    return PermanentLLMError(
        f"LLM returned HTTP {status}",
        code=str(status),
        detail=LLMErrorDetail(status_code=status, response_body=body),
    )


class TestBudgetDetection:
    _REFUSAL = (
        '{"error_code":"PERMISSION_DENIED","message":'
        '"Budget \\"example-budget\\" (00000000-0000-0000-0000-000000000001) '
        'has reached its limit of $100."}'
    )
    _ZERO_RATE_LIMIT = (
        '{"error_code":"PERMISSION_DENIED",'
        '"message":"rate limit is set to 0 for user test@example.com"}'
    )

    @pytest.mark.parametrize("body", [_REFUSAL, _ZERO_RATE_LIMIT])
    def test_structured_gateway_403_budget_denial_matches(self, body: str) -> None:
        assert is_budget_exhausted_llm_error(_llm_403(body))

    def test_nested_error_envelope_is_read(self) -> None:
        body = {
            "error": {"code": "PERMISSION_DENIED", "message": 'Budget "b" has reached its limit'}
        }
        error = gateway_error_from_body(403, body)

        assert error is not None
        assert is_gateway_budget_denial(error)

    @pytest.mark.parametrize(
        "body",
        [
            # Bare prose, even the gateway's own wording, is not a structured rejection.
            'Budget "example-budget" has reached its limit of $100.',
            # Another PERMISSION_DENIED whose message merely mentions a budget and a limit.
            '{"error_code":"PERMISSION_DENIED","message":'
            '"IP not on the access list. See the budget limit docs."}',
            # A budget-worded message under an unrelated code.
            '{"error_code":"INVALID_PARAMETER_VALUE","message":'
            '"Budget \\"b\\" has reached its limit of $1."}',
        ],
    )
    def test_unrelated_403_payloads_do_not_match(self, body: str) -> None:
        assert not is_budget_exhausted_llm_error(_llm_403(body))

    @pytest.mark.parametrize("status", [429, 500])
    def test_budget_body_with_another_status_does_not_match(self, status: int) -> None:
        assert not is_budget_exhausted_llm_error(_llm_403(self._REFUSAL, status=status))

    def test_retryable_llm_error_with_budget_body_matches(self) -> None:
        exc = RetryableLLMError(
            "LLM returned HTTP 403",
            code="403",
            detail=LLMErrorDetail(status_code=403, response_body=self._REFUSAL),
        )

        assert is_budget_exhausted_llm_error(exc)

    def test_llm_error_without_a_body_does_not_match(self) -> None:
        exc = PermanentLLMError(self._REFUSAL, code="403", detail=LLMErrorDetail(status_code=403))

        assert not is_budget_exhausted_llm_error(exc)

    def test_httpx_403_with_budget_body_matches(self) -> None:
        request = httpx.Request("POST", "https://gateway.example/responses")
        response = httpx.Response(403, request=request, content=self._REFUSAL.encode())
        exc = httpx.HTTPStatusError("403", request=request, response=response)

        assert is_budget_exhausted_llm_error(exc)

    def test_non_llm_exception_with_budget_wording_does_not_match(self) -> None:
        assert not is_budget_exhausted_llm_error(RuntimeError(self._REFUSAL))
