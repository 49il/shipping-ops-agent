"""Entrypoint untuk Hugging Face Spaces (Gradio SDK).

File ini menjalankan aplikasi FastAPI Shipping Ops Agent dan membungkusnya
ke dalam Gradio Interface agar otomatis aktif di Cloud Hugging Face.
"""
import gradio as gr
from app.main import app as fastapi_app

# Pasang Web UI bawaan ke root route jika diakses via iframe HF
with gr.Blocks(title="Shipping Ops Agent") as demo:
    gr.HTML(
        """
        <div style="text-align: center; padding: 20px;">
            <h2>🚢 Shipping Ops Agent - Salam Pacific Indonesia Lines (Demo)</h2>
            <p>Agent AI Operasional Pelayaran Peti Kemas dengan Enterprise Guardrails, PII Masking, dan Human-in-the-Loop.</p>
            <p><a href="/ui" target="_blank" style="display: inline-block; padding: 12px 24px; background: #0d6a40; color: white; border-radius: 8px; text-decoration: none; font-weight: bold;">
                👉 Buka Antarmuka Web Lengkap (/ui)
            </a></p>
        </div>
        <iframe src="/ui" style="width: 100%; height: 850px; border: 1px solid #e5e7eb; border-radius: 12px;"></iframe>
        """
    )

# Mount FastAPI app ke Gradio
app = gr.mount_gradio_app(fastapi_app, demo, path="/")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=7860)
