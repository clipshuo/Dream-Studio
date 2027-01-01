#!/usr/bin/env python3
"""Dream-Studio MCP : de l'idee au film.

Chaine complete pilotee par une IA (Claude) :
  idee/script -> plans (storyboard) -> images (Nano Banana, Vertex AI)
  -> animation de chaque plan (LTX-2.5 via ComfyUI) -> montage (ffmpeg).

Les generations longues tournent en tache de fond : l'outil rend la main tout
de suite et l'IA suit l'avancement avec project_status / job_status.
Tout est ecrit sur disque (project.json) : un redemarrage ne perd rien.

Compatible avec le SDK mcp 1.x (FastMCP) et 2.x (MCPServer).
Sert a la fois SSE (/sse) et Streamable HTTP (/mcp) sur le meme port.
"""
import asyncio
import inspect
import io
import json
import os
import re
import shutil
import time
import unicodedata
import uuid
from pathlib import Path
from urllib.parse import quote

import httpx

try:  # SDK mcp 1.x
    from mcp.server.fastmcp import FastMCP, Image
except (ImportError, ModuleNotFoundError):  # SDK mcp 2.x
    from mcp.server.mcpserver import MCPServer as FastMCP, Image

# ----------------------------------------------------------------- reglages
COMFYUI_URL = os.environ.get("COMFYUI_URL", "http://127.0.0.1:7860").rstrip("/")
GOOGLE_CLOUD_PROJECT = os.environ.get("GOOGLE_CLOUD_PROJECT", "")
GOOGLE_CLOUD_LOCATION = os.environ.get("GOOGLE_CLOUD_LOCATION", "global")
# Modeles d'image essayes dans l'ordre (le suivant sert si le premier n'existe pas dans le projet).
IMAGE_MODELS = [m.strip() for m in os.environ.get(
    "GEMINI_IMAGE_MODEL", os.environ.get("GEMINI_MODEL", "gemini-3.1-flash-image,gemini-2.5-flash-image")
).split(",") if m.strip()]
TEXT_MODEL = os.environ.get("GEMINI_TEXT_MODEL", "gemini-2.5-flash")
IMAGE_SIZE = os.environ.get("GEMINI_IMAGE_SIZE", "")  # ex. "2K" (modeles Pro), vide = defaut
MCP_HOST = os.environ.get("MCP_HOST", "0.0.0.0")
MCP_PORT = int(os.environ.get("MCP_PORT", "8189"))
# Chemin secret : si defini, tout est servi sous /<secret>/ (ex. https://.../<secret>/mcp).
SECRET = (os.environ.get("MCP_PATH") or os.environ.get("MCP_TOKEN") or "").strip("/")
PREFIX = f"/{SECRET}" if SECRET else ""
OUTPUT_DIR = Path(os.environ.get("MCP_OUTPUT_DIR", "/root/mcp-output"))
PROJECTS_DIR = OUTPUT_DIR / "projects"
WORKFLOWS_DIR = Path(os.environ.get("LTX_WORKFLOWS_DIR", str(Path(__file__).resolve().parent / "workflows")))
FPS = int(os.environ.get("LTX_FPS", "24"))
MAX_SECONDS = float(os.environ.get("LTX_MAX_SECONDS", "10"))
DEFAULT_STEPS = int(os.environ.get("LTX_STEPS", "8"))
VIDEO_TIMEOUT = int(os.environ.get("LTX_TIMEOUT", "1800"))
NEGATIVE = os.environ.get("LTX_NEGATIVE", "pc game, console game, video game, cartoon, childish, ugly")

# Taille finale de la video par format (multiples de 64, exiges par les workflows en deux etapes).
# Full HD par defaut : a 1280x704, l'etape 1 travaille en 640x352 et les visages derivent (teste le 2027-01-01).
DIMS = {"16:9": (1920, 1088), "9:16": (1088, 1920), "1:1": (1408, 1408), "4:3": (1664, 1280), "3:4": (1280, 1664)}
# Qualite "brouillon" : petite taille, pour essayer un mouvement ou un cadrage.
DIMS_BROUILLON = {"16:9": (1280, 704), "9:16": (704, 1280), "1:1": (960, 960), "4:3": (1024, 768), "3:4": (768, 1024)}
try:
    DIMS.update({k: tuple(v) for k, v in json.loads(os.environ.get("LTX_DIMS", "{}")).items()})
except Exception:
    pass
# Qualite video : "brouillon" (petite taille), "standard" (Full HD, deux etapes) ou "production"
# (Full HD, t2v_dfr/i2v_dfr, images cles de detail, plus lent).
QUALITES = ("brouillon", "standard", "production")
QUALITY = os.environ.get("LTX_QUALITY", "standard")
# En production seulement : etape 3 (upscaler temporel), sortie a 2 x fps.
TEMPORAL = os.environ.get("LTX_TEMPORAL", "0") == "1"
# Si defini, remplace le nom de l'encodeur de texte des workflows (ex. la version int8 sur une carte 24-32 Go).
TEXT_ENCODER = os.environ.get("LTX_TEXT_ENCODER", "")
VIDEO_EXT = (".mp4", ".webm", ".mov", ".mkv")
IMAGE_EXT = (".png", ".jpg", ".jpeg", ".webp")
# Krea 2 (images tres realistes, sur le pod) : workflow API + styles.
KREA_WORKFLOW = Path(os.environ.get("KREA_WORKFLOW", str(WORKFLOWS_DIR / "krea2_turbo_realiste_api.json")))
KREA_STYLES = Path(os.environ.get("KREA_STYLES", str(WORKFLOWS_DIR / "styles.json")))

PROJECTS_DIR.mkdir(parents=True, exist_ok=True)


def public_base() -> str:
    u = os.environ.get("MCP_PUBLIC_URL", "").rstrip("/")
    if u:
        return u
    pod = os.environ.get("RUNPOD_POD_ID", "")
    return f"https://{pod}-{MCP_PORT}.proxy.runpod.net" if pod else f"http://localhost:{MCP_PORT}"


def link(path) -> str:
    """Lien cliquable vers un fichier produit (sert /files/...)."""
    try:
        rel = Path(path).resolve().relative_to(OUTPUT_DIR.resolve())
    except Exception:
        return str(path)
    return f"{public_base()}{PREFIX}/files/{quote(str(rel))}"


# ----------------------------------------------------------------- projets
def slug(s: str) -> str:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:40] or "film"


def pdir(pid: str) -> Path:
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,60}", pid or ""):
        raise ValueError(f"identifiant de projet invalide : {pid!r}")
    return PROJECTS_DIR / pid


def load(pid: str) -> dict:
    f = pdir(pid) / "project.json"
    if not f.exists():
        raise ValueError(f"projet introuvable : {pid} (voir list_projects)")
    return json.loads(f.read_text(encoding="utf-8"))


