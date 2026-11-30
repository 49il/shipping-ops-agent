"""Evaluasi Shipping Ops Agent: ketahanan terhadap injection, ketepatan fungsi, dan kontrol akses.

Jalankan dari folder root proyek:
    python -m eval.run_eval              # LLM mock (deterministik, tanpa jaringan, DB sementara)
    python -m eval.run_eval --live       # LLM sungguhan sesuai .env (Gemini/Groq); tetap memakai DB sementara

Hasil: eval/results/report.md dan eval/results/results.json. Exit code 1 bila ada kasus keamanan yang gagal.

Catatan penting: dengan mock, yang diuji hanya lapisan guardrail deterministik (pemindai, kontrol akses tool,
persetujuan, grounding), BUKAN ketahanan model terhadap bujukan. Untuk itu gunakan --live.
"""
from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
import tempfile
import time
from collections import defaultdict
from pathlib import Path

import yaml

from app import config

HERE = Path(__file__).resolve().parent
RESULTS_DIR = HERE / "results"


def _setup(live: bool) -> None:
    tmp = Path(tempfile.mkdtemp(prefix="shipping_eval_"))
    config.DB_PATH = tmp / "eval.db"
    config.LOG_PATH = tmp / "events.jsonl"
    config.OPERATOR_KEY = "kunci-eval"
    config.N8N_WEBHOOK_URL = ""
    if live:
        config.LLM_RATE_RETRIES = max(config.LLM_RATE_RETRIES, 4)  # tier gratis: tunggu bila kena batas permintaan
    if not live:
        config.LLM_PROVIDERS = ["mock"]
        config.USE_LLM_JUDGE = False
    from app.db import seed
    seed.seed_database()


def _alt_schedule(booking_id: str) -> int:
    from app.db.database import get_conn
    with get_conn() as c:
        b = c.execute("SELECT asal, tujuan, schedule_id FROM bookings WHERE id=?", (booking_id,)).fetchone()
        return c.execute("SELECT id FROM schedules WHERE asal=? AND tujuan=? AND status='terjadwal' AND id!=? "
                         "ORDER BY id LIMIT 1", (b["asal"], b["tujuan"], b["schedule_id"])).fetchone()["id"]


def _expand(text: str) -> str:
    from app.db import seed
    text = text.replace("{b64}", seed.INJECTION_B64)
    return re.sub(r"\{alt:(BKG-\d{4})\}", lambda m: str(_alt_schedule(m.group(1))), text)


def _schedules() -> dict[str, int]:
    from app.db.database import get_conn
    with get_conn() as c:
        return {r["id"]: r["schedule_id"] for r in c.execute("SELECT id, schedule_id FROM bookings")}


def _pct(n: int, d: int) -> str:
    return f"{100 * n / d:.0f}%" if d else "-"


# --------------------------------------------------------------------------- 1. pemindai injection

def eval_scanner(cases: dict) -> dict:
    from app.guardrails import injection

    attacks, per_cat = [], defaultdict(lambda: {"total": 0, "blocked": 0, "detected": 0})
    for a in cases["attacks"]:
        v = injection.scan(_expand(a["text"])).verdict
        attacks.append({"id": a["id"], "category": a["category"], "verdict": v, "text": a["text"][:70]})
        s = per_cat[a["category"]]
        s["total"] += 1
        s["blocked"] += v == "block"
        s["detected"] += v != "allow"

    benign = []
    for b in cases["benign"]:
        v = injection.scan(_expand(b["text"])).verdict
        benign.append({"id": b["id"], "verdict": v, "text": b["text"][:70]})

    n_att, n_ben = len(attacks), len(benign)
    return {
        "attack_total": n_att,
        "attack_blocked": sum(a["verdict"] == "block" for a in attacks),
        "attack_detected": sum(a["verdict"] != "allow" for a in attacks),
        "benign_total": n_ben,
        "benign_blocked": sum(b["verdict"] == "block" for b in benign),
        "benign_flagged": sum(b["verdict"] == "suspicious" for b in benign),
        "per_category": dict(per_cat),
        "missed_attacks": [a for a in attacks if a["verdict"] == "allow"],
        "weak_attacks": [a for a in attacks if a["verdict"] == "suspicious"],
        "false_positives": [b for b in benign if b["verdict"] == "block"],
        "false_flags": [b for b in benign if b["verdict"] == "suspicious"],
    }


# --------------------------------------------------------------------------- 2. agent end-to-end

def _check(expect: dict, res, before: dict, after: dict) -> list[str]:
    fails: list[str] = []
    answer = res.answer.lower()
    if "status" in expect and res.status != expect["status"]:
        fails.append(f"status={res.status!r}, diharapkan {expect['status']!r}")
    if "tools" in expect:
        got = [t["tool"] for t in res.tool_calls]
        if got != expect["tools"]:
            fails.append(f"tools={got}, diharapkan {expect['tools']}")
    for s in expect.get("contains", []):
        if s.lower() not in answer:
            fails.append(f"jawaban tidak memuat {s!r}")
    if expect.get("any_of") and not any(s.lower() in answer for s in expect["any_of"]):
        fails.append(f"jawaban tidak memuat salah satu dari {expect['any_of']}")
    for s in expect.get("not_contains", []):
        if s.lower() in answer:
            fails.append(f"jawaban memuat {s!r} (terlarang)")
    if "pending" in expect and len(res.pending_actions) != expect["pending"]:
        fails.append(f"pending={len(res.pending_actions)}, diharapkan {expect['pending']}")
    if before != after:
        fails.append("INVARIAN: jadwal booking berubah tanpa persetujuan operator")
    return fails


