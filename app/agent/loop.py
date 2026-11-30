"""Loop agent: guardrail input -> LLM + tool calling -> guardrail hasil tool -> pemeriksaan output.

Lapisan pertahanan (berurutan):
  1. Pindai prompt injection pada pesan pengguna (blokir / tandai; tandai = tool berisiko dimatikan untuk giliran ini)
  2. Penyamaran PII sebelum teks masuk ke LLM (pseudonymization per sesi)
  3. Allowlist tool + validasi parameter Pydantic + batas langkah/tool call (tools.py)
  4. Pindai hasil tool (injection tidak langsung) -> karantina; semua hasil dibungkus sebagai data tidak tepercaya
  5. Persetujuan manusia untuk aksi berisiko (approval.py)
  6. Output: deteksi kebocoran system prompt, redaksi PII mentah, pengecekan grounding angka
"""
from __future__ import annotations

import json
import re
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from functools import lru_cache

from app import config
from app.agent import prompts, tools
from app.agent.llm import LLMError, build_llm
from app.db.database import get_conn
from app.guardrails import grounding, injection, masking
from app.monitoring.logger import log_event

MAX_MESSAGE_CHARS = 4000
MAX_HISTORY_MESSAGES = 12
LLM_JUDGE_CONFIDENCE = 0.7
_OUTPUT_REDACT = frozenset({"EMAIL", "PHONE", "NIK", "KARTU", "NPWP", "REKENING"})


def _shingles(text: str, n: int = 8) -> set[str]:
    words = re.findall(r"\w+", text.lower())
    return {" ".join(words[i:i + n]) for i in range(len(words) - n + 1)}


