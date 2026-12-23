from functools import lru_cache

from langchain_core.messages import SystemMessage, HumanMessage
from langchain_google_genai import ChatGoogleGenerativeAI

from app.config import settings


def _fix_kwargs(kwargs):
    # NeMo Guardrails sends `max_tokens`; Gemini's config calls it `max_output_tokens`.
    if 'max_tokens' in kwargs:
        kwargs['max_output_tokens'] = kwargs.pop('max_tokens')
    return kwargs


class GeminiChat(ChatGoogleGenerativeAI):
    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        return super()._generate(messages, stop=stop, run_manager=run_manager, **_fix_kwargs(kwargs))

    async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
        return await super()._agenerate(messages, stop=stop, run_manager=run_manager, **_fix_kwargs(kwargs))


@lru_cache(maxsize=1)
def chat_model():
    return GeminiChat(
        model=settings.gemini_chat_model,
        google_api_key=settings.google_api_key,
        temperature=0,
    )


def respond(system, question):
    output = chat_model().invoke(
        [SystemMessage(content=system), HumanMessage(content=question)]
    ).content
    if isinstance(output, str):
        return output
    if isinstance(output, list):
        return ' '.join(x.get('text', '') for x in output if isinstance(x, dict)).strip()
    return str(output)