"""The wire formats. module_for(provider) is the module that speaks to a configured provider."""
from . import anthropic, openai_chat, openai_responses

WIRES = {"anthropic": anthropic, "chat": openai_chat, "responses": openai_responses}


def module_for(provider):
    return WIRES[provider.get("wire") or provider["spec"]["wire"]]
