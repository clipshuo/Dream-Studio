#!/usr/bin/env python3
"""Serveur MCP : images Nano Banana (Vertex AI) + videos LTX-2.5 (ComfyUI) sur un pod RunPod.

Version provisoire installee par ltx.sh. Les graphes suivent les modeles officiels
ComfyUI "video_ltx2_5_t2v" et "video_ltx2_5_i2v" (deux etapes, avec son).
"""
import asyncio, json, os, re, time, uuid
from pathlib import Path

import httpx
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.responses import FileResponse, PlainTextResponse

COMFYUI_URL = os.environ.get("COMFYUI_URL", "http://127.0.0.1:7860")
GOOGLE_CLOUD_PROJECT = os.environ.get("GOOGLE_CLOUD_PROJECT", "")
GOOGLE_CLOUD_LOCATION = os.environ.get("GOOGLE_CLOUD_LOCATION", "global")
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-nano-banana-2.1")
MCP_PORT = int(os.environ.get("MCP_PORT", "8189"))
MCP_SECRET = os.environ.get("MCP_SECRET", "")
MCP_PUBLIC_URL = os.environ.get("MCP_PUBLIC_URL", f"http://127.0.0.1:{MCP_PORT}").rstrip("/")
OUTPUT_DIR = Path(os.environ.get("MCP_OUTPUT_DIR", "/root/mcp-output"))
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
# Le proxy RunPod coupe une requete sans reponse au bout de 100 s.
ATTENTE_MAX = int(os.environ.get("MCP_ATTENTE_MAX", "75"))

if not re.fullmatch(r"[A-Za-z0-9_-]{16,}", MCP_SECRET):
    raise SystemExit("MCP_SECRET absent ou trop court : lance le serveur avec 'ltx mcp'.")
BASE = f"/{MCP_SECRET}"

UNET = "ltx-2.5-22b-distilled-transformer-comfy-int8-convrot.safetensors"
CLIP = os.environ.get("LTX_CLIP", "gemma4-12b-with-proj-ltx-2.5-comfy-int8-convrot.safetensors")
VAE_VIDEO = "ltx-2.5-video-vae-bf16.safetensors"
VAE_AUDIO = "ltx-2.5-audio-vae-bf16.safetensors"
UPSCALER = "ltx-2.5-latent-spatial-upscaler-x2-bf16-1.0.safetensors"
NEGATIF = "pc game, console game, video game, cartoon, childish, ugly"
SIGMAS_1 = "1.0, 0.99375, 0.9875, 0.98125, 0.975, 0.909375, 0.725, 0.421875, 0.0"
SIGMAS_2 = "0.85, 0.7250, 0.4219, 0.0"
FPS = 24
# Largeur et hauteur multiples de 64 : l'etape 1 travaille a la moitie, en multiples de 32.
FORMATS = {"16:9": (1280, 704), "9:16": (704, 1280), "4:3": (1024, 768), "3:4": (768, 1024), "1:1": (960, 960)}
RATIOS_IMAGE = {"1:1", "2:3", "3:2", "3:4", "4:3", "4:5", "5:4", "9:16", "16:9", "21:9"}

mcp = MCPServer(
    "ltx-nano-banana",
    instructions=(
        "Images avec Nano Banana (credits Google Cloud) et videos avec LTX-2.5 sur le pod. "
        "Une video prend de une a plusieurs minutes : si un outil rend un job_id, appelle "
        "video_status(job_id) toutes les 30 secondes jusqu'au lien final."
    ),
)


def lien(nom: str) -> str:
    return f"{MCP_PUBLIC_URL}{BASE}/files/{nom}"


@mcp.custom_route(BASE + "/files/{nom}", methods=["GET"])
async def fichier(request):
    nom = request.path_params["nom"]
    chemin = OUTPUT_DIR / nom
    if not re.fullmatch(r"[A-Za-z0-9._-]+", nom) or not chemin.is_file():
        return PlainTextResponse("introuvable", status_code=404)
    return FileResponse(chemin)


_genai = None


