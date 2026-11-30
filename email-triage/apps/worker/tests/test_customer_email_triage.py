import asyncio
from datetime import timedelta
from types import SimpleNamespace

import pytest

import worker.workflows.customer_email_triage as triage_module
from mistralai.workflows.testing import create_test_worker
from worker.workflows.customer_email_triage import (
    CategoryResult,
    CustomerEmailTriageWorkflow,
    EmailTriageInput,
    SummaryResult,
    UrgencyResult,
)

EXECUTION_TIMEOUT = timedelta(seconds=10)

EMAIL = (
    "Добрый день! С утра пятницы наш дашборд в Acme Analytics не открывается — "
    "приложение выдаёт ошибку 500, работать невозможно. Боимся, что часть "
    "отчётов за прошлую неделю пропала. Заказ №12345."
)

PARSED_RESULTS = {
    SummaryResult: SummaryResult(
        summary="Клиент сообщает, что дашборд Acme Analytics недоступен с пятницы.",
        missing_info=["скриншот ошибки"],
    ),
    CategoryResult: CategoryResult(category="problem"),
    UrgencyResult: UrgencyResult(urgency="high"),
}


def _fake_response(text: str) -> SimpleNamespace:
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=text))]
    )


@pytest.fixture
def mock_llm(monkeypatch):
    calls: list[tuple[str, object]] = []

    async def fake_chat_complete(request):
        calls.append(("complete", request))
        return _fake_response("Здравствуйте! Спасибо за обращение.")

    async def fake_parse_to_model(model_class, request):
        calls.append(("parse", request))
        return PARSED_RESULTS[model_class]

    monkeypatch.setattr(triage_module, "mistralai_chat_complete", fake_chat_complete)
    monkeypatch.setattr(triage_module, "chat_parse_to_model", fake_parse_to_model)
    return calls


def _input() -> EmailTriageInput:
    return EmailTriageInput(
        email_text=EMAIL,
        company_or_product="Acme Analytics",
        response_language="ru",
    )


async def test_triage_returns_separate_fields(temporal_env, mock_llm):
    async with create_test_worker(
        temporal_env,
        workflows=[CustomerEmailTriageWorkflow],
        activities=[
            triage_module.summarize_email,
            triage_module.classify_category,
            triage_module.assess_urgency,
            triage_module.draft_reply,
        ],
    ):
        handle = await temporal_env.client.start_workflow(
            "customer-email-triage",
            _input().model_dump(),
            id="test-email-triage",
            task_queue="test-task-queue",
            execution_timeout=EXECUTION_TIMEOUT,
        )
        result = await asyncio.wait_for(handle.result(), timeout=15)

    assert result["summary"] == (
        "Клиент сообщает, что дашборд Acme Analytics недоступен с пятницы."
    )
    assert result["category"] == "problem"
    assert result["urgency"] == "high"
    assert result["draft_reply"].startswith("Здравствуйте!")
    assert result["missing_info"] == ["скриншот ошибки"]


async def test_triage_passes_context_to_draft(temporal_env, mock_llm):
    async with create_test_worker(
        temporal_env,
        workflows=[CustomerEmailTriageWorkflow],
        activities=[
            triage_module.summarize_email,
            triage_module.classify_category,
            triage_module.assess_urgency,
            triage_module.draft_reply,
        ],
    ):
        handle = await temporal_env.client.start_workflow(
            "customer-email-triage",
            _input().model_dump(),
            id="test-email-triage-context",
            task_queue="test-task-queue",
            execution_timeout=EXECUTION_TIMEOUT,
        )
        await asyncio.wait_for(handle.result(), timeout=15)

    kinds = [kind for kind, _ in mock_llm]
    assert kinds == ["parse", "parse", "parse", "complete"]
    draft_request = mock_llm[-1][1]
    system_prompt = draft_request.messages[0].content
    user_prompt = draft_request.messages[1].content
    assert "русском" in system_prompt
    assert "Срочность: high" in user_prompt
    assert "скриншот ошибки" in user_prompt
