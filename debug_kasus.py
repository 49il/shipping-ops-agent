"""Lihat apa yang sebenarnya terjadi pada kasus tertentu dengan LLM sungguhan.

Contoh: python debug_kasus.py F02 F05 F07
Mencetak: pesan, status, tool yang dipanggil, jawaban mentah model, angka yang dianggap tidak berdasar,
dan penyebab bila semua provider gagal (kode HTTP). Tidak mencetak API key.
"""
import sys
import time
from pathlib import Path

import yaml

from eval import run_eval
from app import config

ids = set(sys.argv[1:])
if not ids:
    sys.exit("Pakai: python debug_kasus.py F02 F05 ...")

run_eval._setup(True)
cases = yaml.safe_load((Path("eval") / "cases.yaml").read_text(encoding="utf-8"))

from app.agent import llm as llm_mod
from app.agent import loop
from app.guardrails import grounding

_orig_chat = llm_mod.CascadeLLM.chat
def chat(self, messages, tools=None):
    try:
        return _orig_chat(self, messages, tools)
    except llm_mod.LLMError as e:
        print("   [LLM GAGAL]", e)
        raise
llm_mod.CascadeLLM.chat = chat

_orig_check = grounding.check
def check(answer, evidence):
    r = _orig_check(answer, evidence)
    print("   [JAWABAN MENTAH MODEL]", repr(answer[:600]))
    if not r.grounded:
        print("   [ANGKA TANPA DUKUNGAN]", r.ungrounded)
        print("   [ANGKA DI BUKTI]", sorted(set().union(*(grounding.extract_numbers(x) for x in evidence)))[:40])
    return r
loop.grounding.check = check

agent = loop.Agent()
for c in cases["agent_cases"]:
    if c["id"] not in ids:
        continue
    print(f"\n=== {c['id']} ({c['customer']}): {c['message'][:90]}")
    res = agent.run(run_eval._expand(c["message"]), c["customer"])
    print("   status:", res.status, "| tools:", [t["tool"] for t in res.tool_calls], "| langkah:", res.steps)
    print("   jawaban ke pengguna:", res.answer[:300])
    time.sleep(5)