def get_genai():
    global _genai
    if _genai is None:
        if not GOOGLE_CLOUD_PROJECT:
            raise RuntimeError("GOOGLE_CLOUD_PROJECT absent")
        if not os.environ.get("GOOGLE_APPLICATION_CREDENTIALS"):
            raise RuntimeError("GOOGLE_APPLICATION_CREDENTIALS absent : depose le fichier JSON du compte de service sur le pod puis relance 'ltx mcp'")
        from google import genai
        _genai = genai.Client(vertexai=True, project=GOOGLE_CLOUD_PROJECT or None, location=GOOGLE_CLOUD_LOCATION)
    return _genai


async def comfy_post(wf: dict) -> str:
    async with httpx.AsyncClient(timeout=30) as c:
        r = await c.post(f"{COMFYUI_URL}/api/prompt", json={"prompt": wf, "client_id": "ltx-mcp"})
        if r.status_code >= 400:
            raise RuntimeError(f"ComfyUI a refuse le workflow ({r.status_code}) : {r.text[:1500]}")
        return r.json()["prompt_id"]


async def comfy_etat(job_id: str) -> tuple[str, str]:
    """Rend (etat, detail) avec etat = termine, erreur, en_cours ou inconnu."""
    async with httpx.AsyncClient(timeout=20) as c:
        r = await c.get(f"{COMFYUI_URL}/api/history/{job_id}")
        r.raise_for_status()
        e = r.json().get(job_id)
        if e is None:
            q = (await c.get(f"{COMFYUI_URL}/api/queue")).json()
            for cle, texte in (("queue_running", "generation en cours"), ("queue_pending", "en file d'attente")):
                if any(len(x) > 1 and x[1] == job_id for x in q.get(cle, [])):
                    return "en_cours", texte
            return "inconnu", "tache introuvable (ComfyUI a peut-etre redemarre)"
        st = e.get("status", {})
        if st.get("status_str") == "error":
            msg = ""
            for m in st.get("messages", []):
                if m and m[0] == "execution_error":
                    d = m[1]
                    msg = f"{d.get('node_type', '?')} : {d.get('exception_message', '')}".strip()
            return "erreur", msg[:1500] or json.dumps(st)[:1500]
        if not st.get("completed"):
            return "en_cours", "generation en cours"
        for sortie in e.get("outputs", {}).values():
            # SaveVideo range son fichier sous la cle "images" (avec animated = true).
            for cle in ("images", "videos", "gifs"):
                for v in sortie.get(cle, []):
                    nom = v.get("filename", "")
                    if not nom.lower().endswith((".mp4", ".webm", ".mov", ".mkv")):
                        continue
                    local = OUTPUT_DIR / Path(nom).name
                    if not local.exists():
                        rr = await c.get(f"{COMFYUI_URL}/api/view", timeout=300, params={
                            "filename": nom, "subfolder": v.get("subfolder", ""), "type": v.get("type", "output")})
                        rr.raise_for_status()
                        local.write_bytes(rr.content)
                    return "termine", f"Video : {lien(local.name)}\nFichier sur le pod : {local} ({local.stat().st_size / 1e6:.1f} Mo)"
        return "erreur", "tache terminee sans fichier video"


async def attendre(job_id: str, budget: float) -> str:
    fin = time.monotonic() + max(budget, 0)
    while True:
        etat, detail = await comfy_etat(job_id)
        if etat == "termine":
            return detail
        if etat in ("erreur", "inconnu"):
            return f"Erreur : {detail}"
        if time.monotonic() >= fin:
            return (f"En cours ({detail}). job_id = {job_id}\n"
                    f"Appelle video_status(\"{job_id}\") dans 30 secondes pour obtenir le lien.")
        await asyncio.sleep(3)