def save(p: dict) -> None:
    d = pdir(p["id"])
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / "project.json.tmp"
    tmp.write_text(json.dumps(p, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(d / "project.json")


def get_shot(p: dict, n: int) -> dict:
    for s in p["shots"]:
        if s["n"] == n:
            return s
    raise ValueError(f"plan {n} introuvable (plans : {[s['n'] for s in p['shots']]})")


def clamp_seconds(x) -> float:
    try:
        x = float(x)
    except Exception:
        x = 4.0
    return max(1.0, min(MAX_SECONDS, x))


def frames_for(seconds: float) -> int:
    return max(1, round(seconds * FPS / 8)) * 8 + 1


def clean_shots(shots: list, default_seconds: float = 4.0) -> list:
    out = []
    for i, s in enumerate(shots, 1):
        if not isinstance(s, dict):
            raise ValueError(f"plan {i} : un objet est attendu")
        ip = str(s.get("image_prompt") or s.get("image") or "").strip()
        mp = str(s.get("motion_prompt") or s.get("video_prompt") or s.get("motion") or "").strip()
        if not ip:
            raise ValueError(f"plan {i} : image_prompt manquant")
        out.append({
            "n": i,
            "title": str(s.get("title") or f"Plan {i}").strip(),
            "image_prompt": ip,
            "motion_prompt": mp or ip,
            "seconds": clamp_seconds(s.get("seconds", default_seconds)),
            "characters": [str(c) for c in (s.get("characters") or [])],
            "image": None, "video": None, "error": None, "seed": None,
        })
    return out


def describe(p: dict) -> str:
    L = [f"Projet {p['id']} : {p['title']}  [{p['aspect_ratio']}, qualite {p.get('quality', 'standard')}]",
         f"Style : {p.get('style') or '(aucun)'} ; images : {p.get('image_engine', 'auto')}"
         f"{' / ' + p['photo_style'] if p.get('photo_style') else ''}"]
    if p.get("characters"):
        L.append("Personnages : " + ", ".join(
            f"{c['name']}{' (reference prete)' if c.get('ref_image') else ''}" for c in p["characters"]))
    for s in p["shots"]:
        st = "video prete" if s.get("video") else "image prete" if s.get("image") else "a faire"
        L.append(f"  Plan {s['n']} ({s['seconds']:g} s) {s['title']} : {st}")
        if s.get("image"):
            L.append(f"      image : {link(s['image'])}")
        if s.get("video"):
            L.append(f"      video : {link(s['video'])}")
        if s.get("error"):
            L.append(f"      ERREUR : {s['error']}")
    if not p["shots"]:
        L.append("  Aucun plan : appelle set_storyboard ou draft_storyboard.")
    if p.get("film"):
        L.append(f"FILM : {link(p['film'])}")
    total = sum(s["seconds"] for s in p["shots"])
    L.append(f"Duree prevue : {total:g} s")
    j = running_job(p["id"])
    if j:
        L.append(f"Tache en cours : {j['id']} ({j['kind']}) : {j['step']}")
    return "\n".join(L)


# ----------------------------------------------------------------- taches de fond
JOBS: dict = {}
_TASKS: set = set()


def running_job(pid: str):
    for j in JOBS.values():
        if j["project"] == pid and j["state"] == "en cours":
            return j
    return None


def start_job(kind: str, pid: str, coro_fn) -> str:
    if pid and running_job(pid):
        j = running_job(pid)
        return (f"Une tache tourne deja sur ce projet : {j['id']} ({j['kind']}, {j['step']}). "
                f"Attends sa fin (project_status).")
    jid = uuid.uuid4().hex[:8]
    job = {"id": jid, "kind": kind, "project": pid, "state": "en cours", "step": "demarrage",
           "started": time.time(), "ended": None, "errors": [], "result": ""}
    JOBS[jid] = job

    async def runner():
        try:
            job["result"] = (await coro_fn(job)) or ""
            job["state"] = "terminee avec erreurs" if job["errors"] else "terminee"
        except Exception as e:  # noqa: BLE001
            job["errors"].append(f"{type(e).__name__}: {e}")
            job["state"] = "echouee"
        job["ended"] = time.time()
        job["step"] = "fin"

    t = asyncio.get_running_loop().create_task(runner())
    _TASKS.add(t)
    t.add_done_callback(_TASKS.discard)
    follow = f"project_status('{pid}')" if pid else f"job_status('{jid}')"
    return (f"Tache {jid} lancee ({kind}). Elle tourne en fond : rappelle {follow} "
            f"toutes les 30 a 60 secondes jusqu'a la fin.")


def job_text(j: dict) -> str:
    dur = int((j["ended"] or time.time()) - j["started"])
    L = [f"Tache {j['id']} ({j['kind']}) : {j['state']}, {dur} s, etape : {j['step']}"]
    L += [f"  erreur : {e}" for e in j["errors"]]
    if j["result"]:
        L.append(j["result"])
    return "\n".join(L)


# ----------------------------------------------------------------- Nano Banana (Vertex AI)
_genai = None


def get_genai():
    global _genai
    if _genai is None:
        from google import genai
        key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
        if key and not os.environ.get("GOOGLE_APPLICATION_CREDENTIALS"):
            _genai = genai.Client(api_key=key)
        else:
            _genai = genai.Client(vertexai=True, project=GOOGLE_CLOUD_PROJECT or None, location=GOOGLE_CLOUD_LOCATION)
    return _genai


def _mime(path: Path) -> str:
    return {"jpg": "image/jpeg", "jpeg": "image/jpeg", "webp": "image/webp"}.get(
        path.suffix.lower().lstrip("."), "image/png")


async def gen_image_bytes(prompt: str, aspect_ratio: str = "16:9", refs=()) -> bytes:
    """Genere une image. refs : chemins d'images de reference (personnages, decor)."""
    from google.genai import types
    parts = [types.Part.from_bytes(data=Path(r).read_bytes(), mime_type=_mime(Path(r))) for r in refs]
    parts.append(types.Part.from_text(text=prompt))
    ic = {"aspect_ratio": aspect_ratio}
    if IMAGE_SIZE:
        ic["image_size"] = IMAGE_SIZE
    cfg = types.GenerateContentConfig(response_modalities=["IMAGE"], image_config=types.ImageConfig(**ic))
    last = None
    for model in IMAGE_MODELS:
        for attempt in range(3):
            try:
                r = await get_genai().aio.models.generate_content(model=model, contents=parts, config=cfg)
                for c in r.candidates or []:
                    for p in (c.content.parts if c.content else None) or []:
                        if p.inline_data and p.inline_data.data:
                            return p.inline_data.data
                reason = getattr((r.candidates or [None])[0], "finish_reason", None)
                raise RuntimeError(f"aucune image renvoyee (raison : {reason}). Reformule le prompt.")
            except Exception as e:  # noqa: BLE001
                last = e
                msg = str(e)
                if "404" in msg or "NOT_FOUND" in msg:
                    break  # modele absent : on essaie le suivant
                if any(k in msg for k in ("429", "RESOURCE_EXHAUSTED", "500", "503", "UNAVAILABLE")) and attempt < 2:
                    await asyncio.sleep(5 * (attempt + 1))
                    continue
                raise
    raise RuntimeError(f"aucun modele d'image disponible parmi {IMAGE_MODELS} : {last}")


async def gen_text(prompt: str, as_json: bool = False) -> str:
    from google.genai import types
    cfg = types.GenerateContentConfig(response_mime_type="application/json") if as_json else None
    r = await get_genai().aio.models.generate_content(model=TEXT_MODEL, contents=prompt, config=cfg)
    return r.text or ""


# ----------------------------------------------------------------- ComfyUI / LTX-2.5
def load_workflow(name: str, params: dict) -> dict:
    f = WORKFLOWS_DIR / f"{name}.json"
    if not f.exists():
        raise RuntimeError(f"workflow manquant : {f}. Place {name}.json (format API ComfyUI) dans {WORKFLOWS_DIR}.")
    wf = json.loads(f.read_text(encoding="utf-8"))
    marks = {"{{" + k + "}}": v for k, v in params.items()}

    def sub(v):
        if isinstance(v, str):
            if v in marks:
                return marks[v]
            for m, val in marks.items():
                if m in v:
                    v = v.replace(m, str(val))
            return v
        if isinstance(v, list):
            return [sub(x) for x in v]
        if isinstance(v, dict):
            return {k: sub(x) for k, x in v.items()}
        return v

    wf = {k: sub(n) for k, n in wf.items() if isinstance(n, dict) and "class_type" in n}
    if TEXT_ENCODER:
        for n in wf.values():
            if n["class_type"] == "CLIPLoader" and "clip_name" in n.get("inputs", {}):
                n["inputs"]["clip_name"] = TEXT_ENCODER
    return wf


async def comfy_run(wf: dict, timeout: int = VIDEO_TIMEOUT, exts: tuple = VIDEO_EXT) -> bytes:
    """Envoie un workflow, attend la fin, renvoie les octets du fichier produit (video par defaut)."""
    async with httpx.AsyncClient(timeout=60) as c:
        r = await c.post(f"{COMFYUI_URL}/api/prompt", json={"prompt": wf, "client_id": "dream-studio-mcp"})
        if r.status_code >= 400:
            raise RuntimeError(f"ComfyUI refuse le workflow ({r.status_code}) : {r.text[:1500]}")
        pid = r.json()["prompt_id"]
        end = time.time() + timeout
        entry = None
        while time.time() < end:
            await asyncio.sleep(3)
            h = (await c.get(f"{COMFYUI_URL}/api/history/{pid}")).json()
            if pid in h:
                st = h[pid].get("status", {})
                if st.get("status_str") == "error":
                    msgs = [m[1] for m in st.get("messages", []) if m and m[0] == "execution_error"]
                    d = msgs[-1] if msgs else st
                    txt = f"{d.get('node_type', '')} : {d.get('exception_message', '')}" if isinstance(d, dict) and msgs else json.dumps(d)[:800]
                    raise RuntimeError(f"ComfyUI a echoue : {txt.strip()}")
                if st.get("completed") or h[pid].get("outputs"):
                    entry = h[pid]
                    break
        if entry is None:
            raise TimeoutError(f"pas de resultat apres {timeout} s (voir ltx journal)")
        for out in entry.get("outputs", {}).values():
            for items in out.values():
                for it in items if isinstance(items, list) else []:
                    # type "input" : apercu du fichier source (LoadVideo), pas le rendu.
                    if (isinstance(it, dict) and it.get("type") != "input"
                            and str(it.get("filename", "")).lower().endswith(exts)):
                        v = await c.get(f"{COMFYUI_URL}/api/view", timeout=300, params={
                            "filename": it["filename"], "subfolder": it.get("subfolder", ""),
                            "type": it.get("type", "output")})
                        v.raise_for_status()
                        return v.content
        raise RuntimeError(f"le workflow n'a produit aucun fichier attendu (sorties : {json.dumps(entry.get('outputs', {}))[:500]})")


def krea_styles() -> dict:
    try:
        return json.loads(KREA_STYLES.read_text(encoding="utf-8"))
    except Exception:
        return {"styles": {}, "formats": {}}


def krea_ready() -> bool:
    return KREA_WORKFLOW.exists()


async def gen_krea_bytes(prompt: str, aspect_ratio: str = "16:9", photo_style: str = "", seed: int = -1) -> bytes:
    """Image tres realiste avec Krea 2 Turbo, sur le pod (gratuit, pas de credits Google)."""
    if not krea_ready():
        raise RuntimeError(f"workflow Krea 2 manquant : {KREA_WORKFLOW}")
    cfg = krea_styles()
    st = cfg.get("styles", {}).get(photo_style)
    if photo_style and not st:
        raise RuntimeError(f"photo_style inconnu : {photo_style}. Choix : {list(cfg.get('styles', {}))}")
    if st:
        prompt = f"{st.get('avant', '')} {prompt} {st.get('apres', '')}".strip()
    if aspect_ratio in cfg.get("formats", {}):
        w, h = cfg["formats"][aspect_ratio]
    else:
        vw, vh = DIMS_BROUILLON.get(aspect_ratio, DIMS_BROUILLON["16:9"])
        w, h = round(vw * 1.5 / 16) * 16, round(vh * 1.5 / 16) * 16
    seed = int.from_bytes(os.urandom(4), "big") if seed is None or seed < 0 else int(seed)
    wf = json.loads(KREA_WORKFLOW.read_text(encoding="utf-8"))
    wf = {k: n for k, n in wf.items() if isinstance(n, dict) and "class_type" in n}
    for n in wf.values():
        i, ct = n.get("inputs", {}), n["class_type"]
        for k, v in list(i.items()):
            if isinstance(v, str) and "__PROMPT__" in v:
                i[k] = v.replace("__PROMPT__", prompt)
        if "Empty" in ct and "width" in i and "height" in i:
            i["width"], i["height"] = int(w), int(h)
        if "seed" in i and not isinstance(i["seed"], list):
            i["seed"] = seed
        if "noise_seed" in i and not isinstance(i["noise_seed"], list):
            i["noise_seed"] = seed
        if ct == "SaveImage":
            i["filename_prefix"] = "dream/krea"
    return await comfy_run(wf, timeout=600, exts=IMAGE_EXT)


def fit_image(src: Path, w: int, h: int) -> bytes:
    """Recadre l'image (centre) aux proportions de la video, sans la reduire, en PNG."""
    try:
        from PIL import Image as PImage
        im = PImage.open(src).convert("RGB")
        iw, ih = im.size
        if iw * h > ih * w:  # trop large
            nw = max(1, round(ih * w / h)); im = im.crop(((iw - nw) // 2, 0, (iw - nw) // 2 + nw, ih))
        elif iw * h < ih * w:  # trop haute
            nh = max(1, round(iw * h / w)); im = im.crop((0, (ih - nh) // 2, iw, (ih - nh) // 2 + nh))
        b = io.BytesIO()
        im.save(b, "PNG")
        return b.getvalue()
    except ImportError:
        return src.read_bytes()


async def make_video(prompt: str, out: Path, aspect_ratio: str, seconds: float,
                     image: Path | None = None, seed: int | None = None, steps: int = 0,
                     quality: str = "") -> int:
    dims = DIMS_BROUILLON if (quality or QUALITY) == "brouillon" else DIMS
    w, h = dims.get(aspect_ratio, dims["16:9"])
    seed = int.from_bytes(os.urandom(4), "big") if seed is None or seed < 0 else int(seed)
    params = {"prompt": prompt, "negative_prompt": NEGATIVE, "width": w, "height": h,
              "frames": frames_for(seconds), "fps": FPS, "seconds": float(seconds), "seed": seed,
              "steps": steps or DEFAULT_STEPS, "temporal": TEMPORAL, "prefix": f"dream/{out.parent.parent.name}_{out.stem}"}
    name = "t2v"
    if image:
        name = "i2v"
        up = f"dream_{uuid.uuid4().hex[:10]}.png"
        async with httpx.AsyncClient(timeout=60) as c:
            r = await c.post(f"{COMFYUI_URL}/api/upload/image", data={"overwrite": "true"},
                             files={"image": (up, fit_image(image, w, h), "image/png")})
            r.raise_for_status()
            params["image"] = r.json().get("name", up)
    if (quality or QUALITY) == "production":
        name += "_dfr"
    data = await comfy_run(load_workflow(name, params))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(data)
    return seed


# L'upscale garde toutes les images du clip en memoire vive, en plusieurs copies : un clip de 5 s en 1440p d'un
# seul tenant a depasse les 62 Go d'un pod et fait tomber ComfyUI (2027-01-01). On travaille donc par morceaux.
UPSCALE_OVERLAP = 8


def upscale_segments(total: int, size: int) -> list:
    """Morceaux (debut, fin) qui se recouvrent de UPSCALE_OVERLAP images ; le dernier n'est jamais minuscule."""
    step = size - UPSCALE_OVERLAP
    if total <= size:
        return [(0, total)]
    n = max(2, -(-(total - UPSCALE_OVERLAP) // step))
    size = min(size, -(-(total + (n - 1) * UPSCALE_OVERLAP) // n))
    starts = [round(i * (total - size) / (n - 1)) for i in range(n)]
    return [(a, a + size) for a in starts]


async def comfy_free() -> None:
    """Demande a ComfyUI de liberer les modeles et le cache. Sans gravite si ca echoue."""
    try:
        async with httpx.AsyncClient(timeout=30) as c:
            await c.post(f"{COMFYUI_URL}/api/free", json={"unload_models": True, "free_memory": True})
        await asyncio.sleep(3)
    except Exception:  # noqa: BLE001
        pass


async def upscale_clip(src: Path, out: Path, target: int, strength: float = 0.5, job: dict | None = None) -> str:
    """Redonne du detail et agrandit un clip avec SeedVR2 7B. target = petit cote voulu en pixels.
    strength : part de SeedVR2 dans le melange avec l'original (1 = brut, accentue trop la peau)."""
    info = await video_info(src)
    sw, sh_ = (1080 if v == 1088 else v // 2 * 2 for v in (info["width"], info["height"]))  # LTX : 1088 au lieu de 1080
    side = min(sw, sh_)
    fps = info["fps"] or FPS
    total = round(info["duration"] * fps)
    if not side or total < 1:
        raise RuntimeError(f"video illisible : {src}")
    scale = max(1.0, target / side)
    w, h = round(sw * scale / 2) * 2, round(sh_ * scale / 2) * 2
    mpx = w * h / 1e6
    segs = upscale_segments(total, max(25, min(97, int(150 / mpx))))
    base = (job or {}).get("step", "upscale")
    work = out.parent / f".up_{uuid.uuid4().hex[:8]}"
    work.mkdir(parents=True, exist_ok=True)
    try:
        await comfy_free()
        parts = []
        for i, (a, b) in enumerate(segs):
            if job is not None:
                job["step"] = f"{base}, morceau {i + 1}/{len(segs)}"
            cut = work / f"in_{i}.mp4"
            rc, _, err = await sh("ffmpeg", "-y", "-v", "error", "-i", str(src), "-an", "-vf",
                                  f"trim=start_frame={a}:end_frame={b},setpts=PTS-STARTPTS,crop={sw}:{sh_}",
                                  "-c:v", "libx264", "-preset", "veryfast", "-crf", "4", "-pix_fmt", "yuv420p", str(cut))
            if rc != 0:
                raise RuntimeError(f"ffmpeg (decoupe) : {err[-500:]}")
            up = f"dream_{uuid.uuid4().hex[:10]}.mp4"
            async with httpx.AsyncClient(timeout=300) as c:
                r = await c.post(f"{COMFYUI_URL}/api/upload/image", data={"overwrite": "true"},
                                 files={"image": (up, cut.read_bytes(), "video/mp4")})
                r.raise_for_status()
                up = r.json().get("name", up)
            part = work / f"out_{i}.mp4"
            part.write_bytes(await comfy_run(load_workflow("upscale", {
                "video": up, "width": w, "height": h, "strength": strength, "prefix": f"dream/up_{out.stem}"})))
            parts.append(part)
        # Montage a l'image pres : parties seules, et fondu d'un morceau a l'autre sur les images communes.
        cmd, fc, bits = ["ffmpeg", "-y", "-v", "error"], [], []

        def cut_part(k: int, a: int, b: int, name: str) -> None:
            k0 = segs[k][0]
            fc.append(f"[{k}:v]trim=start_frame={a - k0}:end_frame={b - k0},setpts=N/({fps:g}*TB),"
                      f"fps={fps:g},format=yuv420p[{name}]")

        for i, part in enumerate(parts):
            cmd += ["-i", str(part)]
            a = segs[i - 1][1] if i else 0
            b = segs[i + 1][0] if i + 1 < len(segs) else segs[i][1]
            if b > a:
                cut_part(i, a, b, f"s{i}")
                bits.append(f"[s{i}]")
            if i + 1 < len(segs):
                n = segs[i][1] - b
                cut_part(i, b, segs[i][1], f"a{i}")
                cut_part(i + 1, b, segs[i][1], f"b{i}")
                poids = f"(N+1)/{n + 1}"
                fc.append(f"[a{i}][b{i}]blend=all_expr='A*(1-{poids})+B*{poids}'[m{i}]")
                bits.append(f"[m{i}]")
        fc.append("".join(bits) + f"concat=n={len(bits)}:v=1:a=0[out]")
        cmd += ["-i", str(src), "-filter_complex", ";".join(fc), "-map", "[out]", "-map", f"{len(parts)}:a?",
                "-c:v", "libx264", "-preset", "medium", "-crf", "16", "-c:a", "copy", "-movflags", "+faststart",
                str(work / "final.mp4")]
        rc, _, err = await sh(*cmd)
        if rc != 0:
            raise RuntimeError(f"ffmpeg (assemblage de l'upscale) : {err[-500:]}")
        (work / "final.mp4").replace(out)
    finally:
        shutil.rmtree(work, ignore_errors=True)
        await comfy_free()
    return f"{info['width']}x{info['height']} vers {w}x{h}, en {len(segs)} morceau(x)"


# ----------------------------------------------------------------- etapes de la chaine
def shot_refs(p: dict, s: dict) -> list:
    names = s.get("characters") or [c["name"] for c in p.get("characters", [])
                                    if c["name"].lower() in s["image_prompt"].lower()]
    out = []
    for c in p.get("characters", []):
        if c["name"] in names and c.get("ref_image") and Path(c["ref_image"]).exists():
            out.append((c["name"], c["ref_image"]))
    return out[:4]


async def step_images(job: dict, pid: str, only: list, redo: bool) -> None:
    p = load(pid)
    d = pdir(pid)
    engine = p.get("image_engine", "auto")
    use_krea = engine in ("auto", "krea") and krea_ready()
    pstyle = p.get("photo_style", "")
    for c in p.get("characters", []):
        if c.get("ref_image") and Path(c["ref_image"]).exists():
            continue
        job["step"] = f"reference du personnage {c['name']}" + (" (Krea 2)" if use_krea else "")
        try:
            if use_krea:  # portrait realiste : c'est lui qui fixe le visage pour tout le film
                data = await gen_krea_bytes(
                    f"Portrait of one person, {c['description']}. Upper body, facing the camera, neutral "
                    f"expression, simple uncluttered background.", "3:4", pstyle)
            else:
                data = await gen_image_bytes(
                    f"Character reference sheet of {c['name']}: {c['description']}. Full body, front view, "
                    f"neutral plain background, even lighting. Style: {p.get('style') or 'cinematic, photorealistic'}. "
                    f"No text, no watermark.", "1:1")
            f = d / "refs" / f"{slug(c['name'])}.png"
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(data)
            c["ref_image"] = str(f)
            save(p)
        except Exception as e:  # noqa: BLE001
            job["errors"].append(f"reference {c['name']} : {e}")
    todo = [s for s in p["shots"] if (not only or s["n"] in only) and (redo or not s.get("image"))]
    for i, s in enumerate(todo, 1):
        job["step"] = f"image du plan {s['n']} ({i}/{len(todo)})"
        refs = shot_refs(p, s)
        txt = s["image_prompt"]
        if refs:
            txt += " Keep each character strictly identical to its reference image (face, hair, clothes): " + \
                   ", ".join(f"image {k} is {n}" for k, (n, _) in enumerate(refs, 1)) + "."
        if p.get("style"):
            txt += f" Visual style: {p['style']}."
        txt += " Single cinematic film frame, no text, no subtitles, no watermark, no borders."
        try:
            # Krea 2 ne sait pas reprendre un visage : des qu'un personnage a une reference, c'est Nano Banana.
            if use_krea and (engine == "krea" or not refs):
                kp = s["image_prompt"] + (f" {p['style']}." if p.get("style") else "")
                data = await gen_krea_bytes(kp, p["aspect_ratio"], pstyle)
                s["engine"] = "krea2"
            else:
                data = await gen_image_bytes(txt, p["aspect_ratio"], [r for _, r in refs])
                s["engine"] = "nano-banana"
            f = d / "shots" / f"{s['n']:02d}.png"
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(data)
            s.update(image=str(f), video=None, error=None)
            p["film"] = None
        except Exception as e:  # noqa: BLE001
            s["error"] = f"image : {e}"
            job["errors"].append(f"plan {s['n']} image : {e}")
        save(p)


async def step_videos(job: dict, pid: str, only: list, redo: bool) -> None:
    p = load(pid)
    d = pdir(pid)
    todo = [s for s in p["shots"] if (not only or s["n"] in only) and (redo or not s.get("video"))]
    for i, s in enumerate(todo, 1):
        job["step"] = f"animation du plan {s['n']} ({i}/{len(todo)})"
        img = Path(s["image"]) if s.get("image") and Path(s["image"]).exists() else None
        try:
            f = d / "shots" / f"{s['n']:02d}.mp4"
            s["seed"] = await make_video(s["motion_prompt"], f, p["aspect_ratio"], s["seconds"], img,
                                         None if redo else s.get("seed"), quality=p.get("quality", ""))
            s.update(video=str(f), video_source=None, error=None)
            p["film"] = None
        except Exception as e:  # noqa: BLE001
            s["error"] = f"video : {e}"
            job["errors"].append(f"plan {s['n']} video : {e}")
        save(p)


async def sh(*cmd: str, timeout: int = 900) -> tuple:
    pr = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        o, e = await asyncio.wait_for(pr.communicate(), timeout)
    except asyncio.TimeoutError:
        pr.kill()
        raise
    return pr.returncode, o.decode(errors="replace"), e.decode(errors="replace")


async def probe(path: str) -> tuple:
    """(duree en s, a une piste audio)"""
    rc, o, _ = await sh("ffprobe", "-v", "error", "-show_entries", "format=duration:stream=codec_type",
                        "-of", "json", path, timeout=60)
    try:
        j = json.loads(o)
        return float(j["format"]["duration"]), any(s.get("codec_type") == "audio" for s in j.get("streams", []))
    except Exception:
        return 0.0, False


async def step_assemble(pid: str, music_path: str = "", music_volume: float = 0.25,
                        keep_clip_audio: bool = True, fade: bool = True) -> str:
    if not shutil.which("ffmpeg"):
        raise RuntimeError("ffmpeg absent du pod")
    p = load(pid)
    clips = [s for s in p["shots"] if s.get("video") and Path(s["video"]).exists()]
    missing = [s["n"] for s in p["shots"] if s not in clips]
    if not clips:
        raise RuntimeError("aucun plan anime a assembler")
    # Taille du film = celle du plus grand clip (un clip agrandi par upscale_video garde son gain).
    tailles = [await video_info(s["video"]) for s in clips]
    big = max(tailles, key=lambda t: t["width"] * t["height"])
    w, h = big["width"] // 2 * 2, big["height"] // 2 * 2
    if 1088 in (w, h):  # LTX exige des multiples de 64 ; le vrai Full HD fait 1080
        w, h = (1080 if w == 1088 else w), (1080 if h == 1088 else h)
    cmd, fc, total = ["ffmpeg", "-y", "-v", "error"], [], 0.0
    out_fps = FPS * 2 if TEMPORAL and p.get("quality") == "production" else FPS
    for i, s in enumerate(clips):
        dur, has_a = await probe(s["video"])
        dur = dur or s["seconds"]
        total += dur
        cmd += ["-i", s["video"]]
        fc.append(f"[{i}:v]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},"
                  f"fps={out_fps},setsar=1,format=yuv420p[v{i}]")
        if has_a and keep_clip_audio:
            fc.append(f"[{i}:a]aresample=48000,aformat=channel_layouts=stereo,apad,atrim=0:{dur:.3f}[a{i}]")
        else:
            fc.append(f"anullsrc=r=48000:cl=stereo,atrim=0:{dur:.3f}[a{i}]")
    n = len(clips)
    fc.append("".join(f"[v{i}][a{i}]" for i in range(n)) + f"concat=n={n}:v=1:a=1[vc][ac]")
    vout, aout = "[vc]", "[ac]"
    if fade and total > 2:
        fc.append(f"[vc]fade=t=in:st=0:d=0.4,fade=t=out:st={total - 0.5:.3f}:d=0.5[vf]")
        vout = "[vf]"
    if music_path:
        mp = Path(music_path)
        if not mp.exists():
            raise RuntimeError(f"musique introuvable sur le pod : {music_path}")
        cmd += ["-stream_loop", "-1", "-i", str(mp)]
        fc.append(f"[{n}:a]aresample=48000,aformat=channel_layouts=stereo,volume={music_volume:.2f},"
                  f"atrim=0:{total:.3f},afade=t=out:st={max(0, total - 1.5):.3f}:d=1.5[mu]")
        fc.append("[ac][mu]amix=inputs=2:duration=first:normalize=0[am]")
        aout = "[am]"
    out = pdir(pid) / f"{p['id']}.mp4"
    cmd += ["-filter_complex", ";".join(fc), "-map", vout, "-map", aout, "-c:v", "libx264", "-preset", "medium",
            "-crf", "18", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart",
            "-t", f"{total:.3f}", str(out)]
    rc, _, err = await sh(*cmd)
    if rc != 0:
        raise RuntimeError(f"ffmpeg : {err[-800:]}")
    p = load(pid)
    p["film"] = str(out)
    save(p)
    txt = (f"Film pret : {link(out)}\n  {n} plans, {total:.1f} s, fichier sur le pod : {out}"
           f"\n  Regarde-le avant de l'annoncer : video_frames('{pid}', count=12).")
    if missing:
        txt += f"\n  ATTENTION : plans sans video, absents du film : {missing}"
    return txt


# ----------------------------------------------------------------- voir les rendus
PREVIEW_SIDE = int(os.environ.get("MCP_PREVIEW_SIDE", "1024"))  # cote long des apercus renvoyes a l'IA


def safe_path(p: str) -> Path:
    """Chemin d'un fichier produit. Accepte un chemin du pod, un chemin relatif au dossier de sortie,
    ou un lien /files/... rendu par un outil. Refuse tout ce qui sort du dossier de sortie."""
    p = str(p or "").strip()
    if not p:
        raise ValueError("chemin vide")
    if "/files/" in p and (p.startswith("http") or p.startswith("/files/")):
        from urllib.parse import unquote
        p = unquote(p.split("/files/", 1)[1].split("?", 1)[0])
    f = Path(p)
    f = (f if f.is_absolute() else OUTPUT_DIR / f).resolve()
    root = OUTPUT_DIR.resolve()
    if root not in f.parents or f.name.startswith("project.json"):
        raise ValueError(f"lecture limitee au dossier {OUTPUT_DIR}")
    if not f.is_file():
        raise ValueError(f"fichier introuvable : {f}")
    return f


def _jpeg(im, side: int = 0, quality: int = 80) -> "Image":
    side = side or PREVIEW_SIDE
    im = im.convert("RGB")
    im.thumbnail((side, side))
    b = io.BytesIO()
    im.save(b, "JPEG", quality=quality)
    return Image(data=b.getvalue(), format="jpeg")


def preview_image(path, side: int = 0) -> "Image":
    """Apercu reduit (JPEG) d'une image du pod, pour que l'IA la voie."""
    from PIL import Image as PImage
    return _jpeg(PImage.open(path), side)


def make_sheet(items: list, cols: int = 0, side: int = 1568) -> "Image":
    """Planche : items = [(PIL image, etiquette)]. Une seule image legere, etiquettes incrustees."""
    from PIL import Image as PImage, ImageDraw
    n = len(items)
    w0, h0 = items[0][0].size
    if not cols:
        cols = n if n <= 3 else (2 if n == 4 else 3 if n <= 9 else 4)
        if h0 > w0 and n > 3:  # images verticales : plus de colonnes
            cols = min(n, cols + 1)
    rows = -(-n // cols)
    cw = max(160, min(640, side // cols))
    ch = max(1, round(cw * h0 / w0))
    if rows * ch > side:  # planche trop haute : on reduit les cases
        ch = side // rows
        cw = max(1, round(ch * w0 / h0))
    sheet = PImage.new("RGB", (cols * cw, rows * ch), (16, 16, 16))
    d = ImageDraw.Draw(sheet)
    for i, (im, label) in enumerate(items):
        x, y = (i % cols) * cw, (i // cols) * ch
        t = im.convert("RGB").resize((cw, ch))
        sheet.paste(t, (x, y))
        if label:
            tw = int(d.textlength(label)) + 8
            d.rectangle((x, y, x + tw, y + 15), fill=(0, 0, 0))
            d.text((x + 4, y + 2), label, fill=(255, 255, 255))
    return _jpeg(sheet, side, 78)


async def video_info(path) -> dict:
    rc, o, _ = await sh("ffprobe", "-v", "error", "-show_entries",
                        "format=duration:stream=codec_type,width,height,avg_frame_rate", "-of", "json",
                        str(path), timeout=60)
    info = {"duration": 0.0, "width": 0, "height": 0, "fps": 0.0, "audio": False}
    try:
        j = json.loads(o)
        info["duration"] = float(j["format"].get("duration") or 0)
        for st in j.get("streams", []):
            if st.get("codec_type") == "audio":
                info["audio"] = True
            elif st.get("codec_type") == "video" and not info["width"]:
                info["width"], info["height"] = int(st.get("width") or 0), int(st.get("height") or 0)
                a, _, b = str(st.get("avg_frame_rate") or "0/1").partition("/")
                info["fps"] = round(float(a) / float(b or 1), 2) if float(b or 1) else 0.0
    except Exception:
        pass
    return info


async def grab_frame(path, t: float):
    """Une image de la video a l'instant t (secondes), en PIL."""
    from PIL import Image as PImage
    pr = await asyncio.create_subprocess_exec(
        "ffmpeg", "-v", "error", "-ss", f"{max(0.0, t):.3f}", "-i", str(path), "-frames:v", "1",
        "-f", "image2pipe", "-vcodec", "mjpeg", "-q:v", "3", "-",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    o, e = await asyncio.wait_for(pr.communicate(), 60)
    if not o:
        raise RuntimeError(f"aucune image a {t:.2f} s ({e.decode(errors='replace')[-200:].strip()})")
    return PImage.open(io.BytesIO(o))


def video_text(path, info: dict) -> str:
    return (f"{Path(path).name} : {info['duration']:.1f} s, {info['width']}x{info['height']}, "
            f"{info['fps']:g} i/s, {'avec son' if info['audio'] else 'SANS son'}\n{link(path)}")


async def video_sheet(path, count: int = 6, start: float = 0.0, end: float = 0.0) -> list:
    """[texte, planche] : count images regulierement reparties entre start et end (0 = fin)."""
    if not shutil.which("ffmpeg"):
        return [f"ffmpeg absent : impossible d'extraire des images de {path}"]
    info = await video_info(path)
    dur = info["duration"]
    if dur <= 0:
        return [f"video illisible : {path}"]
    count = max(1, min(16, int(count)))
    a = max(0.0, min(start, dur))
    b = dur if end <= 0 or end > dur else end
    if b <= a:
        a, b = 0.0, dur
    last = max(a, b - 1.5 / (info["fps"] or FPS))  # la toute derniere image, pas apres la fin
    ts = [a] if count == 1 else [a + (last - a) * i / (count - 1) for i in range(count)]
    items = []
    for t in ts:
        try:
            items.append((await grab_frame(path, t), f"{t:.1f}s"))
        except Exception:
            continue
    if not items:
        return [video_text(path, info) + "\nAucune image extraite."]
    return [video_text(path, info) + f"\nPlanche : {len(items)} images de {a:.1f} s a {b:.1f} s.",
            make_sheet(items)]


def project_sheet(p: dict) -> "Image | None":
    """Planche de toutes les images des plans d'un projet."""
    from PIL import Image as PImage
    items = []
    for s in p["shots"]:
        if s.get("image") and Path(s["image"]).exists():
            items.append((PImage.open(s["image"]), f"Plan {s['n']}" + (" +video" if s.get("video") else "")))
    return make_sheet(items) if items else None


def guarded_list(fn):
    """Comme guarded, pour les outils qui renvoient du texte et des images."""
    import functools

    @functools.wraps(fn)
    async def wrapper(*a, **k):
        try:
            return await fn(*a, **k)
        except Exception as e:  # noqa: BLE001
            return [f"Erreur : {e}"]
    return wrapper


# ----------------------------------------------------------------- outils MCP
INSTRUCTIONS = """Dream-Studio : fabrique un film a partir d'une idee. Tu es le realisateur.
Ordre : studio_guide (une fois) -> create_project -> set_storyboard -> make_film -> project_status jusqu'a la fin.
Les generations sont longues et tournent en fond : ne rappelle pas make_film, suis avec project_status.
Tu VOIS les rendus : les outils renvoient des apercus d'images et des planches d'images extraites des videos.
Regarde chaque rendu avant de continuer et refais ce qui est rate (view_file, video_frames, project_status).
Montre a l'utilisateur les liens rendus par les outils (images, clips, film)."""

GUIDE = """GUIDE DU REALISATEUR (Dream-Studio)

1. create_project(title, idea, aspect_ratio, style, characters)
   - aspect_ratio : 16:9 (YouTube), 9:16 (TikTok, Reels, Shorts), 1:1, 4:3, 3:4.
   - quality : "brouillon" (petite taille) pour essayer un mouvement, "standard" (Full HD) pour le rendu
     normal, a prendre par defaut. "production" (Full HD, plus de detail) : 1,5 a 2 fois plus lent, camera moins stable.
   - style : UNE phrase en anglais appliquee a toutes les images (ex. "35mm film, warm golden light,
     shallow depth of field, photorealistic"). C'est ce qui donne l'unite visuelle.
   - characters : [{"name": "Lena", "description": "woman in her 30s, short black hair, red raincoat"}].
     Une image de reference est creee pour chacun puis jointe a chaque plan ou il apparait :
     c'est ce qui garde le meme visage d'un plan a l'autre. Decris le physique et les vetements, en anglais.
2. set_storyboard(project_id, shots) : TU ecris les plans (ou draft_storyboard pour un brouillon automatique).
   Chaque plan : {"title", "image_prompt", "motion_prompt", "seconds", "characters": ["Lena"]}
   - image_prompt (anglais) : la PREMIERE image du plan. Sujet, action figee, decor, cadrage
     (wide shot, close-up, low angle...), lumiere. Nomme les personnages par leur nom exact.
     Phrases naturelles et detaillees, le plus important d'abord, tout en positif (pas de "no ...").
     Si le visage compte, cadre serre : un petit visage se deforme a l'animation.
   - motion_prompt (anglais) : ce qui BOUGE pendant le plan, en un paragraphe au present (4 a 8 phrases) :
     mouvement du sujet, camera, son. Deux ou trois temps courts qui s'enchainent, pas plus.
     * Ne redecris ni le visage, ni les cheveux, ni la tenue : l'image les montre deja.
     * Ne nomme RIEN qui soit hors de l'image (personne, objet, lampe) : LTX le fait souvent entrer dans le
       cadre. Pour un regard, donne une direction ("she looks to the left").
     * Montre une emotion par un geste ou un regard, pas par un mot comme "sad".
     * Camera : un seul mouvement, avec son point d'arrivee. "Static camera" reduit l'animation et n'est pas
       toujours respecte : verifie le clip, relance avec un autre seed si besoin.
     * Un personnage assis ou presque immobile garde mieux son visage que s'il marche vers la camera.
     * Pas de texte a lire dans l'image : il se deforme. Ajoute-le au montage.
     * Plan sans image de depart (texte seul) : la, decris toute la scene, apparence comprise.
     LTX-2.5 genere aussi le SON du clip : decris l'ambiance, les bruitages, et les repliques entre
     guillemets avec la langue et le ton (ex. she says in French, softly: "On y va.").
   - seconds : 2 a __MAX__ s. Un plan court (3 a 5 s) est plus net qu'un plan long.
   Lis PROMPTS QUI MARCHENT plus bas : des exemples complets a adapter.
   - Raconte une histoire : situation, obstacle, resolution. Varie les cadrages. 5 a 10 plans en general.
3. Deux facons de produire :
   a) make_film(project_id) : tout d'un coup (images, animation, montage).
   b) Pas a pas, pour controler la qualite : generate_images -> view_image pour REGARDER chaque image
      -> update_shot + generate_images(shots=[n], redo=True) pour refaire une image ratee
      -> animate_shots -> assemble_film.
   La methode b coute moins cher en temps GPU : on n'anime que des images validees.
4. Suivi : project_status(project_id) toutes les 30 a 60 s. Une animation prend de l'ordre d'une a
   quelques minutes par plan selon la carte.
5. Retouches : update_shot puis relance l'etape ; seul ce plan est refait. assemble_film peut etre relance
   a volonte (musique, volume).
6. Finition (facultative) : upscale_video(project_id) agrandit en 1440p et redonne du detail aux clips valides,
   puis relance assemble_film.
Outils rapides hors projet : generate_image, quick_video, upscale_video(path).

PROMPTS QUI MARCHENT (conseils tires de quelques essais sur cette machine, pas des regles absolues)
Image : elle decide de la qualite de la video. Une image floue ou granuleuse donne un clip flou ou granuleux.
- Dans l'ordre : sujet et cadrage, pose, lumiere (source principale, puis contre-jour), arriere-plan flou,
  optique et ouverture, etalonnage. Pour un personnage, visage grand dans le cadre.
- Pour un rendu net, finis par : "clean low-noise image, crisp texture, sharp focus on the eyes".
- Le photo_style film_90s ajoute du grain et adoucit : a eviter si l'on veut du net.
Animation : ecris les temps dans l'ordre, relies par "then".
- Portrait : camera, puis micro-expression, puis geste. Si le sujet bouge, precise qu'il reste sur place et
  que son visage reste grand et centre jusqu'a la fin. "The camera follows her" l'a fait sortir du cadre.
  Pour une tete qui tourne, ecris "slightly" et "both eyes stay visible" : sans limite, le plan peut finir sur la nuque.
- Paysage : nomme ce qui bouge dans l'image (vent, feuilles, brume, eau), avec des verbes doux. Des mots forts
  comme "flames flicker and dance" font exploser la lumiere : prefere "the lantern light stays soft and steady".

Exemple 1, image de portrait (9:16) :
"Vertical close-up portrait of a woman in her late 20s with short black hair and a dark red wool coat, her face
fills most of the frame, looking just past the camera. Soft warm light from a shop window on the left, cool blue
rim light from behind. Night street far behind her, melted into large round bokeh. Shot on an 85mm lens at f/1.8,
natural skin texture, teal and amber color grade, clean low-noise image, crisp texture, sharp focus on the eyes."
Exemple 1, animation (5 s) :
"The camera makes a fast, smooth snap zoom straight into her face and stops in a tight close-up. Then her brows
tighten slightly and her lips part with a small breath. Then she turns her head slightly to the left and holds
there, standing in the same spot. Both eyes stay visible and her face stays large and centered until the end. Sound: quiet night street, a soft
breath, light wind."
Exemple 2, image de paysage (16:9) :
"Wide shot of a wooden temple beside a still pond at dawn, a red maple in the left foreground, low mist over the
water. Soft golden light from the right, cool shadows, distant hills fading into haze. Shot on a 35mm lens at f/8,
natural colors, clean low-noise image, crisp texture, sharp focus on the temple."
Exemple 2, animation (5 s) :
"The camera glides slowly forward and settles before reaching the water. A light breeze moves the maple leaves,
then a few leaves drift down. Thin mist slides across the pond and small ripples spread over the reflection. The
light and colors stay steady. Sound: gentle wind in the leaves, soft water."

CONTROLE DES RENDUS : TU DOIS TOUT REGARDER
Tu es responsable de la qualite. Ne dis jamais qu'un rendu est bon sans l'avoir vu.
- generate_image renvoie l'image : regarde-la avant de la montrer ou de l'animer.
- project_status renvoie la planche de toutes les images des plans. view_image(project, plan) pour en voir
  une en grand. view_file(chemin) pour n'importe quelle image ou video deja produite.
- job_status d'un clip termine renvoie une planche d'images du clip.
- video_frames extrait des images d'une video : un plan (project_id + shot), le film (project_id seul) ou
  n'importe quel fichier (path). count = nombre d'images de la planche ; at = un instant precis en secondes,
  en grand ; start/end pour zoomer sur un passage.
- A verifier sur une image : visage et mains, texte parasite, fidelite au prompt, meme personnage que la
  reference, cadrage au bon format.
- A verifier sur une video : la premiere et la derniere image, les deformations en cours de mouvement
  (demande 8 a 12 images), que le mouvement demande a bien lieu, que le clip a du son.
- Si c'est rate : update_shot avec un prompt corrige, puis refais seulement ce plan (redo=True). Controle
  les images AVANT d'animer : une animation coute bien plus cher qu'une image.
- Apres assemble_film, regarde le film avec video_frames avant d'annoncer qu'il est pret.
- Dis honnetement a l'utilisateur ce que tu vois, defauts compris.
"""

try:
    mcp = FastMCP("dream-studio", instructions=INSTRUCTIONS, host=MCP_HOST, port=MCP_PORT)  # mcp 1.x
except TypeError:
    mcp = FastMCP("dream-studio", instructions=INSTRUCTIONS)  # mcp 2.x


def guarded(fn):
    """Les erreurs deviennent un message lisible par l'IA au lieu d'une exception."""
    import functools

    @functools.wraps(fn)
    async def wrapper(*a, **k):
        try:
            return await fn(*a, **k)
        except Exception as e:  # noqa: BLE001
            return f"Erreur : {e}"
    return wrapper


@mcp.tool()
@guarded
async def studio_guide() -> str:
    """A lire une fois avant de creer un film : ordre des outils et facon d'ecrire les plans."""
    st = krea_styles().get("styles", {})
    extra = ("\nIMAGES : DEUX MOTEURS\n"
             "- Krea 2 (sur le pod, gratuit) : photos tres realistes, mais ne sait pas reprendre un visage.\n"
             "- Nano Banana (Google) : garde le meme personnage d'un plan a l'autre a partir d'une reference.\n"
             "- image_engine=\"auto\" combine les deux : Krea 2 cree le portrait de reference de chaque personnage\n"
             "  et les plans sans personnage ; Nano Banana fait les plans avec personnages.\n"
             f"- Krea 2 {'est installe' if krea_ready() else 'N EST PAS installe : tout passe par Nano Banana'}.\n"
             "- Avec Krea 2, decris le visage precisement (age, forme, grain de peau, coiffure) et tout en positif.\n")
    if st:
        extra += "- photo_style disponibles : " + ", ".join(st) + ".\n"
    return GUIDE.replace("__MAX__", f"{MAX_SECONDS:g}") + extra


@mcp.tool()
@guarded
async def check_status() -> str:
    """Verifie que tout est pret : ComfyUI et la carte graphique, Vertex AI, workflows, ffmpeg."""
    L = []
    try:
        async with httpx.AsyncClient(timeout=10) as c:
            s = (await c.get(f"{COMFYUI_URL}/api/system_stats")).json()
            g = (s.get("devices") or [{}])[0]
            q = (await c.get(f"{COMFYUI_URL}/api/queue")).json()
        L.append(f"ComfyUI OK : {g.get('name', '?')}, VRAM {g.get('vram_free', 0) / 1e9:.1f} Go libres sur "
                 f"{g.get('vram_total', 0) / 1e9:.1f} Go, file d'attente {len(q.get('queue_running', [])) + len(q.get('queue_pending', []))}")
    except Exception as e:  # noqa: BLE001
        L.append(f"ComfyUI INJOIGNABLE ({COMFYUI_URL}) : {e}")
    for n in ("i2v", "t2v", "i2v_dfr", "t2v_dfr", "upscale"):
        f = WORKFLOWS_DIR / f"{n}.json"
        L.append(f"Workflow {n} : {'OK' if f.exists() else 'MANQUANT (' + str(f) + ')'}")
    L.append(f"Krea 2 : {'OK, ' + str(len(krea_styles().get('styles', {}))) + ' styles' if krea_ready() else 'workflow MANQUANT (' + str(KREA_WORKFLOW) + ')'}")
    cred = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS", "")
    if cred:
        L.append(f"Vertex AI : cle {'trouvee' if Path(cred).exists() else 'INTROUVABLE (' + cred + ')'}, "
                 f"projet {GOOGLE_CLOUD_PROJECT}, modeles {IMAGE_MODELS}")
    elif os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"):
        L.append(f"Images : cle API Gemini, modeles {IMAGE_MODELS}")
    else:
        L.append("Images : NON CONFIGURE (GOOGLE_APPLICATION_CREDENTIALS absent)")
    L.append(f"ffmpeg : {'OK' if shutil.which('ffmpeg') else 'MANQUANT'}")
    try:
        import PIL
        L.append(f"Apercus (Pillow {PIL.__version__}) : OK")
    except ImportError:
        L.append("Apercus : Pillow MANQUANT, l'IA ne verra pas les rendus (pip install pillow)")
    L.append(f"Fichiers : {OUTPUT_DIR}, liens publics sous {public_base()}{PREFIX}/files/")
    run = [j for j in JOBS.values() if j["state"] == "en cours"]
    L.append(f"Taches en cours : {', '.join(j['id'] + ' ' + j['step'] for j in run) or 'aucune'}")
    return "\n".join(L)


@mcp.tool()
@guarded
async def create_project(title: str, idea: str = "", aspect_ratio: str = "16:9", style: str = "",
                         characters: list[dict] | None = None, quality: str = "standard",
                         image_engine: str = "auto", photo_style: str = "") -> str:
    """Cree un projet de film. image_engine : "auto" (Krea 2 cree le visage realiste de chaque personnage et
    les plans sans personnage, Nano Banana fait les plans avec personnages en gardant le meme visage),
    "nano" (tout Nano Banana) ou "krea" (tout Krea 2, sans coherence de visage). photo_style : style photo
    Krea 2 (voir studio_guide). quality : "brouillon" (petite taille, pour essayer), "standard" (Full HD)
    ou "production" (Full HD, plus de detail, plus lent). characters : [{"name", "description"}] (optionnel, "image_path" pour
    fournir soi-meme l'image de reference). Rend l'identifiant du projet a passer aux autres outils."""
    if aspect_ratio not in DIMS:
        return f"Erreur : aspect_ratio doit etre parmi {list(DIMS)}"
    if image_engine not in ("auto", "nano", "krea"):
        return "Erreur : image_engine doit etre auto, nano ou krea"
    if photo_style and photo_style not in krea_styles().get("styles", {}):
        return f"Erreur : photo_style inconnu. Choix : {list(krea_styles().get('styles', {}))}"
    if quality not in QUALITES:
        return f"Erreur : quality doit etre parmi {list(QUALITES)}"
    pid = f"{slug(title)}-{uuid.uuid4().hex[:4]}"
    chars = []
    for c in characters or []:
        name = str(c.get("name", "")).strip()
        if not name:
            return "Erreur : chaque personnage doit avoir un name"
        ref = str(c.get("image_path") or "")
        if ref and not Path(ref).exists():
            return f"Erreur : image_path introuvable sur le pod : {ref}"
        chars.append({"name": name, "description": str(c.get("description", "")).strip(), "ref_image": ref or None})
    p = {"id": pid, "title": title, "idea": idea, "aspect_ratio": aspect_ratio, "style": style,
         "quality": quality, "image_engine": image_engine, "photo_style": photo_style, "characters": chars, "shots": [], "film": None, "created": time.strftime("%Y-%m-%d %H:%M")}
    save(p)
    return f"Projet cree : {pid}\nEcris maintenant les plans avec set_storyboard('{pid}', shots)."


@mcp.tool()
@guarded
async def list_projects() -> str:
    """Liste les projets presents sur le pod."""
    L = []
    for f in sorted(PROJECTS_DIR.glob("*/project.json"), key=lambda x: x.stat().st_mtime, reverse=True):
        try:
            p = json.loads(f.read_text(encoding="utf-8"))
            done = sum(1 for s in p["shots"] if s.get("video"))
            L.append(f"{p['id']} : {p['title']} ({done}/{len(p['shots'])} plans animes"
                     f"{', film pret' if p.get('film') else ''})")
        except Exception:
            continue
    return "\n".join(L) or "Aucun projet."


@mcp.tool()
@guarded
async def set_storyboard(project_id: str, shots: list[dict]) -> str:
    """Enregistre le decoupage en plans (remplace l'ancien). Chaque plan :
    {"title", "image_prompt", "motion_prompt", "seconds", "characters": [noms]}. Prompts en anglais.
    Voir studio_guide pour bien les ecrire."""
    p = load(project_id)
    if running_job(project_id):
        return "Erreur : une tache tourne sur ce projet, attends sa fin."
    p["shots"] = clean_shots(shots)
    p["film"] = None
    save(p)
    return describe(p) + f"\nSuite : make_film('{project_id}') ou generate_images('{project_id}')."


@mcp.tool()
@guarded
async def draft_storyboard(project_id: str, script: str = "", num_shots: int = 6, seconds_per_shot: float = 4) -> str:
    """Brouillon automatique du decoupage a partir de l'idee du projet (ou d'un script fourni), ecrit par
    Gemini. Utile si tu ne veux pas ecrire les plans toi-meme. Relis puis corrige avec update_shot."""
    p = load(project_id)
    chars = "; ".join(f"{c['name']}: {c['description']}" for c in p.get("characters", [])) or "none defined"
    prompt = f"""You are a film director. Break this into exactly {num_shots} shots for an AI video pipeline
(one still image per shot, then animated for about {seconds_per_shot} seconds each).
IDEA OR SCRIPT: {script or p.get('idea') or p['title']}
CHARACTERS (use these exact names): {chars}
Return ONLY a JSON array. Each item: {{"title": short French title, "image_prompt": English description of the
first frame, in this order: subject and framing (face large in frame for characters), frozen action, key light and
rim light, soft background, lens and aperture, color grade, ending with "clean low-noise image, crisp texture, sharp
focus on the eyes" (or on the main subject), "motion_prompt": English description of what
moves (subject motion, camera motion, ambient sound), two or three short beats in order joined by "then", one
present-tense paragraph; give one camera move with a clear end point; when a character moves, say they stay in the same
spot and their face stays large and centered until the end; in landscapes name what moves (wind, leaves, mist, water)
with gentle verbs and keep the light steady; never
re-describe faces, hair or clothes, never name anyone or anything outside the frame, "seconds": number between 2 and {MAX_SECONDS:g},
"characters": [names present]}}. Tell a story with a setup, an obstacle and a resolution. Vary the framings."""
    raw = await gen_text(prompt, as_json=True)
    m = re.search(r"\[.*\]", raw, re.S)
    data = json.loads(m.group(0) if m else raw)
    if isinstance(data, dict):
        data = data.get("shots") or next((v for v in data.values() if isinstance(v, list)), [])
    p["shots"] = clean_shots(data, seconds_per_shot)
    p["film"] = None
    save(p)
    return describe(p) + "\n\nDetail :\n" + json.dumps(
        [{k: s[k] for k in ("n", "title", "image_prompt", "motion_prompt", "seconds", "characters")} for s in p["shots"]],
        ensure_ascii=False, indent=1)


@mcp.tool()
@guarded
async def update_shot(project_id: str, shot: int, image_prompt: str = "", motion_prompt: str = "",
                      seconds: float = 0, title: str = "") -> str:
    """Corrige un plan. Changer image_prompt efface son image et sa video ; changer motion_prompt ou
    seconds efface seulement sa video. Relance ensuite generate_images / animate_shots / make_film."""
    p = load(project_id)
    if running_job(project_id):
        return "Erreur : une tache tourne sur ce projet, attends sa fin."
    s = get_shot(p, shot)
    if title:
        s["title"] = title
    if image_prompt:
        s.update(image_prompt=image_prompt, image=None, video=None, video_source=None, seed=None)
    if motion_prompt:
        s.update(motion_prompt=motion_prompt, video=None, video_source=None, seed=None)
    if seconds:
        s.update(seconds=clamp_seconds(seconds), video=None, video_source=None)
    s["error"] = None
    p["film"] = None
    save(p)
    return describe(p)


@mcp.tool()
@guarded
async def generate_images(project_id: str, shots: list[int] | None = None, redo: bool = False) -> str:
    """Genere les images des plans avec Nano Banana (tache de fond). shots : numeros a traiter
    (vide = tous ceux sans image). redo=True pour refaire des images existantes."""
    p = load(project_id)
    if not p["shots"]:
        return "Erreur : aucun plan, appelle d'abord set_storyboard."
    return start_job("images", project_id, lambda j: step_images(j, project_id, shots or [], redo))


@mcp.tool()
async def view_image(project_id: str, shot: int) -> list:
    """Montre l'image d'un plan (reduite) pour que tu puisses la juger avant de l'animer."""
    try:
        s = get_shot(load(project_id), shot)
        if not s.get("image") or not Path(s["image"]).exists():
            return [f"Le plan {shot} n'a pas encore d'image."]
        return [f"Plan {shot} : {s['title']} ({s.get('engine', '?')})\n{link(s['image'])}",
                preview_image(s["image"])]
    except Exception as e:  # noqa: BLE001
        return [f"Erreur : {e}"]


@mcp.tool()
@guarded_list
async def view_file(path: str) -> list:
    """Montre n'importe quel fichier deja produit dans le dossier de sortie : une image (apercu) ou une
    video (planche de 6 images). path : chemin sur le pod, ou lien /files/... rendu par un outil."""
    f = safe_path(path)
    if f.suffix.lower() in VIDEO_EXT:
        return await video_sheet(f, 6)
    if f.suffix.lower() in IMAGE_EXT:
        from PIL import Image as PImage
        w, h = PImage.open(f).size
        return [f"{f.name} : {w}x{h}\n{link(f)}", preview_image(f)]
    return [f"Type de fichier non gere : {f.suffix}"]


@mcp.tool()
@guarded_list
async def video_frames(path: str = "", project_id: str = "", shot: int = 0, count: int = 8,
                       at: float = -1, start: float = 0, end: float = 0) -> list:
    """Extrait des images d'une video pour que tu la VOIES. Cible : path (chemin ou lien d'un clip), ou
    project_id + shot (le clip d'un plan), ou project_id seul (le film monte).
    Par defaut : une planche de count images (1 a 16) regulierement reparties, avec l'instant de chacune ;
    start/end (secondes) limitent la planche a un passage. at >= 0 : une seule image, en grand, a cet
    instant precis. Rend aussi duree, taille, debit d'images et presence du son."""
    if path:
        f = safe_path(path)
    elif project_id:
        p = load(project_id)
        if shot:
            s = get_shot(p, shot)
            if not s.get("video"):
                return [f"Le plan {shot} n'a pas encore de video."]
            f = safe_path(s["video"])
        else:
            if not p.get("film"):
                return ["Le film n'est pas encore monte (assemble_film). Pour un plan, precise shot."]
            f = safe_path(p["film"])
    else:
        return ["Donne path, ou project_id (avec shot pour un plan)."]
    if f.suffix.lower() not in VIDEO_EXT:
        return [f"Ce n'est pas une video : {f.name} (utilise view_file)."]
    if at >= 0:
        info = await video_info(f)
        t = min(max(0.0, at), max(0.0, info["duration"] - 1.5 / (info["fps"] or FPS)))
        im = await grab_frame(f, t)
        return [video_text(f, info) + f"\nImage a {t:.2f} s.", _jpeg(im)]
    return await video_sheet(f, count, start, end)


@mcp.tool()
@guarded
async def animate_shots(project_id: str, shots: list[int] | None = None, redo: bool = False) -> str:
    """Anime les plans avec LTX-2.5 (tache de fond) : image + motion_prompt -> clip. Un plan sans image
    est genere directement depuis le texte. shots : numeros (vide = tous ceux sans video).
    redo=True refait des clips existants avec un nouveau tirage."""
    p = load(project_id)
    if not p["shots"]:
        return "Erreur : aucun plan, appelle d'abord set_storyboard."
    return start_job("animation", project_id, lambda j: step_videos(j, project_id, shots or [], redo))


@mcp.tool()
@guarded
async def assemble_film(project_id: str, music_path: str = "", music_volume: float = 0.25,
                        keep_clip_audio: bool = True, fade: bool = True) -> str:
    """Monte les clips dans l'ordre en un seul MP4. music_path : fichier audio deja present sur le pod
    (optionnel, mis en boucle et fondu a la fin). keep_clip_audio=False coupe le son des clips."""
    load(project_id)

    async def run(job):
        job["step"] = "montage"
        return await step_assemble(project_id, music_path, music_volume, keep_clip_audio, fade)

    msg = start_job("montage", project_id, run)
    j = running_job(project_id)
    if not j or j["kind"] != "montage":
        return msg
    for _ in range(90):  # on attend jusqu'a 45 s ; au-dela le montage continue en fond
        if j["state"] != "en cours":
            return job_text(j)
        await asyncio.sleep(0.5)
    return msg


@mcp.tool()
@guarded
async def make_film(project_id: str, music_path: str = "") -> str:
    """Toute la chaine en une fois (tache de fond) : images manquantes, animation des plans manquants,
    puis montage. Reprend la ou c'etait arrete. Suis avec project_status."""
    p = load(project_id)
    if not p["shots"]:
        return "Erreur : aucun plan, appelle d'abord set_storyboard (ou draft_storyboard)."

    async def run(job):
        await step_images(job, project_id, [], False)
        await step_videos(job, project_id, [], False)
        job["step"] = "montage"
        return await step_assemble(project_id, music_path)

    return start_job("film complet", project_id, run)


@mcp.tool()
@guarded_list
async def project_status(project_id: str, preview: bool = True) -> list:
    """Etat du projet : chaque plan (image, video, erreur), tache en cours, liens, film final. Renvoie aussi
    la planche de toutes les images des plans (preview=False pour le texte seul). Pour voir une video :
    video_frames."""
    p = load(project_id)
    txt = describe(p)
    last = [j for j in JOBS.values() if j["project"] == project_id and j["state"] != "en cours"]
    if last and not running_job(project_id):
        txt += "\nDerniere tache : " + job_text(last[-1])
    out = [txt]
    if preview:
        try:
            sheet = project_sheet(p)
            if sheet:
                out.append(sheet)
            if any(s.get("video") for s in p["shots"]):
                out[0] += "\nPour voir les clips : video_frames(project_id, shot=n) ; le film : video_frames(project_id)."
        except Exception as e:  # noqa: BLE001
            out[0] += f"\n(apercu impossible : {e})"
    return out


@mcp.tool()
@guarded_list
async def job_status(job_id: str) -> list:
    """Etat d'une tache de fond (pour quick_video notamment). Quand un clip est termine, renvoie aussi une
    planche d'images du clip pour que tu le voies."""
    j = JOBS.get(job_id)
    if not j:
        return [f"Tache inconnue : {job_id} (les taches sont oubliees au redemarrage du serveur)"]
    out = [job_text(j)]
    f = j.get("file")
    if f and j["state"] != "en cours" and Path(f).exists():
        try:
            sheet = await video_sheet(f, 6)
            out[0] += "\n" + sheet[0]
            out += sheet[1:]
        except Exception as e:  # noqa: BLE001
            out[0] += f"\n(apercu impossible : {e})"
    return out


@mcp.tool()
@guarded_list
async def generate_image(prompt: str, aspect_ratio: str = "16:9", reference_images: list[str] | None = None,
                         engine: str = "nano", photo_style: str = "") -> list:
    """Image seule, hors projet. engine="krea" : Krea 2 sur le pod, photo tres realiste, avec photo_style
    (voir studio_guide), sans image de reference. engine="nano" : Nano Banana ; reference_images = chemins
    sur le pod d'images a respecter (personnage, produit, decor) ou a modifier. Pour decliner une photo
    Krea 2 (autre angle, tenue, decor) : passe son chemin en reference_images avec engine="nano".
    Renvoie le lien ET l'image elle-meme : regarde-la et juge-la avant de la presenter."""
    refs = [r for r in reference_images or []]
    for r in refs:
        if not Path(r).exists():
            return [f"Erreur : image de reference introuvable : {r}"]
    if engine == "krea":
        data = await gen_krea_bytes(prompt, aspect_ratio, photo_style)
    else:
        data = await gen_image_bytes(prompt, aspect_ratio, refs)
    f = OUTPUT_DIR / "images" / f"img_{uuid.uuid4().hex[:8]}.png"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(data)
    out = [f"Image : {link(f)}\nChemin sur le pod : {f}"]
    try:
        out.append(preview_image(f))
    except Exception as e:  # noqa: BLE001
        out[0] += f"\n(apercu impossible : {e})"
    return out


@mcp.tool()
@guarded
async def quick_video(prompt: str, image_path: str = "", aspect_ratio: str = "16:9", seconds: float = 4,
                      seed: int = -1, quality: str = "standard") -> str:
    """Clip seul, hors projet, avec LTX-2.5 (tache de fond). Avec image_path (chemin sur le pod) : anime
    cette image. Sans : texte vers video. quality : brouillon (petit, pour essayer), standard (Full HD) ou
    production (Full HD, plus de detail, plus lent). Suis avec job_status, qui te montrera des images du clip a la fin."""
    if aspect_ratio not in DIMS:
        return f"Erreur : aspect_ratio doit etre parmi {list(DIMS)}"
    if quality not in QUALITES:
        return f"Erreur : quality doit etre parmi {list(QUALITES)}"
    img = Path(image_path) if image_path else None
    if img and not img.exists():
        return f"Erreur : image introuvable : {image_path}"
    f = OUTPUT_DIR / "videos" / "clips" / f"vid_{uuid.uuid4().hex[:8]}.mp4"

    async def run(job):
        job["step"] = "generation"
        s = await make_video(prompt, f, aspect_ratio, clamp_seconds(seconds), img, seed, quality=quality)
        job["file"] = str(f)
        return f"Video : {link(f)}\nChemin sur le pod : {f}\nseed : {s}"

    return start_job("clip", "", run)


UPSCALE_SIZES = {"1080p": 1080, "1440p": 1440}


@mcp.tool()
@guarded
async def upscale_video(path: str = "", project_id: str = "", shots: list[int] | None = None,
                        size: str = "1440p", strength: float = 0.5) -> str:
    """Finition : redonne du detail et agrandit une video avec SeedVR2 (tache de fond, quelques minutes par
    clip). Cible : path (un clip), ou project_id (tous ses plans animes, ou shots=[n]) ; relance ensuite
    assemble_film. size : 1080p ou 1440p. strength : 0.1 a 1, 0.5 conseille
    (au-dela, les grains de peau sont accentues). A faire en dernier, sur des clips deja valides : l'upscaler ne
    corrige ni un visage qui derive ni une main ratee. L'original est garde. Suis avec job_status."""
    if size not in UPSCALE_SIZES:
        return f"Erreur : size doit etre parmi {list(UPSCALE_SIZES)}"
    strength = max(0.1, min(1.0, float(strength)))
    if path:
        src = safe_path(path)
        if src.suffix.lower() not in VIDEO_EXT:
            return f"Erreur : ce n'est pas une video : {src.name}"
        f = OUTPUT_DIR / "videos" / "clips" / f"{src.stem}_{size}.mp4"

        async def run(job):
            job["step"] = f"upscale {size}"
            d = await upscale_clip(src, f, UPSCALE_SIZES[size], strength, job)
            job["file"] = str(f)
            return f"Video : {link(f)}\nChemin sur le pod : {f}\n{d}"

        return start_job("upscale", "", run)
    if not project_id:
        return "Erreur : donne path ou project_id."
    todo = [s["n"] for s in load(project_id)["shots"] if s.get("video") and (not shots or s["n"] in shots)]
    if not todo:
        return "Erreur : aucun plan anime a agrandir."

    async def run_projet(job):
        for i, n in enumerate(todo, 1):
            job["step"] = f"upscale du plan {n} ({i}/{len(todo)})"
            p = load(project_id)
            s = get_shot(p, n)
            src = Path(s.get("video_source") or s["video"])
            if not src.exists():
                src = Path(s["video"])
            f = pdir(project_id) / "shots" / f"{n:02d}_{size}.mp4"
            try:
                await upscale_clip(src, f, UPSCALE_SIZES[size], strength, job)
            except Exception as e:  # noqa: BLE001
                job["errors"].append(f"plan {n} upscale : {e}")
                continue
            p = load(project_id)
            s = get_shot(p, n)
            s.update(video=str(f), video_source=str(src))
            p["film"] = None
            save(p)
        return describe(load(project_id)) + "\nRelance assemble_film pour remonter le film."

    return start_job("upscale", project_id, run_projet)


# ----------------------------------------------------------------- serveur HTTP
def build_app():
    """Une seule application : /sse (+ /messages), /mcp, /files/..., /health."""
    from starlette.responses import FileResponse, JSONResponse, PlainTextResponse

    def mk(fn):
        return fn(host=MCP_HOST) if "host" in inspect.signature(fn).parameters else fn()

    sse_app, http_app = mk(mcp.sse_app), mk(mcp.streamable_http_app)
    root = OUTPUT_DIR.resolve()

    async def app(scope, receive, send):
        if scope["type"] == "lifespan":
            return await http_app(scope, receive, send)
        if scope["type"] != "http":
            return await sse_app(scope, receive, send)
        path = scope.get("path", "/")
        if path == "/health":
            return await JSONResponse({"ok": True, "name": "dream-studio"})(scope, receive, send)
        if PREFIX:
            if path.startswith(PREFIX + "/"):
                path = path[len(PREFIX):]
                scope = dict(scope, path=path, raw_path=path.encode())
            elif not path.startswith("/messages"):  # /messages est protege par son session_id
                return await PlainTextResponse("introuvable", 404)(scope, receive, send)
        if path.startswith("/files/"):
            f = (root / path[len("/files/"):]).resolve()
            if root not in f.parents or not f.is_file() or f.name.startswith("project.json"):
                return await PlainTextResponse("introuvable", 404)(scope, receive, send)
            return await FileResponse(str(f))(scope, receive, send)
        if path == "/mcp" or path.startswith("/mcp/"):
            return await http_app(scope, receive, send)
        return await sse_app(scope, receive, send)

    return app


if __name__ == "__main__":
    import uvicorn
    print(f"Dream-Studio MCP sur {MCP_HOST}:{MCP_PORT}  (HTTP : {PREFIX}/mcp, SSE : {PREFIX}/sse, sante : /health)", flush=True)
    uvicorn.run(build_app(), host=MCP_HOST, port=MCP_PORT, log_level="warning")
