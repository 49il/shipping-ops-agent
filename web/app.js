/**
 * Logika Frontend Shipping Ops Assistant (Vanilla JS).
 * Mengatur alur Chat RAG, Sitasi Click-to-View, Rating 👍/👎,
 * Pemilih Peran (Staf/Manajer/Admin), Agent Tools, Laporan Harian, dan Metrik.
 */

let currentRole = "staf";
let sessionId = "sess_" + Math.random().toString(36).substring(2, 10);

// --------------------------------------------------------------------------- Manajemen Tab & Peran
function switchTab(tabId) {
  document.querySelectorAll(".nav button").forEach(b => b.classList.remove("active"));
  document.querySelectorAll("main .view").forEach(v => v.style.display = "none");

  const btn = document.getElementById("t-" + tabId);
  const view = document.getElementById("v-" + tabId);
  if (btn) btn.classList.add("active");
  if (view) view.style.display = "block";

  if (tabId === "report") loadDailyReport();
  if (tabId === "docs") loadDocuments();
  if (tabId === "metrics") loadMetrics();
}

function changeRole(role) {
  currentRole = role;
  const badge = document.getElementById("top-role-badge");
  const meTitle = document.getElementById("me-title");
  const meDesc = document.getElementById("me-desc");
  const menuManajer = document.querySelectorAll(".menu-manajer");
  const menuAdmin = document.querySelectorAll(".menu-admin");

  if (role === "staf") {
    badge.className = "role-badge role-staf";
    badge.innerText = "Staf Operasional / CS";
    meTitle.innerText = "Staf Operasional";
    meDesc.innerText = "Dispatcher & Customer Service";
    menuManajer.forEach(el => el.style.display = "none");
    menuAdmin.forEach(el => el.style.display = "none");
  } else if (role === "manajer") {
    badge.className = "role-badge role-manajer";
    badge.innerText = "Manajer Operasi";
    meTitle.innerText = "Manajer Operasi";
    meDesc.innerText = "Pemantau Laporan Armada & Kinerja";
    menuManajer.forEach(el => el.style.display = "flex");
    menuAdmin.forEach(el => el.style.display = "none");
  } else if (role === "admin") {
    badge.className = "role-badge role-admin";
    badge.innerText = "Admin IT / AI";
    meTitle.innerText = "Administrator Sistem";
    meDesc.innerText = "Pengelola Dokumen & Monitoring";
    menuManajer.forEach(el => el.style.display = "flex");
    menuAdmin.forEach(el => el.style.display = "flex");
  }
}

// --------------------------------------------------------------------------- Chat RAG & Sitasi
async function sendChat() {
  const input = document.getElementById("input");
  const text = input.value.trim();
  if (!text) return;
  input.value = "";

  appendMessage("user", text);
  const loadingId = appendLoading();

  try {
    const res = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message: text, session_id: sessionId, role: currentRole })
    });
    const data = await res.json();
    removeLoading(loadingId);

    appendAssistantMessage(data);
  } catch (err) {
    removeLoading(loadingId);
    appendMessage("bot", "Terjadi kesalahan saat menghubungi server asisten.");
  }
}

function quickAsk(q) {
  document.getElementById("input").value = q;
  sendChat();
}

function appendMessage(sender, text) {
  const log = document.getElementById("log");
  const div = document.createElement("div");
  div.className = `msg ${sender}`;
  div.innerHTML = `<div class="b">${escapeHtml(text)}</div>`;
  log.appendChild(div);
  log.scrollTop = log.scrollHeight;
}

