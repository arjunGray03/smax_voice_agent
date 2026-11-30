"""
Shared helpers for OpenAI Realtime handlers (both Pipecat and custom).

Contains language mapping dicts, the language-aware prompt builder, and the
inactivity-monitor constants. Both `realtime_handler.py` (Pipecat path) and
`realtime_custom_handler.py` (custom path) import from here so they stay in
sync.
"""

INACTIVITY_TIMEOUT_SECS = 30
MAX_FOLLOWUPS = 2
FOLLOWUP_PROMPTS = [
    "Are you still there? Is there anything I can help you with?",
    "I haven't heard from you. If you have no further questions, I'll end the call now. Goodbye!",
]

# BCP-47 → human-readable language name (used in the system prompt's language note).
LANG_NAMES: dict[str, str] = {
    "en-IN": "English", "en-US": "English", "en-GB": "English",
    "hi-IN": "Hindi", "te-IN": "Telugu", "ta-IN": "Tamil",
    "kn-IN": "Kannada", "ml-IN": "Malayalam", "mr-IN": "Marathi",
    "bn-IN": "Bengali", "gu-IN": "Gujarati", "pa-IN": "Punjabi",
    "as-IN": "Assamese", "or-IN": "Odia",
}

# BCP-47 → ISO 639-1 (used in OpenAI Realtime input_audio_transcription.language).
LANG_ISO: dict[str, str] = {
    "en-IN": "en", "en-US": "en", "en-GB": "en",
    "hi-IN": "hi", "te-IN": "te", "ta-IN": "ta",
    "kn-IN": "kn", "ml-IN": "ml", "mr-IN": "mr",
    "bn-IN": "bn", "gu-IN": "gu", "pa-IN": "pa",
    "as-IN": "as", "or-IN": "or",
}


def build_realtime_prompt(base_prompt: str, language: str) -> str:
    """Append a language instruction to the prompt.

    The OpenAI Realtime API has no language parameter — language is
    controlled entirely via the system instructions. Without an explicit
    instruction the model may randomly respond in another language.
    """
    lang_name = LANG_NAMES.get(language) if language else None
    if lang_name:
        note = (
            f"IMPORTANT: You MUST respond ONLY in {lang_name}. "
            f"Do not use any other language. "
            f"Even if the user speaks in a different language, always reply in {lang_name}."
        )
    else:
        note = (
            "IMPORTANT: Begin the conversation in English. "
            "As soon as you detect the user speaking in a different language, "
            "switch to that language and continue in it for the rest of the call. "
            "Always match the language the user is currently speaking."
        )
    return f"{base_prompt.rstrip()}\n\n{note}"
