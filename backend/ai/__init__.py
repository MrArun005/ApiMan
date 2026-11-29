"""AI for ApiMan, server side: one small interface over whatever model the user has (docs/ai.md).

    settings   providers, base URLs, the default model per task, the switches; kept in the home folder
    keys       API keys in the operating system's own store (Keychain, Credential Manager, Secret Service), or the
               environment; never in a file of ApiMan's, never sent back to the page, never logged
    outbound   every request to a provider: only to the provider's own address, no redirects, capped, with the
               user's proxy and CA settings, and the key scrubbed from anything that comes back
    providers  the wire formats: Anthropic Messages, OpenAI Responses, OpenAI Chat Completions (and everything
               compatible with it: Gemini, Azure, Ollama, LM Studio, OpenRouter, Groq, Mistral, vLLM, LiteLLM)
    chat       one chat turn as a stream of normalized events; masking before anything leaves; cancel
    routes     /api/ai/…

Imports go one way: http_handler -> ai.routes -> ai.chat -> ai.providers -> ai.outbound -> {netconfig, config,
masking}. State and its owners: settings.SETTINGS_FILE, keys.STORE, chat.CHATS.
"""
