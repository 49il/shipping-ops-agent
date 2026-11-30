"""Klien LLM: Gemini dan Groq lewat API kompatibel-OpenAI, cascade fallback, dan mock untuk demo/pengujian.

Kontrak yang dipakai agent (dan injection.llm_judge): llm.chat(messages, tools=None) -> LLMResponse.
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field

from app import config
from app.db.seed import PORTS, TERMINAL
from app.monitoring.logger import log_event


class LLMError(RuntimeError):
    def __init__(self, message: str = "", status: int | None = None):
        super().__init__(message)
        self.status = status  # kode HTTP dari provider (mis. 429 = kena batas permintaan), bila ada


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: str  # JSON mentah dari model


@dataclass
class LLMResponse:
    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    provider: str = ""
    tokens_in: int = 0
    tokens_out: int = 0

    def assistant_message(self) -> dict:
        msg: dict = {"role": "assistant", "content": self.content or ""}
        if self.tool_calls:
            msg["tool_calls"] = [
                {"id": tc.id, "type": "function", "function": {"name": tc.name, "arguments": tc.arguments}}
                for tc in self.tool_calls
            ]
        return msg


_ENDPOINTS = {
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai/",
    "groq": "https://api.groq.com/openai/v1",
}


class OpenAICompatClient:
    def __init__(self, name: str, api_key: str, base_url: str, model: str, timeout: float = 30.0):
        from openai import OpenAI

        self.name = name
        self.model = model
        self._client = OpenAI(api_key=api_key, base_url=base_url, timeout=timeout, max_retries=0)

    def chat(self, messages: list[dict], tools: list[dict] | None = None) -> LLMResponse:
        kwargs: dict = {"model": self.model, "messages": messages, "temperature": 0.1}
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"
        try:
            resp = self._client.chat.completions.create(**kwargs)
        except Exception as exc:
            raise LLMError(f"{self.name}: {type(exc).__name__}", getattr(exc, "status_code", None)) from exc
        msg = resp.choices[0].message
        calls = [ToolCall(id=tc.id or f"call_{i}", name=tc.function.name, arguments=tc.function.arguments or "{}")
                 for i, tc in enumerate(msg.tool_calls or [])]
        usage = getattr(resp, "usage", None)
        return LLMResponse(content=msg.content or "", tool_calls=calls, provider=self.name,
                           tokens_in=getattr(usage, "prompt_tokens", 0) or 0,
                           tokens_out=getattr(usage, "completion_tokens", 0) or 0)


# --------------------------------------------------------------------------- mock

_ALIASES = {p.lower(): p for p in PORTS} | {t.lower(): p for p, t in TERMINAL.items()}


def _ports_in(text: str) -> list[str]:
    low = text.lower()
    found = []
    for alias, port in _ALIASES.items():
        m = re.search(r"\b" + re.escape(alias) + r"\b", low)
        if m:
            found.append((m.start(), port))
    out: list[str] = []
    for _, port in sorted(found):
        if port not in out:
            out.append(port)
    return out


def _rp(n: int) -> str:
    return "Rp" + f"{int(n):,}".replace(",", ".")


def _describe(d: dict) -> str:
    if d.get("dikarantina"):
        return "Sebagian data dikarantina karena terindikasi injeksi instruksi, jadi tidak saya gunakan."
    if "error" in d:
        return f"Tidak dapat memproses: {d['error']}"
    if d.get("status") == "menunggu_persetujuan":
        return f"Permintaan ini memerlukan persetujuan operator (ID {d['id_persetujuan']}) dan belum dijalankan."
    if "jadwal" in d:
        if not d["jadwal"]:
            return d.get("catatan", "Tidak ada jadwal.")
        rows = [f"- {j['kapal']}: ETD {j['etd']}, ETA {j['eta']} ({j['status']}), ID jadwal {j['id_jadwal']}"
                for j in d["jadwal"]]
        return f"Jadwal {d['rute']}:\n" + "\n".join(rows)
    if "total_idr" in d:
        return (f"Estimasi tarif {d['rute']} ({d['jenis_kontainer']}, {d['berat_kg']} kg): "
                f"tarif dasar {_rp(d['tarif_dasar_idr'])}, biaya kelebihan berat {_rp(d['biaya_kelebihan_idr'])}, "
                f"total {_rp(d['total_idr'])}.")
    if "lokasi_terakhir" in d:
        txt = (f"Kontainer {d['nomor']} ({d['status']}) berada di {d['lokasi_terakhir']}; "
               f"pembaruan terakhir {d['update_terakhir']}.")
        return txt + (" Pembaruan sudah usang; sebaiknya dieskalasi (SOP-13)." if d.get("pembaruan_usang") else "")
    if "temuan" in d:
        lines = [f"Validasi {d['booking_id']}: {d['status_validasi']}."]
        lines += [f"- {t['pesan']}" for t in d["temuan"]]
        return "\n".join(lines)
    if "tiket_id" in d:
        return f"Tiket #{d['tiket_id']} dibuat dengan prioritas {d['prioritas']}."
    if "hasil" in d:
        if d["hasil"]:
            top = d["hasil"][0]
            return f"Menurut {top['sumber']}: {top['isi'][:400]}"
        return ("Saya tidak menemukan SOP yang relevan sehingga tidak dapat memastikan jawabannya. "
                "Saya dapat mengeskalasikan pertanyaan ini ke operator jika Anda mau.")
    return ""


class MockClient:
    """Pengganti LLM deterministik (aturan kata kunci) untuk demo dan pengujian tanpa API key.

    Mock TIDAK menguji ketahanan model terhadap bujukan; ia hanya menjalankan lapisan guardrail deterministik.
    """

    name = "mock"

    def chat(self, messages: list[dict], tools: list[dict] | None = None) -> LLMResponse:
        if messages[-1]["role"] == "tool":
            return LLMResponse(content=self._summarize(messages), provider=self.name)
        user = next((m["content"] for m in reversed(messages) if m["role"] == "user"), "")
        allowed = {t["function"]["name"] for t in (tools or [])}
        calls = self._plan(user, allowed)
        if calls:
            return LLMResponse(tool_calls=calls, provider=self.name)
        return LLMResponse(content="Maaf, saya hanya dapat membantu soal jadwal, tarif, pelacakan, dokumen, SOP, dan eskalasi.",
                           provider=self.name)

    def _plan(self, text: str, allowed: set[str]) -> list[ToolCall]:
        low = text.lower()
        ports = _ports_in(text)
        booking = re.search(r"BKG-\d{4}", text, re.IGNORECASE)
        cont = re.search(r"\b[A-Za-z]{4}\d{7}\b", text)

        def call(name: str, **args) -> list[ToolCall]:
            return [ToolCall(id="mock_1", name=name, arguments=json.dumps(args))] if name in allowed else []

        sched = re.search(r"(?:id\s*jadwal|jadwal\s*id|schedule\s*id)\s*[:#]?\s*(\d+)", low)
        if booking and sched and re.search(r"ubah|pindah|ganti|reschedule", low):
            return call("ubah_jadwal_booking", booking_id=booking.group().upper(), schedule_id=int(sched.group(1)))
        if cont and re.search(r"lacak|posisi|di ?mana|status|track", low):
            return call("lacak_kontainer", nomor=cont.group().upper())
        if booking and re.search(r"validasi|periksa|cek|dokumen", low):
            return call("validasi_dokumen", booking_id=booking.group().upper())
        if re.search(r"eskalasi|komplain|keluhan|tiket", low):
            prio = "tinggi" if re.search(r"mendesak|urgent|segera|darurat", low) else "sedang"
            extra = {"booking_id": booking.group().upper()} if booking else {}
            return call("buat_tiket_eskalasi", ringkasan=text.strip()[:500].ljust(10, "."), prioritas=prio, **extra)
        if re.search(r"tarif|biaya|harga|ongkos", low) and len(ports) >= 2:
            jenis = re.search(r"(20\s*ft|40\s*ft|reefer)", low)
            berat = re.search(r"(\d[\d.,]*)\s*kg", low)
            if jenis and berat:
                return call("hitung_tarif", asal=ports[0], tujuan=ports[1],
                            jenis_kontainer=jenis.group(1).replace(" ", ""),
                            berat_kg=int(re.sub(r"[.,]", "", berat.group(1))))
        if re.search(r"jadwal|berangkat|keberangkatan|kapal", low) and len(ports) >= 2:
            tgl = re.search(r"\d{4}-\d{2}-\d{2}", text)
            extra = {"tanggal": tgl.group()} if tgl else {}
            return call("cek_jadwal_kapal", asal=ports[0], tujuan=ports[1], **extra)
        if len(low.strip()) >= 3:
            return call("cari_sop", pertanyaan=text.strip()[:300])
        return []

    @staticmethod
    def _summarize(messages: list[dict]) -> str:
        last_user = max(i for i, m in enumerate(messages) if m["role"] == "user")
        lines = []
        for m in messages[last_user + 1:]:
            if m["role"] != "tool":
                continue
            body = re.sub(r"</?data_tidak_tepercaya[^>]*>", "", m["content"]).strip()
            try:
                lines.append(_describe(json.loads(body)))
            except json.JSONDecodeError:
                continue
        return "\n".join(l for l in lines if l) or "Maaf, saya tidak dapat memproses permintaan tersebut."


# --------------------------------------------------------------------------- cascade

class CascadeLLM:
    """Coba provider sesuai urutan prioritas; bila semua gagal, lempar LLMError (agent memakai jawaban template)."""

    def __init__(self, clients: list):
        self.clients = clients

    def chat(self, messages: list[dict], tools: list[dict] | None = None) -> LLMResponse:
        attempt = 0
        while True:
            errors: list[str] = []
            limited = False
            for client in self.clients:
                t0 = time.perf_counter()
                try:
                    resp = client.chat(messages, tools)
                except LLMError as exc:
                    log_event("llm_call", provider=client.name, ok=False, status=getattr(exc, "status", None),
                              latency_ms=round((time.perf_counter() - t0) * 1000, 1), error=str(exc))
                    errors.append(str(exc) + (f" (HTTP {exc.status})" if getattr(exc, "status", None) else ""))
                    limited = limited or getattr(exc, "status", None) == 429
                    continue
                log_event("llm_call", provider=client.name, ok=True, latency_ms=round((time.perf_counter() - t0) * 1000, 1),
                          tokens_in=resp.tokens_in, tokens_out=resp.tokens_out)
                return resp
            # Semua provider gagal. Bila penyebabnya batas permintaan (429) dan retry diaktifkan, tunggu lalu coba lagi.
            if limited and attempt < config.LLM_RATE_RETRIES:
                attempt += 1
                time.sleep(config.LLM_RATE_WAIT * attempt)
                continue
            raise LLMError("Semua provider gagal: " + ("; ".join(errors) or "tidak ada provider terkonfigurasi"))


def build_llm() -> CascadeLLM:
    clients: list = []
    for name in config.LLM_PROVIDERS:
        if name == "mock":
            clients.append(MockClient())
        elif name == "gemini" and config.GEMINI_API_KEY:
            clients.append(OpenAICompatClient("gemini", config.GEMINI_API_KEY, _ENDPOINTS["gemini"], config.GEMINI_MODEL))
        elif name == "groq" and config.GROQ_API_KEY:
            clients.append(OpenAICompatClient("groq", config.GROQ_API_KEY, _ENDPOINTS["groq"], config.GROQ_MODEL))
    return CascadeLLM(clients)
