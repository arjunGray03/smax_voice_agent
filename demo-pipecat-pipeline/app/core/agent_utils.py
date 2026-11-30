"""
Shared agent prompt helpers used by pipecat_handler and realtime_handler.
"""
import re


def apply_dynamic_vars(prompt: str, agent: dict, custom_params: dict) -> str:
    """Replace {{name}} tokens in prompt.

    Priority: customParameters from Twilio call > agent.dynamic_variables defaults.
    Unknown tokens are left as-is.
    """
    var_map = {
        v["name"]: v.get("default", "")
        for v in (agent.get("dynamic_variables") or [])
        if v.get("name")
    }
    # Call-time overrides win
    for k, v in custom_params.items():
        if v:
            var_map[k] = v

    def _replace(match: re.Match) -> str:
        return var_map.get(match.group(1), match.group(0))

    return re.sub(r"\{\{(\w+)\}\}", _replace, prompt)


def build_pronunciation_note(rules: list[dict]) -> str:
    """Return a system-prompt paragraph for pronunciation rules, or empty string."""
    if not rules:
        return ""
    lines = [
        f'- Say "{r["word"]}" as "{r["replacement"]}"'
        for r in rules
        if r.get("word") and r.get("replacement")
    ]
    if not lines:
        return ""
    return "Pronunciation guide (follow exactly when speaking these words):\n" + "\n".join(lines)
