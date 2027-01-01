# Contribuer

Merci de ton intérêt pour Dream-Studio.

## Règles simples

- **Ne modifie pas `install-runpod.sh` ni `runpod/install-runpod-a-coller.txt` à la main.** Ils sont fabriqués. Modifie les sources
  (`runpod/sources/`, `mcp/server.py`, `workflows/`, `images-realistes/`) puis lance `bash runpod/sources/assembler.sh`
  et envoie le résultat avec ta modification.
- **Aucun secret dans le dépôt** : pas de token, pas de fichier de clé Google, pas d'identifiant de projet,
  pas d'adresse de pod. Tout passe par des variables d'environnement (voir `.env.example`).
- **Dis ce que tu as testé.** Carte graphique, durée, résolution, et ce qui n'a pas été essayé.
- Un sujet par demande de fusion, avec une description courte de ce qui change et pourquoi.

## Signaler un problème

Ouvre un ticket avec : la carte graphique, la commande lancée, et la fin de `dream logs` ou `dream mcplog`.
Retire l'adresse secrète du MCP avant de coller un journal.
