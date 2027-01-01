# Workflows LTX-2.5 pour le serveur MCP

Deux fichiers au format API de ComfyUI, à poster tels quels sur `/api/prompt` après remplacement des marqueurs.

- `t2v.json` : texte vers vidéo, mode standard.
- `i2v.json` : image vers vidéo, mode standard (l'image devient la première image du clip).
- `t2v_dfr.json` et `i2v_dfr.json` : les mêmes en mode DFR, le réglage « qualité production » officiel. Plus lent.

Ils reprennent le graphe officiel en deux étapes de ComfyUI (templates `video_ltx2_5_t2v` et `video_ltx2_5_i2v`,
ComfyUI commit 507b583 du 31/12/2026) : génération en demi-résolution (8 pas), upscale latent x2, raffinage (3 pas),
puis décodage vidéo et audio dans un seul MP4. Nœuds du cœur de ComfyUI uniquement, aucune extension requise.

## Mode DFR

Repris du template officiel `video_ltx2_5_dfr_i2v` : des images clés de détail (une par seconde) sont générées avec
la vidéo, l'étape 2 utilise en plus un LoRA de détail, et une étape 3 facultative double la fluidité (48 i/s pour la
même durée). Marqueur en plus : `{{temporal}}` (booléen, `true` = étape 3 activée, `false` = sortie à 24 i/s, plus rapide).
Garder 24 i/s en entrée : l'intervalle des images clés est réglé pour 24. Les trois étapes utilisent la même graine.

## Corrections du 1er janvier 2027 (après les premiers rendus réels)

Constat sur le pod : le visage dérive dans les deux modes, et en DFR la première image est floue et les enseignes se
déforment. Les fichiers ont été rapprochés du code de référence de Lightricks (dépôt LTX-2, `ltx_pipelines`). Les
versions d'avant sont dans `officiel/`.

- `i2v.json` : force de l'image à l'étape 1 passée de 0.7 à 1.0 (la première image reste exactement la photo), et
  l'étape 2 reçoit l'image non compressée, comme dans l'exemple deux étapes de ComfyUI-LTXVideo.
- `i2v_dfr.json` : l'image n'est plus réduite à 25 % avant d'être injectée (le code de référence l'encode à la taille
  de chaque étape). LoRA de détail à 0.5 au lieu de 1.0 (`DETAILING_LORA_STRENGTH = 0.5` dans le code de référence).
- `t2v_dfr.json` : LoRA de détail à 0.5.

Réglages laissés tels quels, à essayer ensuite si besoin : sampler `euler` en DFR (le code de référence utilise
`euler_ancestral` pour LTX-2.5), compression de l'image `img_compression` 18 (valeur d'entraînement du modèle),
sigmas de l'étape 2. Si la vidéo devient trop figée avec la force 1.0, revenir à 0.7 (nœud `33` de `i2v.json`).

