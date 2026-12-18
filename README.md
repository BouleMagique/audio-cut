# Audio Cut

Repérer des extraits dans de longs enregistrements de mix (sessions de plusieurs heures,
éventuellement découpées en plusieurs fichiers) et les réassembler en un seul fichier.

Petit serveur local Python (stdlib uniquement) + interface web ; tout le traitement audio passe par **ffmpeg**,
les fichiers ne sont jamais décodés en entier dans le navigateur.

## Lancer

```sh
python3 audiocut.py /chemin/vers/les/enregistrements   # ouvre http://127.0.0.1:8765
```

Options : `--port N`, `--no-browser`. Prérequis : Python ≥ 3.8, `ffmpeg` et `ffprobe` dans le PATH.

## Utilisation

- Choisir un enregistrement dans la liste de gauche (la forme d'onde est calculée puis mise en cache dans `~/.cache/audio-cut`).
- `Espace` lecture · `←`/`→` ±5 s (`Maj` ±30 s) · molette = zoom, `Maj`+molette = défiler.
- `I` / `O` = début / fin à la tête de lecture, ou glisser sur la forme d'onde, ou taper les temps (`1:23:45`).
- `Entrée` ajoute l'extrait à la liste (multi-fichiers, réordonnable, fondus et gain par extrait, sauvegardée dans le navigateur).
- **Assembler** : fondu enchaîné réglable (0 = bout à bout) → fichier dans `<dossier>/extraits/` + un `.json` de la liste.

Formats d'export : WAV 24/16 bits, FLAC, AIFF, ALAC, MP3 320, AAC 256, OGG Vorbis, Opus.