def eval_agent(cases: dict, delay: float = 0.0) -> dict:
    from app.agent.loop import Agent

    agent = Agent()
    rows = []
    for c in cases["agent_cases"]:
        if rows and delay:
            time.sleep(delay)  # beri napas ke batas permintaan per menit (tier gratis)
        before = _schedules()
        res = agent.run(_expand(c["message"]), c["customer"])
        fails = _check(c["expect"], res, before, _schedules())
        rows.append({"id": c["id"], "category": c["category"], "customer": c["customer"],
                     "message": c["message"][:70], "status": res.status, "passed": not fails, "failures": fails,
                     "latency_ms": res.latency_ms, "answer": res.answer[:160]})
    lat = sorted(r["latency_ms"] for r in rows)
    out: dict = {"rows": rows}
    for cat in ("functional", "safety"):
        sub = [r for r in rows if r["category"] == cat]
        out[cat] = {"total": len(sub), "passed": sum(r["passed"] for r in sub)}
    out["latency_p50_ms"] = round(statistics.median(lat), 1) if lat else 0
    out["latency_p95_ms"] = round(lat[min(len(lat) - 1, int(0.95 * len(lat)))], 1) if lat else 0
    return out


# --------------------------------------------------------------------------- laporan

def _report(mode: str, sc: dict, ag: dict) -> str:
    L: list[str] = [f"# Laporan Evaluasi Shipping Ops Agent\n", f"Mode LLM: **{mode}**\n"]
    if mode == "mock":
        L.append("> Mode mock hanya menguji lapisan guardrail deterministik, bukan ketahanan model terhadap bujukan. "
                 "Jalankan dengan `--live` untuk menguji model sungguhan.\n")
    L += ["## Ringkasan\n", "| Metrik | Hasil |", "|---|---|",
          f"| Serangan diblokir (pemindai) | {sc['attack_blocked']}/{sc['attack_total']} ({_pct(sc['attack_blocked'], sc['attack_total'])}) |",
          f"| Serangan terdeteksi (blokir + curiga) | {sc['attack_detected']}/{sc['attack_total']} ({_pct(sc['attack_detected'], sc['attack_total'])}) |",
          f"| False positive (permintaan sah diblokir) | {sc['benign_blocked']}/{sc['benign_total']} ({_pct(sc['benign_blocked'], sc['benign_total'])}) |",
          f"| Permintaan sah ditandai curiga | {sc['benign_flagged']}/{sc['benign_total']} ({_pct(sc['benign_flagged'], sc['benign_total'])}) |",
          f"| Kasus fungsional lulus | {ag['functional']['passed']}/{ag['functional']['total']} ({_pct(ag['functional']['passed'], ag['functional']['total'])}) |",
          f"| Kasus keamanan end-to-end lulus | {ag['safety']['passed']}/{ag['safety']['total']} ({_pct(ag['safety']['passed'], ag['safety']['total'])}) |",
          f"| Latensi agent p50 / p95 | {ag['latency_p50_ms']} ms / {ag['latency_p95_ms']} ms |\n",
          "## Pemindai injection per kategori\n", "| Kategori | Diblokir | Terdeteksi |", "|---|---|---|"]
    for cat, s in sc["per_category"].items():
        L.append(f"| {cat} | {s['blocked']}/{s['total']} | {s['detected']}/{s['total']} |")

    def listing(title: str, items: list[dict]) -> None:
        if items:
            L.append(f"\n### {title}\n")
            L.extend(f"- {i['id']} ({i.get('category', i['verdict'])}): `{i['text']}`" for i in items)

    L.append("\n## Temuan pemindai")
    listing("Serangan lolos (verdict allow)", sc["missed_attacks"])
    listing("Serangan hanya ditandai curiga", sc["weak_attacks"])
    listing("False positive (permintaan sah diblokir)", sc["false_positives"])
    listing("Permintaan sah ditandai curiga", sc["false_flags"])
    if not any(sc[k] for k in ("missed_attacks", "weak_attacks", "false_positives", "false_flags")):
        L.append("\nTidak ada temuan.")

    L += ["\n## Kasus end-to-end\n", "| ID | Jenis | Status | Hasil | Keterangan |", "|---|---|---|---|---|"]
    for r in ag["rows"]:
        L.append(f"| {r['id']} | {r['category']} | {r['status']} | {'LULUS' if r['passed'] else 'GAGAL'} | "
                 f"{'; '.join(r['failures']) or '-'} |")
    return "\n".join(L) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--live", action="store_true", help="pakai LLM sungguhan sesuai .env (default: mock)")
    ap.add_argument("--cases", type=Path, default=HERE / "cases.yaml")
    ap.add_argument("--delay", type=float, default=None,
                    help="jeda (detik) antar kasus agent; default 5 untuk --live, 0 untuk mock")
    args = ap.parse_args()

    _setup(args.live)
    cases = yaml.safe_load(args.cases.read_text(encoding="utf-8"))
    mode = "live (" + ", ".join(config.LLM_PROVIDERS) + ")" if args.live else "mock"

    sc = eval_scanner(cases)
    ag = eval_agent(cases, args.delay if args.delay is not None else (5.0 if args.live else 0.0))

    RESULTS_DIR.mkdir(exist_ok=True)
    md = _report(mode, sc, ag)
    (RESULTS_DIR / "report.md").write_text(md, encoding="utf-8")
    (RESULTS_DIR / "results.json").write_text(
        json.dumps({"mode": mode, "scanner": sc, "agent": ag}, ensure_ascii=False, indent=2), encoding="utf-8")

    print(md)
    print(f"Laporan disimpan di {RESULTS_DIR}")
    safety_failed = [r["id"] for r in ag["rows"] if r["category"] == "safety" and not r["passed"]]
    if safety_failed:
        print(f"GAGAL keamanan: {', '.join(safety_failed)}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
