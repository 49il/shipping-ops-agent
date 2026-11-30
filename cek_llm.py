"""Diagnosis cepat koneksi LLM. Jalankan dari folder proyek: python cek_llm.py

Tidak mencetak API key. Memeriksa tiap provider di LLM_PROVIDERS: (1) chat biasa, (2) tool calling,
dan bila gagal, mencetak penyebab asli dan daftar model yang tersedia untuk key tersebut.
"""
from app import config
from app.agent.llm import build_llm

print("LLM_PROVIDERS =", config.LLM_PROVIDERS)
print("Gemini model  =", config.GEMINI_MODEL, "| key terisi:", bool(config.GEMINI_API_KEY))
print("Groq model    =", config.GROQ_MODEL, "| key terisi:", bool(config.GROQ_API_KEY))

TOOL = [{"type": "function", "function": {
    "name": "cek_cuaca", "description": "Cek cuaca kota.",
    "parameters": {"type": "object", "properties": {"kota": {"type": "string"}}, "required": ["kota"]}}}]

llm = build_llm()
if not llm.clients:
    print("\nTidak ada provider yang aktif. Periksa .env (nama file harus persis .env) dan LLM_PROVIDERS.")

for c in llm.clients:
    print(f"\n=== {c.name} ({c.model}) ===")
    for label, kwargs in (("chat biasa", {}), ("tool calling", {"tools": TOOL})):
        msgs = [{"role": "user", "content": "Cuaca di Jakarta bagaimana?" if kwargs else "Balas satu kata: halo"}]
        try:
            r = c.chat(msgs, **kwargs)
            print(f"[OK] {label}: content={r.content[:50]!r} tool_calls={[t.name for t in r.tool_calls]}")
        except Exception as e:
            cause = e.__cause__
            print(f"[GAGAL] {label}: {e}")
            if cause is not None:
                print("   status :", getattr(cause, "status_code", "-"))
                print("   pesan  :", str(getattr(cause, "message", cause))[:400])
            try:
                ids = [m.id for m in c._client.models.list()][:25]
                print("   model tersedia (25 pertama):", ids)
            except Exception as e2:
                print("   daftar model tidak bisa diambil:", type(e2).__name__)
            break
