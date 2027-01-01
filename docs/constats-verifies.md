# Constats vérifiés (1er janvier 2027)

Sources : ComfyUI cloné le 31/12/2026 (v0.50.0, commit 507b583), templates officiels
`comfyui-workflow-templates-json==0.1.168` (`video_ltx2_5_t2v.json`, `video_ltx2_5_i2v.json`),
`/api/object_info` d'un ComfyUI lancé en CPU, page HF Lightricks/LTX-2.5, docs.comfy.org.

## Erreurs du script d'origine côté workflow
- `CLIPLoader.type` : la valeur est `ltxv` (pas `ltx`). Entrées : clip_name, type, device.
- `SaveVideo` attend `video` (VIDEO), `filename_prefix`, `format` (combo dynamique, "auto"). Pas `images` ni `fps`.
  Il faut `CreateVideo(images, fps, audio)` avant.
- Dans `/api/history`, la sortie de SaveVideo est sous la clé `images` (avec `animated: [true]`), pas `videos` ni `gifs`.
- BasicScheduler/simple/euler n'est pas le réglage officiel. Le modèle distillé utilise des sigmas fixes (ManualSigmas).
- LTX-2.5 est audio+vidéo : il faut un latent audio concaténé (LTXVEmptyLatentAudio + LTXVConcatAVLatent).
- I2V : VAEEncode + denoise 1.0 ignore l'image. Officiel : LTXVPreprocess + LTXVImgToVideoInplace.
- 768x432 : 432 n'est pas multiple de 32. En deux étapes, viser des multiples de 64.
- Images : `frames % 8 == 1` (97, 121...). 24 fps.

## Graphe officiel T2V / I2V (deux étapes, nœuds du cœur de ComfyUI uniquement)
Chargeurs : UNETLoader(unet_name, weight_dtype=default) ; CLIPLoader(type=ltxv) ; VAELoader x2 (vidéo, audio) ;
LatentUpscaleModelLoader(model_name = spatial upscaler x2).
Texte : CLIPTextEncode positif ; négatif "pc game, console game, video game, cartoon, childish, ugly" ;
LTXVConditioning(positive, negative, frame_rate=24).
Latents : EmptyLTXVLatentVideo(width=L/2, height=H/2, length, batch_size=1) ;
LTXVEmptyLatentAudio(frames_number=length, frame_rate=24, batch_size=1, audio_vae) ;
(I2V) image -> [redimensionnement, côté long 1536, lanczos] -> LTXVPreprocess(img_compression=18)
 -> LTXVImgToVideoInplace(vae, image, latent, strength=0.7, bypass=false) ;
LTXVConcatAVLatent(video_latent, audio_latent).
Étape 1 : LTXVDualCFGGuider(model, positive, negative, video_cfg=1, audio_cfg=1) ; KSamplerSelect(euler_ancestral) ;
ManualSigmas("1.0, 0.99375, 0.9875, 0.98125, 0.975, 0.909375, 0.725, 0.421875, 0.0") ; RandomNoise(noise_seed) ;
SamplerCustomAdvanced(noise, guider, sampler, sigmas, latent_image).
Entre les deux : LTXVSeparateAVLatent(av_latent) -> [0] vidéo, [1] audio ;
LTXVLatentUpsampler(samples=vidéo, upscale_model, vae) ;
(I2V) LTXVImgToVideoInplace(strength=1.0) sur le latent agrandi ; LTXVConcatAVLatent(vidéo agrandie, audio étape 1).
Étape 2 : même guider ; RandomNoise(42) ; euler_ancestral ; ManualSigmas("0.85, 0.7250, 0.4219, 0.0").
Sortie : LTXVSeparateAVLatent ; VAEDecodeTiled(tile_size=512, overlap=64, temporal_size=64, temporal_overlap=16) ;
LTXVAudioVAEDecode(samples=audio, audio_vae) ; CreateVideo(images, audio, fps=24) ; SaveVideo(video, filename_prefix, format="auto").
Défaut du template : 1280x720, 5 s, 24 fps (length = 5*24+1 = 121).
Prompt enhancer (optionnel) : TextGenerateLTX2Prompt avec gemma4_e2b_it_int8_convrot.

## Modèles
Les 6 fichiers cités par docs.comfy.org pour T2V/I2V sont dans la liste du script. Tailles vues sur HF :
transformer int8 21.5 Go, text encoder int8 15.4 Go. Le temporal upscaler et le duration head ne servent pas
aux templates T2V/I2V. Variantes existantes : bf16 (42 Go, cartes 48 Go+), dev (non distillé), nvfp4, LoRA distillé.
Non vérifiable d'ici : huggingface.co est bloqué dans le conteneur (pas de test de téléchargement).

## Contraintes côté MCP (docs Claude et RunPod)
- Proxy RunPod (Cloudflare) : 100 s maximum sans réponse, sinon erreur 524. Claude : 240 s par appel d'outil.
  Donc un outil vidéo doit rendre un identifiant de tâche puis être interrogé, pas attendre la fin.
- Claude recommande Streamable HTTP ; SSE est en voie d'abandon.
- SDK Python `mcp` 2.4.1 : `mcp.server.fastmcp` n'existe plus, c'est `mcp.server.mcpserver.MCPServer`.
- Authentification d'un connecteur personnalisé : OAuth, aucune, ou en-tête statique (bêta limitée).
- Nano Banana sur Vertex : identifiants listés par la doc Google : gemini-nano-banana-3, gemini-nano-banana-2.1,
  gemini-3.1-flash-image, gemini-3-pro-image, gemini-2.5-flash-image. `gemini-2.5-flash` ne génère pas d'images.
  Format via `types.ImageConfig(aspect_ratio=...)` (google-genai 3.12).

## Contrat entre ltx.sh et le serveur MCP
ltx.sh lance `/root/ltx-mcp/server.py` avec ces variables : COMFYUI_URL, COMFY_PUBLIC_URL, MCP_PORT,
MCP_PATH (chemin secret), GOOGLE_CLOUD_PROJECT, GOOGLE_CLOUD_LOCATION, GOOGLE_APPLICATION_CREDENTIALS, GEMINI_MODEL.
