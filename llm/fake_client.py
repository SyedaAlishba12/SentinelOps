"""A scripted LLM client for tests and offline demos (no network, no API key)."""

from __future__ import annotations

import json
from typing import Any

from llm.llm_client import BaseLLMClient


class FakeLLMClient(BaseLLMClient):
    """Returns scripted replies in order.

    script items: a dict or str (the reply), an Exception such as LLMProviderError
    (raised), or a callable(system, messages) returning one of those.
    Every request is recorded in .calls for assertions.
    """

    def __init__(self, script: list[Any], **kwargs: Any) -> None:
        kwargs.setdefault("sleep", lambda seconds: None)
        super().__init__(**kwargs)
        self.script = list(script)
        self.calls: list[dict] = []

    def _generate_text(self, system, messages):
        self.calls.append({"system": system, "messages": [dict(m) for m in messages]})
        if not self.script:
            raise AssertionError("FakeLLMClient script is exhausted")
        item = self.script.pop(0)
        if callable(item):
            item = item(system, messages)
        if isinstance(item, Exception):
            raise item
        text = item if isinstance(item, str) else json.dumps(item)
        return text, max(1, len(system) // 4), max(1, len(text) // 4)
