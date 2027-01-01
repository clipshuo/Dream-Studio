# 🎬 Dream-Studio

Un studio de génération d'images et de vidéos, à soi, piloté par une IA.

Tu donnes une idée ou un script à ton assistant (Claude, par exemple). Il découpe l'histoire en plans,
crée les images, anime chaque plan, puis monte le film. Tout tourne sur un pod GPU loué à l'heure,
avec des modèles ouverts.

> **État du projet : version de départ, en cours de rodage.**
> Les premiers rendus sur une vraie carte datent du 1er janvier 2027 et ont déjà amené des corrections.
> Le détail est [plus bas](#-ce-qui-est-testé-et-ce-qui-ne-lest-pas). À lire avant de s'en servir.

## ✨ Ce que ça fait

| Étape | Outil |
|---|---|
| Idée ou script vers une liste de plans | Serveur MCP (`mcp/server.py`) |
| Images | Nano Banana (Google Vertex AI) ou Krea 2 Turbo sur le pod pour le réalisme |
| Animation des plans, avec le son | LTX-2.5 dans ComfyUI |
| Montage final | ffmpeg |

```
Assistant IA  ──MCP──►  Serveur MCP (port 8189)  ──►  ComfyUI (port 7860)  ──►  LTX-2.5, Krea 2
                              │
                              └──►  Vertex AI (Nano Banana)
```

## 🚀 Démarrage rapide

Matériel visé : un pod RunPod avec une carte de 48 Go (L40S), template PyTorch récent, environ 90 Go de disque libre.
Un profil 24 à 32 Go existe aussi.

1. Accepte la licence de LTX-2.5 sur <https://huggingface.co/Lightricks/LTX-2.5>, puis crée un token de lecture
   sur <https://huggingface.co/settings/tokens>.
2. Dans RunPod, expose le port HTTP `8189` (et `7860` seulement si tu veux ouvrir ComfyUI).
3. Dans le terminal du pod :
   ```bash
   git clone https://github.com/clipshuo/Dream-Studio.git /root/Dream-Studio
   bash /root/Dream-Studio/install-runpod.sh install
   ```
   Le script demande ton token Hugging Face en saisie masquée. Il n'est écrit nulle part.
   L'installation reprend où elle s'était arrêtée si on la relance.
4. Ensuite, tout passe par la commande `dream` (voir plus bas).
5. À la fin, le script affiche l'adresse du MCP. Ajoute-la comme connecteur personnalisé dans ton assistant.
   **Cette adresse contient un secret : ne la partage pas.**

Pour les images Nano Banana, dépose le fichier de clé du compte de service Google sur le pod sous
`/root/vertex-key.json`, puis lance `dream mcp-install`. Sans lui, les vidéos marchent, pas les images Nano Banana.

### Commandes

| Commande | Effet |
|---|---|
| `dream` | Suivi en direct (GPU, ComfyUI, MCP) |
| `dream install` | Installe ou reprend l'installation |
| `dream start` / `dream stop` | Démarre ou arrête ComfyUI |
| `dream ouvrir` / `dream fermer` | Rend ComfyUI public (sans mot de passe) ou privé |
| `dream mcp` / `dream stopmcp` | Démarre ou arrête le serveur MCP |
| `dream mcp-install` | Réinstalle le serveur MCP seul, sans toucher à ComfyUI ni aux modèles |
| `dream adresse` | Affiche les adresses (celle du MCP contient le secret) |
| `dream secret` | Change l'adresse secrète du MCP |
| `dream logs` / `dream mcplog` | Journaux de ComfyUI et du MCP |

## 📁 Contenu du dépôt

| Dossier | Contenu |
|---|---|
| [`install-runpod.sh`](install-runpod.sh) | Le script d'installation complet. Il est **fabriqué**, ne pas le modifier à la main. |
| [`runpod/sources/`](runpod/sources/) | Les morceaux du script (`install.head`, `install.tail`) et `assembler.sh` qui les réunit. |
| [`mcp/`](mcp/) | Le serveur MCP : projets, storyboard, images, animation, montage. |
| [`workflows/`](workflows/) | 4 workflows LTX-2.5 pour ComfyUI (texte ou image vers vidéo, standard et DFR). Voir son [README](workflows/README.md). `officiel/` garde les versions d'avant correction. |
| [`images-realistes/`](images-realistes/) | Workflow Krea 2 Turbo et styles de photo. |
| [`modeles/`](modeles/) | Listes de modèles par taille de carte. |
| [`docs/`](docs/) | Constats techniques vérifiés pendant la construction. |

### Refabriquer le script

Après toute modification d'un workflow, du serveur MCP ou des sources :

```bash
bash runpod/sources/assembler.sh
```

## ⚙️ Réglages

Tout passe par des variables d'environnement, rien n'est écrit en dur. La liste est dans [`.env.example`](.env.example).
Sur le pod, les réglages sont gardés dans `/root/dream-studio.env`, lisible par root seul.

## 🔒 Sécurité

- Le serveur MCP est servi sous un chemin secret tiré au hasard. Qui a l'adresse a l'accès. `dream secret` la change.
- ComfyUI reste privé par défaut. `dream ouvrir` le rend public **sans mot de passe**.
- Le token Hugging Face n'est envoyé qu'à huggingface.co.
- Ne mets jamais dans Git un token, un fichier de clé, ou l'adresse de ton pod.

## 🧪 Ce qui est testé et ce qui ne l'est pas

**Vérifié** (sans carte graphique, avec des fichiers de modèles vides) :

- la syntaxe du script et son assemblage ;
- l'extraction du serveur et des workflows, les commandes start, stop, ouvrir, fermer, mcp, secret ;
- un appel MCP par le chemin secret ;
- les 4 workflows vidéo, acceptés par un vrai ComfyUI (commit 507b583) jusqu'au chargement des modèles.

**Premiers rendus réels** (L40S, 1er janvier 2027) : l'installation et la génération ont tourné sur un pod.
Constat : le visage dérive en image vers vidéo, et en mode DFR la première image est floue. Les workflows ont été
corrigés en conséquence, et de nouveaux rendus en Full HD confirment un visage plus fidèle et des enseignes lisibles
sur les plans de test (mesures dans [`workflows/README.md`](workflows/README.md)). Un plan de 5 s en Full HD demande
environ 1 min 20 de calcul en standard, 2 min en production.

**Limite connue** : quand un personnage marche vers la caméra, son visage change encore un peu au fil du clip. Un plan
rapproché, un personnage posé et une caméra lente le gardent mieux.

**Pas encore mesuré** : la qualité sur des plans longs, le profil 24 à 32 Go.

Attends-toi donc à d'autres corrections.

## 📜 Licences

**Le code de ce dépôt est sous licence [Apache 2.0](LICENSE).** Tu peux l'utiliser, le modifier et le redistribuer,
y compris en entreprise, en gardant les mentions de [NOTICE](NOTICE).

Cette licence ne couvre que le code du dépôt. Les modèles et outils ne sont pas fournis ici : ils sont téléchargés
à l'installation et **chaque utilisateur doit accepter et respecter leur propre licence**.

| Élément | Licence | À retenir |
|---|---|---|
| LTX-2.5 (Lightricks) | LTX-2.x Community License | Usage commercial gratuit sous 10 M$ de revenus par an. Interdit de concurrencer les offres de Lightricks. Les vidéos doivent être signalées comme générées par IA. |
| Krea 2 Turbo | Krea Community License | Usage commercial gratuit sous 1 M$ de revenus sur 12 mois glissants. Un filtre de contenu est exigé : **le script n'en installe pas encore**. |
| SeedVR2 7B (upscaler vidéo) | Apache 2.0 | Libre. |
| Gemma 4 (encodeur de texte) | Apache 2.0 | Libre. |
| Nano Banana (Google Vertex AI) | Conditions de Google Cloud | Service payant. |
| ComfyUI | GPL-3.0 | Installé à part, non copié dans ce dépôt. |
| Templates de workflows Comfy Org | MIT | Nos workflows en sont dérivés, voir [NOTICE](NOTICE). |

Ces points ont été lus dans les textes des licences le 1er janvier 2027. Ce n'est pas un avis juridique, et les
licences peuvent changer : vérifie toujours la page officielle de chaque modèle.

## 🤝 Contribuer

Voir [CONTRIBUTING.md](CONTRIBUTING.md).