**Confirmé par de nouveaux rendus** le même jour (L40S, un plan de test, même image et même graine, jugé à l'œil) :

| Réglage | Calcul pour 5 s | Constat |
|---|---|---|
| 1280 x 704, standard | 42 s | visage un peu mou, enseignes qui se déforment en fin de clip |
| 1920 x 1088, standard | 82 s | visage plus fidèle à la photo, peau détaillée, enseignes lisibles |
| 1920 x 1088, production (DFR) | 117 s | peau et yeux plus nets, première image nette, mouvement plus ample, mais visage un peu moins fidèle en fin de clip qu'en standard |
| idem avec l'étape 3 (48 i/s) | 421 s | plus fluide, mais image plus douce, non retenu par défaut |
| décodage `temporal_size` 256 au lieu de 64 | 82 s | **retenu** : supprime les sauts, voir ci-dessous |
| étape 2 démarrée à 0.909 au lieu de 0.85 | 138 s | pas de gain visible, non retenu |

**Sauts dans l'image.** Avec `temporal_size` 64, le décodeur traite la vidéo par tranches de 64 images puis les fond
ensemble. Chaque tranche invente un grain un peu différent : la texture change d'un coup à chaque raccord. En production
(recouvrement de 8 images), un plan fixe de 5 s sautait ainsi aux images 56 et 112, soit 2,3 s et 4,7 s. Avec
`temporal_size` 256, un plan de 10 s à 24 i/s tient en une seule tranche : plus de raccord, même temps de calcul.
Ce défaut ne se voit pas sur des images fixes, il faut comparer les images qui se suivent. Une sortie à 48 i/s de plus
de 5 s garde des raccords.

Le Full HD est donc la taille par défaut du serveur MCP. Le 1280 x 704 reste disponible : `quality="brouillon"`.

Levier principal : la taille. En 1280 x 704, l'étape 1 travaille sur une grille de 20 x 11 cases,
donc un visage tient sur quelques cases. Lightricks règle par défaut son exemple en 1920 x 1088 (étape 1 en 960 x 544).

## Finition : `upscale.json`

Agrandit un clip et lui redonne du détail avec SeedVR2 7B (Apache 2.0, nœuds du cœur de ComfyUI), outil MCP
`upscale_video`. Marqueurs : `{{video}}` (nom renvoyé par `/api/upload/image`), `{{width}}` et `{{height}}` (taille finale, nombres pairs),
`{{strength}}` (part de SeedVR2 mélangée à l'original), `{{prefix}}`. Sortie : nœud `15`.

À 1.0, SeedVR2 rend très net mais accentue les grains de beauté et les imperfections de la peau. Le mélange à 0.5
garde le gain de netteté avec un rendu naturel. Il ne corrige pas un visage qui a déjà dérivé. Compter environ
2 min 30 de calcul pour 5 s en 1920 x 1088. Le serveur MCP traite le clip par morceaux puis les fond ensemble :
5 s en 1440p d'un seul tenant ont saturé les 62 Go de mémoire vive du pod et arrêté ComfyUI.

## Marqueurs à remplacer

| Marqueur | Type | Remarque |
|---|---|---|
| `{{prompt}}` | texte | Prompt détaillé, en anglais de préférence. Les dialogues et les sons se décrivent dans le prompt. |
| `{{negative_prompt}}` | texte | Sans effet avec le modèle distillé (CFG 1). Une chaîne vide convient. |
| `{{width}}`, `{{height}}` | entier | Taille finale. Multiples de 64. |
| `{{frames}}` | entier | `8k + 1` (121 = 5 s à 24 i/s). Maximum 1000. |
| `{{fps}}` | nombre | 24 recommandé. Apparaît à trois endroits. |
| `{{seed}}` | entier | Graine de l'étape 1. L'étape 2 garde la graine 42, comme l'officiel. |
| `{{prefix}}` | texte | Préfixe du fichier de sortie, par exemple `video/plan01`. |
| `{{image}}` | texte | `i2v.json` seulement : nom renvoyé par `/api/upload/image`. |

Pas de marqueur `{{steps}}` ni `{{seconds}}` : les pas sont fixés par les sigmas officiels du modèle distillé.

## Tailles conseillées

| Format | Brouillon | Standard et production |
|---|---|---|
| 16:9 | 1280 x 704 | 1920 x 1088 |
| 9:16 | 704 x 1280 | 1088 x 1920 |
| 1:1 | 960 x 960 | 1408 x 1408 |
| 4:3 | 1024 x 768 | 1664 x 1280 |
| 3:4 | 768 x 1024 | 1280 x 1664 |

Durée : 5 s par défaut (121 images). 10 s (241 images) reste raisonnable. Les limites réelles dépendent de la
mémoire de la carte et n'ont pas été mesurées.

## Sortie

Nœud `27` (`SaveVideo`). Dans `/api/history/<id>`, le fichier est sous `outputs["27"]["images"][0]`
(`filename`, `subfolder`, `type`), en MP4 H.264 avec piste audio.

## Modèles utilisés

- `diffusion_models/ltx-2.5-22b-distilled-transformer-comfy-int8-convrot.safetensors`
- `text_encoders/gemma4-12b-with-proj-ltx-2.5-bf16.safetensors` (profil L40S de `modeles/liste_modeles_corrigee.sh`).
  Avec le profil 24 à 32 Go, remplacer ce nom par `gemma4-12b-with-proj-ltx-2.5-comfy-int8-convrot.safetensors` (nœud `2`).
- `vae/ltx-2.5-video-vae-bf16.safetensors`
- `vae/ltx-2.5-audio-vae-bf16.safetensors`
- `latent_upscale_models/ltx-2.5-latent-spatial-upscaler-x2-bf16-1.0.safetensors`

En plus pour le mode DFR :

- `latent_upscale_models/ltx-2.5-latent-temporal-upscaler-x2-bf16-1.0.safetensors`
- `loras/ltx-2.5-22b-ic-lora-pixel-spatial-upscaler-x2-1.0.safetensors`

Pour la finition (`upscale.json`) :

- `diffusion_models/seedvr2_7b_fp16.safetensors`
- `vae/seedvr2_ema_vae_fp16.safetensors`

Non utilisés ici : le duration head et le petit Gemma du prompt enhancer.

## Ce qui a été vérifié

Les quatre fichiers ont été soumis à un vrai ComfyUI (même commit, mode CPU, fichiers de modèles vides) :
la validation passe sans erreur de nœud. La génération elle-même n'a pas été testée, faute de carte graphique
et de modèles.