function appendAssistantMessage(data) {
  const log = document.getElementById("log");
  const div = document.createElement("div");
  div.className = "msg bot";

  let bodyHtml = formatAnswerWithCitations(data.answer);

  // Tambahkan bar sitasi dokumen di bawah bila ada
  if (data.citations && data.citations.length > 0) {
    bodyHtml += `<div style="margin-top:10px; border-top:1px dashed #cbd5e1; padding-top:6px; font-size:12px; color:#475569;">
      <b>Referensi Sumber Resmi:</b> `;
    data.citations.forEach(c => {
      bodyHtml += `<a class="citation-tag" onclick="showCitationDetail('${c}')">${c}</a>`;
    });
    bodyHtml += `</div>`;
  }

  // Tombol rating jempol atas / jempol bawah
  const ratingHtml = `
    <div class="rating-bar" id="rate-bar-${data.session_id}">
      <span style="font-size:12px; color:#64748b; margin-right:4px;">Apakah jawaban ini membantu?</span>
      <button class="rating-btn" onclick="submitRating('${data.session_id}', 1, this)">👍 Membantu</button>
      <button class="rating-btn" onclick="submitRating('${data.session_id}', -1, this)">👎 Kurang Tepat</button>
    </div>
  `;

  div.innerHTML = `<div class="b">${bodyHtml}${ratingHtml}</div>`;
  log.appendChild(div);
  log.scrollTop = log.scrollHeight;
}

function appendLoading() {
  const log = document.getElementById("log");
  const id = "load_" + Date.now();
  const div = document.createElement("div");
  div.className = "msg bot loading";
  div.id = id;
  div.innerHTML = `<div class="b" style="color:#64748b;"><i>Mengetik jawaban berdasarkan dokumen SOP...</i></div>`;
  log.appendChild(div);
  log.scrollTop = log.scrollHeight;
  return id;
}

function removeLoading(id) {
  const el = document.getElementById(id);
  if (el) el.remove();
}

function formatAnswerWithCitations(text) {
  if (!text) return "";
  // Ubah [KODE, Bagian N] menjadi tombol klik interaktif
  let html = escapeHtml(text);
  html = html.replace(/\[([A-Z0-9-]+,\s*Bagian\s*\d+)\]/g, (match, p1) => {
    return `<a class="citation-tag" onclick="showCitationDetail('[${p1}]')">[${p1}]</a>`;
  });
  return html.replace(/\n/g, "<br>");
}

function escapeHtml(str) {
  return (str || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#039;");
}

// --------------------------------------------------------------------------- Modal Sitasi Detail
async function showCitationDetail(sitasi) {
  const modal = document.getElementById("citation-modal");
  const title = document.getElementById("modal-title");
  const content = document.getElementById("modal-content");

  title.innerText = `Memuat ${sitasi}...`;
  content.innerText = "Sedang mengambil kutipan dokumen...";
  modal.style.display = "flex";

  try {
    const res = await fetch(`/api/chunk-detail?sitasi=${encodeURIComponent(sitasi)}`);
    if (!res.ok) throw new Error("Gagal memuat dokumen");
    const data = await res.json();
    title.innerText = `${data.sitasi} - ${data.judul_bagian} (${data.nama_file})`;
    content.innerText = data.isi;
  } catch (err) {
    title.innerText = "Referensi Dokumen";
    content.innerText = `Gagal memuat potongan untuk sitasi ${sitasi}.`;
  }
}

function closeCitationModal() {
  document.getElementById("citation-modal").style.display = "none";
}

// --------------------------------------------------------------------------- Rating Pengguna
async function submitRating(sessId, score, btnEl) {
  try {
    await fetch("/api/rating", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ session_id: sessId, rating: score })
    });
    const parent = btnEl.parentElement;
    parent.innerHTML = `<span style="color:#16a34a; font-size:12px; font-weight:600;">✓ Terima kasih atas penilaian Anda!</span>`;
  } catch (err) {
    alert("Gagal menyimpan rating.");
  }
}

// --------------------------------------------------------------------------- Tab 2: Agent Tools
async function runToolSchedule() {
  const vessel = document.getElementById("tool-vessel").value.trim();
  if (!vessel) return alert("Harap isi kode atau nama kapal.");
  quickAsk(`cek jadwal kapal ${vessel}`);
  switchTab("chat");
}