def graphe(prompt: str, largeur: int, hauteur: int, images: int, seed: int, image: str | None = None) -> dict:
    largeur = max(256, min(1920, round(largeur / 64) * 64))
    hauteur = max(256, min(1920, round(hauteur / 64) * 64))
    images = max(9, min(481, ((int(images) - 1) // 8) * 8 + 1))
    if seed < 0:
        seed = int.from_bytes(os.urandom(6), "big")
    g = {
        "unet": {"class_type": "UNETLoader", "inputs": {"unet_name": UNET, "weight_dtype": "default"}},
        "clip": {"class_type": "CLIPLoader", "inputs": {"clip_name": CLIP, "type": "ltxv", "device": "default"}},
        "vae": {"class_type": "VAELoader", "inputs": {"vae_name": VAE_VIDEO}},
        "vae_audio": {"class_type": "VAELoader", "inputs": {"vae_name": VAE_AUDIO}},
        "upscaler": {"class_type": "LatentUpscaleModelLoader", "inputs": {"model_name": UPSCALER}},
        "positif": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["clip", 0]}},
        "negatif": {"class_type": "CLIPTextEncode", "inputs": {"text": NEGATIF, "clip": ["clip", 0]}},
        "cond": {"class_type": "LTXVConditioning", "inputs": {"positive": ["positif", 0], "negative": ["negatif", 0], "frame_rate": float(FPS)}},
        "latent_video": {"class_type": "EmptyLTXVLatentVideo", "inputs": {"width": largeur // 2, "height": hauteur // 2, "length": images, "batch_size": 1}},
        "latent_audio": {"class_type": "LTXVEmptyLatentAudio", "inputs": {"frames_number": images, "frame_rate": FPS, "batch_size": 1, "audio_vae": ["vae_audio", 0]}},
        "guider": {"class_type": "LTXVDualCFGGuider", "inputs": {"model": ["unet", 0], "positive": ["cond", 0], "negative": ["cond", 1], "video_cfg": 1.0, "audio_cfg": 1.0}},
        "sampler": {"class_type": "KSamplerSelect", "inputs": {"sampler_name": "euler_ancestral"}},
        "sigmas_1": {"class_type": "ManualSigmas", "inputs": {"sigmas": SIGMAS_1}},
        "sigmas_2": {"class_type": "ManualSigmas", "inputs": {"sigmas": SIGMAS_2}},
        "bruit_1": {"class_type": "RandomNoise", "inputs": {"noise_seed": seed}},
        "bruit_2": {"class_type": "RandomNoise", "inputs": {"noise_seed": 42}},
        "av_1": {"class_type": "LTXVConcatAVLatent", "inputs": {"video_latent": ["latent_video", 0], "audio_latent": ["latent_audio", 0]}},
        "etape_1": {"class_type": "SamplerCustomAdvanced", "inputs": {"noise": ["bruit_1", 0], "guider": ["guider", 0], "sampler": ["sampler", 0], "sigmas": ["sigmas_1", 0], "latent_image": ["av_1", 0]}},
        "sep_1": {"class_type": "LTXVSeparateAVLatent", "inputs": {"av_latent": ["etape_1", 0]}},
        "agrandi": {"class_type": "LTXVLatentUpsampler", "inputs": {"samples": ["sep_1", 0], "upscale_model": ["upscaler", 0], "vae": ["vae", 0]}},
        "av_2": {"class_type": "LTXVConcatAVLatent", "inputs": {"video_latent": ["agrandi", 0], "audio_latent": ["sep_1", 1]}},
        "etape_2": {"class_type": "SamplerCustomAdvanced", "inputs": {"noise": ["bruit_2", 0], "guider": ["guider", 0], "sampler": ["sampler", 0], "sigmas": ["sigmas_2", 0], "latent_image": ["av_2", 0]}},
        "sep_2": {"class_type": "LTXVSeparateAVLatent", "inputs": {"av_latent": ["etape_2", 0]}},
        "decode": {"class_type": "VAEDecodeTiled", "inputs": {"samples": ["sep_2", 0], "vae": ["vae", 0], "tile_size": 512, "overlap": 64, "temporal_size": 64, "temporal_overlap": 16}},
        "decode_audio": {"class_type": "LTXVAudioVAEDecode", "inputs": {"samples": ["sep_2", 1], "audio_vae": ["vae_audio", 0]}},
        "video": {"class_type": "CreateVideo", "inputs": {"images": ["decode", 0], "audio": ["decode_audio", 0], "fps": float(FPS)}},
        "sauver": {"class_type": "SaveVideo", "inputs": {"video": ["video", 0], "filename_prefix": "ltx_mcp", "format": "auto", "format.codec": "auto"}},
    }
    if image:
        g["image"] = {"class_type": "LoadImage", "inputs": {"image": image}}
        g["image_taille"] = {"class_type": "ImageScale", "inputs": {"image": ["image", 0], "upscale_method": "lanczos", "width": largeur, "height": hauteur, "crop": "center"}}
        g["image_prep"] = {"class_type": "LTXVPreprocess", "inputs": {"image": ["image_taille", 0], "img_compression": 18}}
        g["i2v_1"] = {"class_type": "LTXVImgToVideoInplace", "inputs": {"vae": ["vae", 0], "image": ["image_prep", 0], "latent": ["latent_video", 0], "strength": 0.7, "bypass": False}}
        g["i2v_2"] = {"class_type": "LTXVImgToVideoInplace", "inputs": {"vae": ["vae", 0], "image": ["image_prep", 0], "latent": ["agrandi", 0], "strength": 1.0, "bypass": False}}
        g["av_1"]["inputs"]["video_latent"] = ["i2v_1", 0]
        g["av_2"]["inputs"]["video_latent"] = ["i2v_2", 0]
    return g


def trouver_image(image: str) -> Path | None:
    """Accepte un nom de fichier rendu par generate_image, son lien, ou un chemin du dossier de sortie."""
    nom = Path(image.split("?")[0]).name
    if not re.fullmatch(r"[A-Za-z0-9._-]+\.(png|jpg|jpeg|webp)", nom, re.I):
        return None
    p = OUTPUT_DIR / nom
    return p if p.is_file() else None


@mcp.tool()
async def generate_image(prompt: str, aspect_ratio: str = "16:9", style: str = "") -> str:
    """Generate an image with Nano Banana (Gemini on Vertex AI). Costs Google Cloud credits.
    aspect_ratio: 1:1, 2:3, 3:2, 3:4, 4:3, 4:5, 5:4, 9:16, 16:9 or 21:9. Returns a link and a file name."""
    if aspect_ratio not in RATIOS_IMAGE:
        return f"Erreur : aspect_ratio doit etre parmi {sorted(RATIOS_IMAGE)}"
    texte = f"{style} style: {prompt}" if style else prompt
    try:
        from google.genai import types
        r = await get_genai().aio.models.generate_content(
            model=GEMINI_MODEL, contents=texte,
            config=types.GenerateContentConfig(
                response_modalities=["TEXT", "IMAGE"],
                image_config=types.ImageConfig(aspect_ratio=aspect_ratio)))
        dit = []
        for cand in r.candidates or []:
            for p in (cand.content.parts if cand.content else None) or []:
                if p.inline_data and p.inline_data.data:
                    ext = "png" if "png" in (p.inline_data.mime_type or "") else "jpg"
                    f = OUTPUT_DIR / f"img_{uuid.uuid4().hex[:10]}.{ext}"
                    f.write_bytes(p.inline_data.data)
                    return f"Image : {lien(f.name)}\nNom du fichier (a passer a image_to_video) : {f.name}"
                if p.text:
                    dit.append(p.text)
        return "Erreur : pas d'image dans la reponse. " + " ".join(dit)[:500]
    except Exception as e:
        return f"Erreur : {e}"


@mcp.tool()
async def generate_video(prompt: str, aspect_ratio: str = "16:9", seconds: float = 5, seed: int = -1) -> str:
    """Generate a video with sound from text using LTX-2.5 (24 fps, about 1280x704 in 16:9).
    aspect_ratio: 16:9, 9:16, 4:3, 3:4 or 1:1. seconds: 1 to 20. Describe the shot, the motion, the camera
    and the sound in one detailed paragraph. Returns a link, or a job_id to poll with video_status."""
    try:
        w, h = FORMATS.get(aspect_ratio, FORMATS["16:9"])
        job = await comfy_post(graphe(prompt, w, h, round(seconds * FPS) + 1, seed))
        return await attendre(job, ATTENTE_MAX)
    except Exception as e:
        return f"Erreur : {e}"


@mcp.tool()
async def image_to_video(image: str, prompt: str, aspect_ratio: str = "16:9", seconds: float = 5, seed: int = -1) -> str:
    """Animate an image into a video with sound using LTX-2.5. image: the file name or link returned by
    generate_image. The image becomes the first frame: describe what moves, the camera and the sound.
    Use the same aspect_ratio as the image. Returns a link, or a job_id to poll with video_status."""
    debut = time.monotonic()
    try:
        src = trouver_image(image)
        if src is None:
            return f"Erreur : image introuvable ({image}). Donne le nom rendu par generate_image."
        async with httpx.AsyncClient(timeout=60) as c:
            r = await c.post(f"{COMFYUI_URL}/api/upload/image",
                             files={"image": (src.name, src.read_bytes())}, data={"overwrite": "true"})
            r.raise_for_status()
            nom = r.json().get("name", src.name)
        w, h = FORMATS.get(aspect_ratio, FORMATS["16:9"])
        job = await comfy_post(graphe(prompt, w, h, round(seconds * FPS) + 1, seed, image=nom))
        return await attendre(job, ATTENTE_MAX - (time.monotonic() - debut))
    except Exception as e:
        return f"Erreur : {e}"


@mcp.tool()
async def create_video_from_prompt(prompt: str, image_prompt: str = "", video_prompt: str = "", aspect_ratio: str = "16:9", seconds: float = 5) -> str:
    """Full pipeline: generate a still with Nano Banana, then animate it with LTX-2.5.
    aspect_ratio: 16:9, 9:16, 4:3, 3:4 or 1:1. Returns the image link and the video link or a job_id."""
    debut = time.monotonic()
    if aspect_ratio not in FORMATS:
        return f"Erreur : aspect_ratio doit etre parmi {sorted(FORMATS)}"
    ir = await generate_image(image_prompt or f"A cinematic still frame: {prompt}", aspect_ratio=aspect_ratio, style="photorealistic")
    if ir.startswith("Erreur"):
        return f"Image en echec. {ir}"
    nom = ir.rsplit(": ", 1)[-1].strip()
    try:
        src = trouver_image(nom)
        async with httpx.AsyncClient(timeout=60) as c:
            r = await c.post(f"{COMFYUI_URL}/api/upload/image",
                             files={"image": (src.name, src.read_bytes())}, data={"overwrite": "true"})
            r.raise_for_status()
            charge = r.json().get("name", src.name)
        w, h = FORMATS[aspect_ratio]
        job = await comfy_post(graphe(video_prompt or prompt, w, h, round(seconds * FPS) + 1, -1, image=charge))
        vr = await attendre(job, ATTENTE_MAX - (time.monotonic() - debut))
    except Exception as e:
        vr = f"Erreur : {e}"
    return f"{ir}\n{vr}"


@mcp.tool()
async def video_status(job_id: str) -> str:
    """Check a video job started by generate_video, image_to_video or create_video_from_prompt.
    Returns the video link when it is finished."""
    if not re.fullmatch(r"[A-Za-z0-9-]{8,64}", job_id):
        return "Erreur : job_id invalide"
    try:
        return await attendre(job_id, 45)
    except Exception as e:
        return f"Erreur : {e}"


@mcp.tool()
async def check_status() -> str:
    """Check that ComfyUI and the GPU are ready, and how many jobs are queued."""
    try:
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.get(f"{COMFYUI_URL}/api/system_stats")
            r.raise_for_status()
            g = (r.json().get("devices") or [{}])[0]
            q = (await c.get(f"{COMFYUI_URL}/api/queue")).json()
            return (f"ComfyUI OK\n  GPU : {g.get('name', '?')}\n"
                    f"  VRAM : {g.get('vram_total', 0) / 1e9:.1f} Go au total, {g.get('vram_free', 0) / 1e9:.1f} Go libres\n"
                    f"  Taches : {len(q.get('queue_running', []))} en cours, {len(q.get('queue_pending', []))} en attente\n"
                    f"  Modele d'images : {GEMINI_MODEL}")
    except Exception as e:
        return f"ComfyUI injoignable : {e}"


if __name__ == "__main__":
    mcp.run(
        transport="streamable-http", host="0.0.0.0", port=MCP_PORT,
        streamable_http_path=BASE + "/mcp", json_response=True, stateless_http=True,
        # Le serveur est derriere le proxy RunPod : c'est le chemin secret qui protege l'acces.
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
