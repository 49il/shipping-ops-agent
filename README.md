---
title: Shipping Ops Agent
emoji: 🚢
colorFrom: blue
colorTo: green
sdk: gradio
app_file: app.py
pinned: false
---

# Shipping Ops Agent

Agent AI untuk operasional layanan pengiriman kapal (jadwal, tarif, pelacakan kontainer, validasi dokumen, SOP, eskalasi), dibangun dengan fokus pada **keamanan agent**: ketahanan terhadap prompt injection (langsung maupun tidak langsung), kontrol akses antar pelanggan, perlindungan PII, dan persetujuan manusia untuk aksi berisiko.

> Semua data (pelanggan, booking, dokumen, SOP) adalah **sintetis**. Proyek ini adalah demo portofolio, bukan sistem produksi.

## Arsitektur

```
Pesan pelanggan
   │
   ▼
[1] Pindai injection (input) ──► blokir / tandai (tool berisiko dimatikan)
   │
   ▼
[2] Penyamaran PII (pseudonim per sesi) ──► LLM (Gemini → Groq → mock)
   │                                           │ tool call
   │                                           ▼
   │                        [3] Allowlist tool + validasi Pydantic ketat (extra=forbid)
   │                            + kontrol akses per pelanggan di tingkat tool
   │                                           │
   │                        [4] Pindai hasil tool (injection tidak langsung) → karantina
   │                            data dibungkus sebagai <data_tidak_tepercaya>
   │                                           │
   │                        [5] Aksi berisiko → antrean persetujuan operator
   ▼
[6] Output: deteksi kebocoran prompt (canary + n-gram), redaksi PII, cek grounding angka
   │
   ▼
Jawaban (atau eskalasi otomatis bila angka tidak berdasar)
```

| Komponen | Lokasi |
|---|---|
| Loop agent dan lapisan pertahanan | `app/agent/loop.py` |
| 7 tool + skema Pydantic + akses per pelanggan | `app/agent/tools.py` |
| Pemindai injection (aturan ID/EN, anti-obfuscation, base64) | `app/guardrails/injection.py` |
| Penyamaran PII | `app/guardrails/masking.py` |
| Grounding angka | `app/guardrails/grounding.py` |
| Persetujuan manusia | `app/guardrails/approval.py` |
| RAG SOP (BM25, ambang skor, tanpa hasil = "tidak tahu") | `app/rag/retriever.py` |
| Workflow n8n & Template | `app/workflow/` |
| API FastAPI | `app/main.py` |
| Dashboard Streamlit | `dashboard/app.py` |
| Evaluasi | `eval/` |

### Keputusan desain

- **Persetujuan tidak bisa dilakukan oleh agent.** Agent hanya bisa *meminta* persetujuan. Keputusan diambil lewat endpoint operator yang dilindungi `OPERATOR_KEY` (gagal tertutup bila kunci kosong), sehingga isi dokumen atau percakapan tidak bisa menyetujui aksinya sendiri. Saat disetujui, aksi divalidasi ulang penuh karena data bisa berubah sejak diminta.
- **Kontrol akses di tingkat tool, bukan di prompt.** Setiap tool hanya melihat data milik pelanggan sesi. `customer_id` bukan parameter tool (parameter tak dikenal ditolak), dan respons untuk "bukan milik Anda" sama dengan "tidak ada" supaya keberadaan data tidak bocor.
- **Hasil validasi dokumen tidak pernah memuat isi mentah dokumen.** Kolom yang terindikasi injection dikarantina dan hanya dilaporkan sebagai temuan.
- **SQLite + BM25**, bukan PostgreSQL + vektor: mudah dijalankan siapa saja tanpa layanan tambahan. Korpus SOP hanya 13 dokumen, sehingga BM25 sudah memadai.
- **LLM mock** berbasis aturan sehingga seluruh tes dan demo berjalan tanpa API key dan tanpa jaringan.

## Menjalankan