async function runToolDelay() {
  const vessel = document.getElementById("tool-vessel").value.trim();
  const delay = document.getElementById("tool-delay").value.trim();
  if (!vessel) return alert("Harap isi kode atau nama kapal.");
  let q = `${vessel} terlambat`;
  if (delay) q += ` ${delay} jam`;
  q += ", apa tindakannya dan bagaimana dampaknya ke jadwal lain?";
  quickAsk(q);
  switchTab("chat");
}

async function runToolDraftNotif() {
  const vessel = document.getElementById("tool-notif-vessel").value.trim();
  const delay = document.getElementById("tool-notif-delay").value.trim();
  if (!vessel) return alert("Harap isi kode atau nama kapal.");
  let q = `buat draf notifikasi pelanggan untuk kapal ${vessel}`;
  if (delay) q += ` keterlambatan ${delay} jam`;
  quickAsk(q);
  switchTab("chat");
}

// --------------------------------------------------------------------------- Tab 3: Laporan Harian
async function loadDailyReport() {
  const tbody = document.getElementById("report-table-body");
  tbody.innerHTML = `<tr><td colspan="6" style="text-align:center;">Memuat data laporan...</td></tr>`;

  try {
    const res = await fetch("/api/reports/daily");
    const data = await res.json();

    document.getElementById("rep-total").innerText = data.ringkasan_armada.total_kapal_terjadwal;
    document.getElementById("rep-berlayar").innerText = data.ringkasan_armada.status_armada.Berlayar || 0;
    document.getElementById("rep-sandar").innerText = data.ringkasan_armada.status_armada.Sandar || 0;
    document.getElementById("rep-delay").innerText = data.ringkasan_armada.terlambat;

    const topikDiv = document.getElementById("rep-topik-list");
    const topiks = data.ringkasan_asisten.topik_pertanyaan_terbanyak || [];
    if (topiks.length === 0) {
      topikDiv.innerHTML = "Belum ada riwayat topik pertanyaan.";
    } else {
      topikDiv.innerHTML = topiks.map(t => `<div>• <b>${t.topik}</b> (${t.jumlah} pertanyaan)</div>`).join("");
    }

    if (!data.kapal_terlambat || data.kapal_terlambat.length === 0) {
      tbody.innerHTML = `<tr><td colspan="6" style="text-align:center; color:#16a34a;">Semua kapal saat ini tepat waktu.</td></tr>`;
      return;
    }

    let rowsHtml = "";
    data.kapal_terlambat.forEach(k => {
      let badgeClass = "badge-ringan";
      if (k.klasifikasi === "sedang") badgeClass = "badge-sedang";
      if (k.klasifikasi === "berat") badgeClass = "badge-berat";

      rowsHtml += `<tr>
        <td><b>${k.kode_kapal}</b></td>
        <td>${k.nama_kapal}</td>
        <td>${k.rute}</td>
        <td style="color:#dc2626; font-weight:600;">+${k.delay_jam} Jam</td>
        <td><span class="status-badge ${badgeClass}">${k.klasifikasi.toUpperCase()}</span></td>
        <td>${k.eta}</td>
      </tr>`;
    });
    tbody.innerHTML = rowsHtml;
  } catch (err) {
    tbody.innerHTML = `<tr><td colspan="6" style="text-align:center; color:#dc2626;">Gagal memuat laporan harian.</td></tr>`;
  }
}

