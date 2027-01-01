# Listes verifiees le 2027-01-01 sur les pages publiques de Hugging Face.
# Deux depots "gated" : accepter la licence sur CHACUN avec le meme compte :
#   https://huggingface.co/Lightricks/LTX-2.5
#   https://huggingface.co/Lightricks/LTX-2.5-22b-IC-LoRA-Pixel-Spatial-Upscaler

# ---------- PROFIL L40S (48 Go) : RECOMMANDE (environ 62 Go sur disque) ----------
# Memes fichiers que le workflow DFR officiel de ComfyUI : transformer int8 + encodeur de texte pleine precision.
# Monter le controle du disque libre de 70 Go a 90 Go.
liste_modeles() {
  cat <<'LISTE'
diffusion_models|ltx-2.5-22b-distilled-transformer-comfy-int8-convrot.safetensors|Lightricks/LTX-2.5/resolve/main/diffusion_models/ltx-2.5-22b-distilled-transformer-comfy-int8-convrot.safetensors
text_encoders|gemma4-12b-with-proj-ltx-2.5-bf16.safetensors|Lightricks/LTX-2.5/resolve/main/text_encoders/gemma4-12b-with-proj-ltx-2.5-bf16.safetensors
text_encoders|gemma4_e2b_it_bf16.safetensors|Comfy-Org/gemma-4/resolve/main/text_encoders/gemma4_e2b_it_bf16.safetensors
vae|ltx-2.5-video-vae-bf16.safetensors|Lightricks/LTX-2.5/resolve/main/vae/ltx-2.5-video-vae-bf16.safetensors
vae|ltx-2.5-audio-vae-bf16.safetensors|Lightricks/LTX-2.5/resolve/main/vae/ltx-2.5-audio-vae-bf16.safetensors
latent_upscale_models|ltx-2.5-latent-spatial-upscaler-x2-bf16-1.0.safetensors|Lightricks/LTX-2.5/resolve/main/latent_upscale_models/ltx-2.5-latent-spatial-upscaler-x2-bf16-1.0.safetensors
latent_upscale_models|ltx-2.5-latent-temporal-upscaler-x2-bf16-1.0.safetensors|Lightricks/LTX-2.5/resolve/main/latent_upscale_models/ltx-2.5-latent-temporal-upscaler-x2-bf16-1.0.safetensors
model_patches|ltx-2.5-duration-head-bf16.safetensors|Lightricks/LTX-2.5/resolve/main/model_patches/ltx-2.5-duration-head-bf16.safetensors
loras|ltx-2.5-22b-ic-lora-pixel-spatial-upscaler-x2-1.0.safetensors|Lightricks/LTX-2.5-22b-IC-LoRA-Pixel-Spatial-Upscaler/resolve/main/ltx-2.5-22b-ic-lora-pixel-spatial-upscaler-x2-1.0.safetensors
LISTE
}

# ---------- PROFIL A : carte 24 a 32 Go (environ 46 Go sur disque) ----------
liste_modeles() {
  cat <<'LISTE'
diffusion_models|ltx-2.5-22b-distilled-transformer-comfy-int8-convrot.safetensors|Lightricks/LTX-2.5/resolve/main/diffusion_models/ltx-2.5-22b-distilled-transformer-comfy-int8-convrot.safetensors
text_encoders|gemma4-12b-with-proj-ltx-2.5-comfy-int8-convrot.safetensors|Lightricks/LTX-2.5/resolve/main/text_encoders/gemma4-12b-with-proj-ltx-2.5-comfy-int8-convrot.safetensors
text_encoders|gemma4_e2b_it_int8_convrot.safetensors|Comfy-Org/gemma-4/resolve/main/text_encoders/gemma4_e2b_it_int8_convrot.safetensors
vae|ltx-2.5-video-vae-bf16.safetensors|Lightricks/LTX-2.5/resolve/main/vae/ltx-2.5-video-vae-bf16.safetensors
vae|ltx-2.5-audio-vae-bf16.safetensors|Lightricks/LTX-2.5/resolve/main/vae/ltx-2.5-audio-vae-bf16.safetensors
latent_upscale_models|ltx-2.5-latent-spatial-upscaler-x2-bf16-1.0.safetensors|Lightricks/LTX-2.5/resolve/main/latent_upscale_models/ltx-2.5-latent-spatial-upscaler-x2-bf16-1.0.safetensors
latent_upscale_models|ltx-2.5-latent-temporal-upscaler-x2-bf16-1.0.safetensors|Lightricks/LTX-2.5/resolve/main/latent_upscale_models/ltx-2.5-latent-temporal-upscaler-x2-bf16-1.0.safetensors
model_patches|ltx-2.5-duration-head-bf16.safetensors|Lightricks/LTX-2.5/resolve/main/model_patches/ltx-2.5-duration-head-bf16.safetensors
loras|ltx-2.5-22b-ic-lora-pixel-spatial-upscaler-x2-1.0.safetensors|Lightricks/LTX-2.5-22b-IC-LoRA-Pixel-Spatial-Upscaler/resolve/main/ltx-2.5-22b-ic-lora-pixel-spatial-upscaler-x2-1.0.safetensors
LISTE
}

# ---------- PROFIL B : carte 48 Go ou plus, qualite maximale (environ 82 Go sur disque) ----------
# Penser a monter le controle du disque libre de 70 Go a 110 Go.
liste_modeles() {
  cat <<'LISTE'
diffusion_models|ltx-2.5-22b-distilled-transformer-bf16.safetensors|Lightricks/LTX-2.5/resolve/main/diffusion_models/ltx-2.5-22b-distilled-transformer-bf16.safetensors
text_encoders|gemma4-12b-with-proj-ltx-2.5-bf16.safetensors|Lightricks/LTX-2.5/resolve/main/text_encoders/gemma4-12b-with-proj-ltx-2.5-bf16.safetensors
text_encoders|gemma4_e2b_it_bf16.safetensors|Comfy-Org/gemma-4/resolve/main/text_encoders/gemma4_e2b_it_bf16.safetensors
vae|ltx-2.5-video-vae-bf16.safetensors|Lightricks/LTX-2.5/resolve/main/vae/ltx-2.5-video-vae-bf16.safetensors
vae|ltx-2.5-audio-vae-bf16.safetensors|Lightricks/LTX-2.5/resolve/main/vae/ltx-2.5-audio-vae-bf16.safetensors
latent_upscale_models|ltx-2.5-latent-spatial-upscaler-x2-bf16-1.0.safetensors|Lightricks/LTX-2.5/resolve/main/latent_upscale_models/ltx-2.5-latent-spatial-upscaler-x2-bf16-1.0.safetensors
latent_upscale_models|ltx-2.5-latent-temporal-upscaler-x2-bf16-1.0.safetensors|Lightricks/LTX-2.5/resolve/main/latent_upscale_models/ltx-2.5-latent-temporal-upscaler-x2-bf16-1.0.safetensors
model_patches|ltx-2.5-duration-head-bf16.safetensors|Lightricks/LTX-2.5/resolve/main/model_patches/ltx-2.5-duration-head-bf16.safetensors
loras|ltx-2.5-22b-ic-lora-pixel-spatial-upscaler-x2-1.0.safetensors|Lightricks/LTX-2.5-22b-IC-LoRA-Pixel-Spatial-Upscaler/resolve/main/ltx-2.5-22b-ic-lora-pixel-spatial-upscaler-x2-1.0.safetensors
LISTE
}