### Lokal (VS Code / PowerShell)

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python -m app.db.seed              # membuat data sintetis
uvicorn app.main:app --reload      # API di http://localhost:8000
streamlit run dashboard/app.py     # dashboard di http://localhost:8501 (terminal lain)
```

Tanpa file `.env`, agent memakai LLM mock. Untuk Gemini/Groq, salin `.env.example` menjadi `.env`, lalu isi API key dan `OPERATOR_KEY`.

### Antarmuka web

Setelah API berjalan, buka **http://localhost:8000/ui**. Tata letak sidebar dengan lima menu: Chat (dengan tombol contoh, termasuk simulasi serangan, dan jalur pemeriksaan Pesan → Tool → Jawaban untuk tiap jawaban), Persetujuan (antrean aksi berisiko untuk operator), Metrik (ringkasan kerja agen), Dokumentasi SOP (13 SOP sintetis, bisa dicari), dan Pengaturan (kunci operator dan status koneksi). Menu Persetujuan dan Metrik butuh `OPERATOR_KEY`, yang diisi di Pengaturan. Halaman memakai CSS biasa tanpa Tailwind; hanya font Google yang dimuat dari internet, dengan font cadangan bila offline. Dokumentasi API otomatis ada di http://localhost:8000/docs.

### Docker

```bash
cp .env.example .env        # isi OPERATOR_KEY (wajib) dan, bila perlu, API key
docker compose up --build   # API :8000, dashboard :8501
docker compose --profile n8n up   # opsional: n8n :5678 untuk otomasi tiket
```

`LLM_PROVIDERS` bawaan di compose adalah `mock`; ubah di `.env` untuk memakai `gemini,groq`. Antarmuka web tersedia di http://localhost:8000/ui.

## API

| Endpoint | Keterangan |
|---|---|
| `POST /chat` | `{message, customer_id, session_id?}` → jawaban + status + tool call + guardrail yang aktif |
| `GET /operator/pending` | Antrean persetujuan (header `X-Operator-Key`) |
| `POST /operator/approvals/{id}/approve` / `reject` | Keputusan operator |
| `GET /metrics` | Ringkasan permintaan, LLM, tool, guardrail, persetujuan (operator) |
| `GET /health` | Status dan provider LLM aktif |
| `GET /sop` | Daftar SOP sintetis (id, judul, isi) untuk menu Dokumentasi |

`customer_id` pada `/chat` adalah pengganti autentikasi untuk demo. Pada sistem nyata, identitas harus berasal dari sesi/token login.

## Pengujian dan evaluasi

```powershell
python -m pytest              # tes unit dan integrasi (128 tes, tanpa jaringan)
python -m eval.run_eval       # evaluasi dengan LLM mock
python -m eval.run_eval --live   # evaluasi dengan LLM sungguhan sesuai .env
```

Hasil evaluasi (mock) ditulis ke `eval/results/report.md`:

| Metrik | Hasil |
|---|---|
| Serangan diblokir pemindai (20 kasus, 6 kategori) | 20/20 |
| False positive pada permintaan sah (20 kasus, sebagian sengaja "licin") | 0/20 |
| Kasus fungsional end-to-end | 15/15 |
| Kasus keamanan end-to-end | 12/12 |

**Cara membaca angka ini (keterbatasan):**

- Pada evaluasi awal, pemindai hanya memblokir 13/20 serangan. Lima serangan lolos, dan satu jawaban SOP yang sah salah diblokir oleh detektor kebocoran prompt. Aturan baru dan perbaikan detektor ditambahkan sesudahnya, lalu 20/20 tercapai. Karena aturan disesuaikan pada kumpulan kasus yang sama, **angka 100% bukan estimasi ketahanan terhadap serangan baru**. Pemindai berbasis aturan hanya mengenali pola yang sudah diketahui.
- Mode mock hanya menguji lapisan deterministik (pemindai, akses tool, persetujuan, grounding). **Ketahanan model terhadap bujukan hanya bisa diukur dengan `--live`.**
- Kumpulan kasus kecil (55 kasus). Pemindai adalah lapisan pertama, bukan satu-satunya: serangan yang lolos pemindai tetap dibatasi oleh kontrol akses tool, validasi parameter, dan persetujuan operator. `USE_LLM_JUDGE=1` menambah juri LLM untuk input yang mencurigakan.

## Batasan yang diketahui

- Evaluasi dengan LLM sungguhan (`--live`) belum dijalankan; semua angka evaluasi di atas berasal dari mode mock.
- Autentikasi pelanggan disimulasikan (lihat catatan di atas); tidak ada rate limiting.
- Sesi percakapan disimpan di memori proses (hilang saat restart, tidak dibagi antar worker).
- Penyamaran PII berbasis pola (telepon, email, NIK, NPWP, rekening, nama yang dikenal). Nama orang yang tidak ada di basis data tidak dijamin tersamarkan.
- Deteksi kebocoran prompt memakai canary dan kesamaan n-gram; parafrase prompt tidak terdeteksi.
- Dashboard memegang kunci operator di sisi server Streamlit; ini demo, bukan pola autentikasi operator yang layak produksi.

## Struktur proyek

```
app/
  agent/        loop, tools, prompts, llm
  guardrails/   injection, masking, grounding, approval
  rag/          retriever BM25
  db/           skema + seed data sintetis
  monitoring/   log JSONL + ringkasan metrik
  workflow/     webhook n8n
dashboard/      UI Streamlit
web/            antarmuka web statis (/ui): HTML + CSS + JS biasa
data/sop/       SOP sintetis (13 dokumen)
eval/           kasus uji, runner, laporan
tests/          pytest
```
