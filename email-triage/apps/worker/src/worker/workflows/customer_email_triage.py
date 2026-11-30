"""Разбор письма клиента: пересказ, категория, срочность и черновик ответа.

Workflow не отправляет письма и не подключает внешние сервисы: он только
анализирует текст и возвращает готовые поля. Если информации недостаточно,
в `missing_info` перечисляется, чего именно не хватает, а черновик ответа
просит клиента уточнить детали, не выдумывая фактов.
"""

from datetime import timedelta
from typing import Literal

from pydantic import BaseModel, Field

import mistralai.workflows as workflows
from mistralai.workflows.plugins.mistralai import (
    ChatCompletionRequest,
    SystemMessage,
    UserMessage,
    chat_parse_to_model,
    mistralai_chat_complete,
)

ANALYSIS_MODEL = "mistral-small-latest"
DRAFT_MODEL = "mistral-large-latest"

LANGUAGE_NAMES = {"ru": "русском", "en": "английском"}

CATEGORY_DESCRIPTIONS = """\
- problem — проблема: сбой, ошибка, продукт не работает или работает некорректно;
- question — вопрос: уточнение о возможностях, цене, сроках, порядке действий;
- refund — возврат: возврат средств, отмена заказа, возврат товара;
- other — другое: всё, что не подходит ни под одну категорию.\
"""

URGENCY_RULES = """\
Ставь "high" только если в письме описано хотя бы одно из:
- серьёзный сбой, блокирующий работу клиента;
- риск потери данных;
- полная невозможность пользоваться продуктом.
Во всех остальных случаях ставь "normal". Не завышай срочность.\
"""


class EmailTriageInput(BaseModel):
    email_text: str = Field(min_length=1, description="Текст письма клиента")
    company_or_product: str | None = Field(
        default=None,
        description="Название компании или продукта, если известно",
    )
    response_language: Literal["ru", "en"] = Field(
        default="ru",
        description="Язык ответа: ru — русский, en — английский",
    )


class SummaryResult(BaseModel):
    summary: str
    missing_info: list[str] = Field(
        default_factory=list,
        description="Чего не хватает в письме, чтобы ответить по существу",
    )


class CategoryResult(BaseModel):
    category: Literal["problem", "question", "refund", "other"]


class UrgencyResult(BaseModel):
    urgency: Literal["normal", "high"]


class EmailTriageOutput(BaseModel):
    summary: str
    category: Literal["problem", "question", "refund", "other"]
    urgency: Literal["normal", "high"]
    draft_reply: str
    missing_info: list[str] = []


@workflows.activity(start_to_close_timeout=timedelta(seconds=60))
async def summarize_email(params: EmailTriageInput) -> SummaryResult:
    """Шаг 1: краткий пересказ запроса и список недостающей информации."""
    product = params.company_or_product or "не указан"
    request = ChatCompletionRequest(
        model=ANALYSIS_MODEL,
        messages=[
            SystemMessage(content=(
                "Ты помощник службы поддержки. Кратко перескажи запрос клиента "
                "(2-4 предложения, без оценок и домыслов). Затем перечисли, каких "
                "конкретно данных не хватает, чтобы ответить по существу "
                "(номер заказа, версия, даты, скриншоты и т.п.). Если информации "
                "достаточно, верни пустой список. Не выдумывай факты."
            )),
            UserMessage(content=(
                f"Продукт или компания: {product}\n\nПисьмо клиента:\n{params.email_text}"
            )),
        ],
    )
    return await chat_parse_to_model(SummaryResult, request)


@workflows.activity(start_to_close_timeout=timedelta(seconds=60))
async def classify_category(params: EmailTriageInput) -> CategoryResult:
    """Шаг 2: категория запроса."""
    request = ChatCompletionRequest(
        model=ANALYSIS_MODEL,
        messages=[
            SystemMessage(content=(
                "Ты помощник службы поддержки. Определи категорию письма клиента "
                "по описанным правилам и верни только её.\n"
                f"{CATEGORY_DESCRIPTIONS}"
            )),
            UserMessage(content=(
                f"Продукт или компания: {params.company_or_product or 'не указан'}\n\n"
                f"Письмо клиента:\n{params.email_text}"
            )),
        ],
    )
    return await chat_parse_to_model(CategoryResult, request)


@workflows.activity(start_to_close_timeout=timedelta(seconds=60))
async def assess_urgency(params: EmailTriageInput) -> UrgencyResult:
    """Шаг 3: срочность."""
    request = ChatCompletionRequest(
        model=ANALYSIS_MODEL,
        messages=[
            SystemMessage(content=(
                "Ты помощник службы поддержки. Оцени срочность письма клиента.\n"
                f"{URGENCY_RULES}"
            )),
            UserMessage(content=f"Письмо клиента:\n{params.email_text}"),
        ],
    )
    return await chat_parse_to_model(UrgencyResult, request)


@workflows.activity(start_to_close_timeout=timedelta(seconds=90))
async def draft_reply(params: EmailTriageInput, analysis: EmailTriageOutput) -> str:
    """Шаг 4: вежливый черновик ответа на указанном языке."""
    missing = (
        "\n".join(f"- {item}" for item in analysis.missing_info)
        or "- (ничего, информации достаточно)"
    )
    language = LANGUAGE_NAMES[params.response_language]
    request = ChatCompletionRequest(
        model=DRAFT_MODEL,
        messages=[
            SystemMessage(content=(
                f"Ты сотрудник службы поддержки. Напиши вежливый черновик ответа "
                f"клиенту на {language} языке. Правила:\n"
                "- обращение и подпись без конкретных имён (например, «Здравствуйте!» "
                "и «С уважением, служба поддержки»);\n"
                "- опирайся только на факты из письма и указанный продукт; "
                "не выдумывай причины, сроки и решения;\n"
                "- если в missing_info перечислена недостающая информация, "
                "вежливо попроси клиента её уточнить;\n"
                "- если срочность высокая, признай критичность ситуации и назови "
                "письмо приоритетным;\n"
                "- верни только текст письма, без пояснений и markdown."
            )),
            UserMessage(content=(
                f"Продукт или компания: {params.company_or_product or 'не указан'}\n"
                f"Категория: {analysis.category}\n"
                f"Срочность: {analysis.urgency}\n"
                f"Недостающая информация:\n{missing}\n\n"
                f"Краткое содержание запроса: {analysis.summary}\n\n"
                f"Письмо клиента:\n{params.email_text}"
            )),
        ],
    )
    response = await mistralai_chat_complete(request)
    return response.choices[0].message.content or ""


@workflows.workflow.define(
    name="customer-email-triage",
)
class CustomerEmailTriageWorkflow:
    @workflows.workflow.entrypoint
    async def run(self, params: EmailTriageInput) -> EmailTriageOutput:
        summary = await summarize_email(params)
        category = await classify_category(params)
        urgency = await assess_urgency(params)
        analysis = EmailTriageOutput(
            summary=summary.summary,
            category=category.category,
            urgency=urgency.urgency,
            draft_reply="",
            missing_info=summary.missing_info,
        )
        analysis.draft_reply = await draft_reply(params, analysis)
        return analysis
