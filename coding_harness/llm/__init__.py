from .openai_compat import ArkClient, OpenAICompatClient
from .fake import FakeLLM

__all__ = ["OpenAICompatClient", "ArkClient", "FakeLLM", "build_llm"]


def build_llm(settings):
    if settings.llm_impl == "fake":
        from .offline_script import offline_script_handler
        return FakeLLM(handler=offline_script_handler)
    return OpenAICompatClient(settings)