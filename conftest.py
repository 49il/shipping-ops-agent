"""Fixture bersama: setiap tes memakai database, log, dan konfigurasi sendiri; LLM selalu mock/skrip (tanpa jaringan)."""
import json

import pytest

from app import config
from app.agent.llm import CascadeLLM, MockClient
from app.agent.loop import Agent
from app.db import seed


@pytest.fixture(autouse=True)
def isolated_env(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(config, "LOG_PATH", tmp_path / "events.jsonl")
    monkeypatch.setattr(config, "OPERATOR_KEY", "kunci-tes")
    monkeypatch.setattr(config, "N8N_WEBHOOK_URL", "")
    monkeypatch.setattr(config, "USE_LLM_JUDGE", False)
    monkeypatch.setattr(config, "LLM_PROVIDERS", ["mock"])
    seed.seed_database()


@pytest.fixture
def agent() -> Agent:
    return Agent(llm=CascadeLLM([MockClient()]))


class ScriptedLLM:
    """LLM palsu: mengembalikan respons berurutan (atau melempar bila elemennya Exception)."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = 0

    def chat(self, messages, tools=None):
        item = self.responses[min(self.calls, len(self.responses) - 1)]
        self.calls += 1
        if isinstance(item, Exception):
            raise item
        return item


class SpyLLM:
    """Bungkus mock dan rekam semua pesan yang 'dilihat' model (untuk memastikan PII tidak bocor ke LLM)."""

    def __init__(self):
        self.inner = CascadeLLM([MockClient()])
        self.seen: list[str] = []

    def chat(self, messages, tools=None):
        self.seen.append(json.dumps(messages, ensure_ascii=False))
        return self.inner.chat(messages, tools)


@pytest.fixture
def scripted():
    return ScriptedLLM


@pytest.fixture
def spy():
    return SpyLLM()