// --------------------------------------------------------------------------- Tab 4: Kelola Dokumen
async function loadDocuments() {
  const tbody = document.getElementById("docs-table-body");
  tbody.innerHTML = `<tr><td colspan="4" style="text-align:center;">Memuat daftar dokumen...</td></tr>`;

  try {
    const res = await fetch("/api/documents");
    const data = await res.json();

    if (!data || data.length === 0) {
      tbody.innerHTML = `<tr><td colspan="4" style="text-align:center;">Belum ada dokumen.</td></tr>`;
      return;
    }

    let rowsHtml = "";
    data.forEach(d => {
      const isProtected = ["sop_bongkar_muat.md", "sop_keterlambatan_kapal.md", "faq_tarif_klaim.md", "aturan_pelabuhan.md"].includes(d.nama_file);
      rowsHtml += `<tr>
        <td><b>${d.nama_file}</b> ${isProtected ? '<small style="color:#64748b;">(Inti)</small>' : ''}</td>
        <td>${(d.ukuran_bytes / 1024).toFixed(1)} KB</td>
        <td>${d.terakhir_diubah}</td>
        <td>
          ${isProtected ? '<span style="color:#94a3b8; font-size:12px;">Terkunci</span>' :
            `<button onclick="deleteDoc('${d.nama_file}')" style="background:#dc2626; color:#fff; border:none; padding:4px 8px; border-radius:4px; cursor:pointer; font-size:12px;">Hapus</button>`}
        </td>
      </tr>`;
    });
    tbody.innerHTML = rowsHtml;
  } catch (err) {
    tbody.innerHTML = `<tr><td colspan="4" style="text-align:center; color:#dc2626;">Gagal memuat dokumen.</td></tr>`;
  }
}

async function uploadDocument() {
  const fileInput = document.getElementById("doc-upload-file");
  const statusDiv = document.getElementById("upload-status");
  if (!fileInput.files || fileInput.files.length === 0) return alert("Pilih file terlebih dahulu.");

  const file = fileInput.files[0];
  const formData = new FormData();
  formData.append("file", file);

  statusDiv.innerHTML = `<span style="color:#0284c7;">Mengunggah dan memindai keamanan file...</span>`;

  try {
    const res = await fetch("/api/documents/upload", {
      method: "POST",
      body: formData
    });
    const result = await res.json();
    if (!res.ok) {
      statusDiv.innerHTML = `<span style="color:#dc2626;">❌ ${result.detail || "Upload gagal"}</span>`;
    } else {
      statusDiv.innerHTML = `<span style="color:#16a34a;">✓ ${result.pesan}</span>`;
      fileInput.value = "";
      loadDocuments();
    }
  } catch (err) {
    statusDiv.innerHTML = `<span style="color:#dc2626;">❌ Terjadi kesalahan jaringan.</span>`;
  }
}

async function deleteDoc(filename) {
  if (!confirm(`Hapus dokumen '${filename}'?`)) return;
  try {
    const res = await fetch(`/api/documents/${filename}`, { method: "DELETE" });
    const data = await res.json();
    alert(data.pesan);
    loadDocuments();
  } catch (err) {
    alert("Gagal menghapus dokumen.");
  }
}

// --------------------------------------------------------------------------- Tab 5: Dashboard Metrik
async function loadMetrics() {
  try {
    const res = await fetch("/api/metrics");
    const data = await res.json();

    document.getElementById("met-requests").innerText = data.requests || 0;
    document.getElementById("met-p95").innerText = `${data.llm.latency_p95_ms || 0} ms`;
    document.getElementById("met-injeksi").innerText = data.injeksi_diblokir || 0;
    document.getElementById("met-rating").innerText = `${data.ratings.kepuasan_persen || 0}% (${data.ratings.positif}👍 / ${data.ratings.negatif}👎)`;

    document.getElementById("met-token-in").innerText = (data.llm.tokens_in || 0).toLocaleString();
    document.getElementById("met-token-out").innerText = (data.llm.tokens_out || 0).toLocaleString();
    document.getElementById("met-llm-calls").innerText = data.llm.calls || 0;

    const gDiv = document.getElementById("met-guardrail-list");
    const gEntries = Object.entries(data.guardrails || {});
    if (gEntries.length === 0) {
      gDiv.innerHTML = "Belum ada pelanggaran guardrail tercatat.";
    } else {
      gDiv.innerHTML = gEntries.map(([k, v]) => `<div>• <b>${k}</b>: ${v} kali</div>`).join("");
    }
  } catch (err) {
    console.error("Gagal memuat metrik:", err);
  }
}

// Inisialisasi awal saat halaman dibuka
document.addEventListener("DOMContentLoaded", () => {
  changeRole("staf");
});
