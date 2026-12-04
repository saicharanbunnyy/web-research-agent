"""Model providers: anything that turns (system, messages) into text."""
import itertools
import json
import os
import threading
import urllib.request
from dataclasses import dataclass


@dataclass
class Completion:
    text: str
    input_tokens: int = 0
    output_tokens: int = 0


class KeyRing:
    """Round-robin over several API keys (env SCOUT_API_KEYS=k1,k2,...), to spread rate limits."""
    def __init__(self, keys):
        self.keys, self._it, self._lock = [k for k in keys if k], None, threading.Lock()
        self._it = itertools.cycle(self.keys) if self.keys else None

    @classmethod
    def from_env(cls, *names):
        keys = [k.strip() for k in os.environ.get("SCOUT_API_KEYS", "").split(",")]
        keys += [os.environ.get(n, "") for n in names]
        return cls(keys)

    def next(self):
        with self._lock:
            return next(self._it) if self._it else None


class AnthropicLLM:
    def __init__(self, model=None, keys: KeyRing | None = None):
        import anthropic
        self.anthropic, self.model = anthropic, model or os.environ.get("SCOUT_MODEL", "claude-sonnet-5-5")
        self.keys = keys or KeyRing.from_env("ANTHROPIC_API_KEY")
        self.name = f"anthropic:{self.model}"

    def complete(self, system, messages) -> Completion:
        client = self.anthropic.Anthropic(api_key=self.keys.next())   # never printed or logged
        r = client.messages.create(model=self.model, max_tokens=2000, system=system, messages=messages)
        return Completion("".join(b.text for b in r.content if getattr(b, "type", "") == "text"),
                          r.usage.input_tokens, r.usage.output_tokens)


class OpenAICompatLLM:
    """OpenAI, Ollama (http://localhost:11434/v1), vLLM, LM Studio."""
    def __init__(self, model, base_url="http://localhost:11434/v1"):
        self.model, self.base_url, self.name = model, base_url.rstrip("/"), f"openai-compat:{model}"
        self.keys = KeyRing.from_env("OPENAI_API_KEY")

    def complete(self, system, messages) -> Completion:
        body = json.dumps({"model": self.model, "temperature": 0,
                           "messages": [{"role": "system", "content": system}, *messages]}).encode()
        key = self.keys.next()
        req = urllib.request.Request(f"{self.base_url}/chat/completions", body,
                                     {"Content-Type": "application/json", **({"Authorization": f"Bearer {key}"} if key else {})})
        with urllib.request.urlopen(req, timeout=180) as resp:
            data = json.load(resp)
        u = data.get("usage", {})
        return Completion(data["choices"][0]["message"]["content"], u.get("prompt_tokens", 0), u.get("completion_tokens", 0))


class ScriptedLLM:
    """Replays fixed replies (tests)."""
    name = "scripted"

    def __init__(self, replies):
        self.replies, self.calls, self._lock = list(replies), [], threading.Lock()

    def complete(self, system, messages) -> Completion:
        with self._lock:
            self.calls.append(list(messages))
            return Completion(self.replies.pop(0) if self.replies else '{"action": "finish", "notes": []}')


def make_llm(spec: str):
    kind, _, rest = spec.partition(":")
    if kind == "anthropic":
        return AnthropicLLM(rest or None)
    if kind in ("openai", "ollama"):
        model, _, url = rest.partition("@")
        return OpenAICompatLLM(model, url or ("http://localhost:11434/v1" if kind == "ollama" else "https://api.openai.com/v1"))
    raise ValueError("Unknown LLM. Use anthropic[:model], openai:<model>[@url] or ollama:<model>")