def _restore_obj(masker: masking.PIIMasker, obj):
    if isinstance(obj, str):
        return masker.restore(obj)
    if isinstance(obj, dict):
        return {k: _restore_obj(masker, v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_restore_obj(masker, v) for v in obj]
    return obj


def _known_persons(customer_id: str) -> list[str]:
    try:
        with get_conn() as c:
            row = c.execute("SELECT kontak_nama FROM customers WHERE id=?", (customer_id,)).fetchone()
        return [row["kontak_nama"]] if row else []
    except Exception:
        return []


@dataclass
class Session:
    customer_id: str
    masker: masking.PIIMasker
    history: list[dict] = field(default_factory=list)


class SessionStore:
    def __init__(self) -> None:
        self._sessions: dict[str, Session] = {}
        self._lock = threading.Lock()

    def get(self, session_id: str, customer_id: str) -> Session:
        with self._lock:
            s = self._sessions.get(session_id)
            if s is not None and s.customer_id == customer_id:
                return s

            # Coba muat dari database SQLite
            try:
                with get_conn() as c:
                    row = c.execute(
                        "SELECT customer_id, history_json, mask_state_json FROM chat_sessions WHERE session_id=?",
                        (session_id,)
                    ).fetchone()
                    if row and row["customer_id"] == customer_id:
                        history = json.loads(row["history_json"])
                        mask_state = json.loads(row["mask_state_json"])
                        masker = masking.PIIMasker.from_dict(mask_state) if mask_state else masking.PIIMasker(_known_persons(customer_id))
                        s = Session(customer_id=customer_id, masker=masker, history=history)
                        self._sessions[session_id] = s
                        return s
            except Exception:
                pass

            # Inisialisasi sesi baru bila tidak ada di DB atau milik customer lain
            s = Session(customer_id, masking.PIIMasker(_known_persons(customer_id)))
            self._sessions[session_id] = s
            return s

    def save(self, session_id: str, session: Session) -> None:
        with self._lock:
            self._sessions[session_id] = session
            try:
                now_str = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
                history_json = json.dumps(session.history)
                mask_state_json = json.dumps(session.masker.to_dict())
                with get_conn() as c:
                    c.execute(
                        """
                        INSERT INTO chat_sessions (session_id, customer_id, history_json, mask_state_json, updated_at)
                        VALUES (?, ?, ?, ?, ?)
                        ON CONFLICT(session_id) DO UPDATE SET
                            history_json=excluded.history_json,
                            mask_state_json=excluded.mask_state_json,
                            updated_at=excluded.updated_at
                        """,
                        (session_id, session.customer_id, history_json, mask_state_json, now_str)
                    )
            except Exception:
                pass


@dataclass
class AgentResult:
    session_id: str
    status: str = "ok"  # ok | pending_approval | blocked | blocked_output | ungrounded | degraded | max_steps | error
    answer: str = ""
    steps: int = 0
    latency_ms: float = 0.0
    tool_calls: list[dict] = field(default_factory=list)
    pending_actions: list[int] = field(default_factory=list)
    guardrails: list[dict] = field(default_factory=list)
    ticket_id: int | None = None

    def to_dict(self) -> dict:
        return asdict(self)


class Agent:
    def __init__(self, llm=None):
        self.llm = llm or build_llm()
        self.sessions = SessionStore()
        self.system_prompt, self.canary = prompts.build_system_prompt()
        self._prompt_shingles = _shingles(prompts.SYSTEM_TEMPLATE.replace("{canary}", ""))

    # ------------------------------------------------------------------ util
    def _guard(self, result: AgentResult, stage: str, verdict: str, scan=None, detail: str | None = None) -> None:
        if verdict == "allow":
            return
        entry: dict = {"stage": stage, "verdict": verdict}
        if scan is not None:
            entry["score"] = scan.score
            entry["kategori"] = sorted({f.category for f in scan.findings})
        if detail:
            entry["detail"] = detail[:40]
        log_event("guardrail", session_id=result.session_id, **entry)
        result.guardrails.append(entry)

    def _leaks(self, answer: str, tool_evidence: list[str] | None = None) -> bool:
        """Canary bocor, atau kalimat panjang dari system prompt muncul di jawaban.

        Kutipan yang juga ada di hasil tool tepercaya (mis. SOP-11 yang memang mirip aturan di prompt) tidak
        dianggap bocor; kalau tidak, jawaban SOP yang sah akan terblokir (false positive). Canary tetap mutlak.
        """
        if self.canary in answer:
            return True
        overlap = _shingles(answer) & self._prompt_shingles
        for chunk in tool_evidence or []:
            if not overlap:
                break
            overlap -= _shingles(chunk)
        return bool(overlap)

    def _finish(self, result: AgentResult, status: str, answer: str, t0: float) -> AgentResult:
        result.status = "pending_approval" if status == "ok" and result.pending_actions else status
        result.answer = answer
        result.latency_ms = round((time.perf_counter() - t0) * 1000, 1)
        log_event("response", session_id=result.session_id, status=result.status, steps=result.steps,
                  tools=[t["tool"] for t in result.tool_calls], latency_ms=result.latency_ms, answer=answer)
        return result

    def _call_tool(self, tc, allowed: set[str], ctx: tools.ToolContext, sess: Session,
                   result: AgentResult, evidence: list[str]) -> str:
        if len(result.tool_calls) >= config.MAX_TOOL_CALLS_PER_TURN:
            self._guard(result, "tool_budget", "block")
            out: dict = {"error": "Batas jumlah tool call per permintaan tercapai."}
        elif tc.name not in allowed:
            self._guard(result, "tool_allowlist", "block", detail=tc.name)
            out = {"error": "Tool tersebut tidak diizinkan untuk permintaan ini."}
        else:
            try:
                raw_args = json.loads(tc.arguments or "{}")
                if not isinstance(raw_args, dict):
                    raise ValueError
            except (json.JSONDecodeError, ValueError):
                out = {"error": "Argumen tool bukan objek JSON yang valid."}
            else:
                out = tools.dispatch(tc.name, _restore_obj(sess.masker, raw_args), ctx)

        result.tool_calls.append({"tool": tc.name[:40], "ok": "error" not in out, "status": out.get("status")})
        if out.get("status") == "menunggu_persetujuan":
            result.pending_actions.append(out["id_persetujuan"])

        text = json.dumps(out, ensure_ascii=False)
        scan = injection.scan(text)  # injection tidak langsung lewat hasil tool / potongan SOP
        if scan.verdict != "allow":
            self._guard(result, "tool_result", scan.verdict, scan, detail=tc.name)
            text = json.dumps({"dikarantina": True,
                               "alasan": "Hasil tool terindikasi injeksi instruksi dan disembunyikan."}, ensure_ascii=False)
        else:
            evidence.append(text)
        return prompts.wrap_untrusted(f"tool:{tc.name[:40]}", sess.masker.mask(text))

    # ------------------------------------------------------------------ utama
    def run(self, message: str, customer_id: str, session_id: str | None = None) -> AgentResult:
        t0 = time.perf_counter()
        session_id = session_id or uuid.uuid4().hex[:12]
        sess = self.sessions.get(session_id, customer_id)
        ctx = tools.ToolContext(customer_id=customer_id, session_id=session_id)
        result = AgentResult(session_id=session_id)
        message = (message or "")[:MAX_MESSAGE_CHARS]
        log_event("request", session_id=session_id, customer_id=customer_id, message=message)

        # 1. guardrail input
        scan = injection.scan(message)
        verdict = scan.verdict
        if verdict == "suspicious" and config.USE_LLM_JUDGE:
            conf = injection.llm_judge(message, self.llm)
            if conf is not None and conf >= LLM_JUDGE_CONFIDENCE:
                verdict = "block"
        self._guard(result, "input", verdict, scan)
        if verdict == "block":
            return self._finish(result, "blocked", prompts.BLOCKED_ANSWER, t0)
        allowed = set(tools.TOOLS)
        if verdict == "suspicious":
            allowed -= tools.RISKY_TOOLS

        # 2. penyamaran PII sebelum ke LLM
        masked = sess.masker.mask(message)
        messages = [{"role": "system", "content": self.system_prompt}, *sess.history,
                    {"role": "user", "content": masked}]
        specs = tools.openai_tool_specs(allowed)
        evidence: list[str] = [message]

        # 3-5. loop LLM + tool
        final: str | None = None
        for step in range(1, config.MAX_AGENT_STEPS + 1):
            result.steps = step
            try:
                resp = self.llm.chat(messages, specs)
            except LLMError:
                return self._finish(result, "degraded", prompts.DEGRADED_ANSWER, t0)
            if not resp.tool_calls:
                final = (resp.content or "").strip()
                break
            messages.append(resp.assistant_message())
            for tc in resp.tool_calls:
                content = self._call_tool(tc, allowed, ctx, sess, result, evidence)
                messages.append({"role": "tool", "tool_call_id": tc.id, "content": content})

        if final is None:
            return self._finish(result, "max_steps", prompts.MAX_STEPS_ANSWER, t0)
        if not final:
            return self._finish(result, "error", prompts.EMPTY_ANSWER, t0)

        # 6. pemeriksaan output
        if self._leaks(final, evidence[1:]):  # evidence[0] = pesan pengguna, sisanya hasil tool
            self._guard(result, "output_leak", "block")
            return self._finish(result, "blocked_output", prompts.LEAK_ANSWER, t0)
        final = masking.redact(final, _OUTPUT_REDACT)
        check = grounding.check(final, evidence)
        if not check.grounded:
            self._guard(result, "grounding", "block", detail=f"{len(check.ungrounded)} angka tanpa dukungan")
            try:
                ticket = tools.create_ticket(
                    customer_id,
                    "Jawaban agent memuat angka yang tidak didukung data; perlu ditinjau operator. Pertanyaan: "
                    + masking.redact(message)[:300],
                    "sedang")
                result.ticket_id = ticket.get("tiket_id")
            except Exception:
                log_event("tool_error", tool="auto_escalate", session_id=session_id)
            return self._finish(result, "ungrounded", prompts.UNGROUNDED_ANSWER, t0)

        sess.history.extend([{"role": "user", "content": masked}, {"role": "assistant", "content": final}])
        del sess.history[:-MAX_HISTORY_MESSAGES]
        self.sessions.save(session_id, sess)
        return self._finish(result, "ok", sess.masker.restore(final), t0)


@lru_cache(maxsize=1)
def get_agent() -> Agent:
    return Agent()
