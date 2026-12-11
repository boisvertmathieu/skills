# session-retro

Rétrospective quotidienne et automatique des sessions **GitHub Copilot CLI**. Chaque jour, sur le poste du développeur, un job analyse les sessions terminées. Pour chaque agent ou skill utilisé, il classe ce qui s'est passé en `erreur`, `bon_coup` ou `amelioration`, puis envoie le résultat en logs OTLP/HTTP à une application d'observabilité.

Le but est d'améliorer les agents et les skills, pas d'évaluer les personnes. Le job n'envoie que des métadonnées : aucun texte de session ne quitte le poste.

## Ce qui est collecté

Un **finding** par constat, envoyé comme une LogRecord OTLP. Il ne contient que ces champs, tous fermés :

| Champ | Contenu |
|---|---|
| `id_finding`, `id_session`, `id_dev` | pseudonymes HMAC-SHA256 (64 caractères hexadécimaux) |
| `date_session`, `date_analyse` | dates arrondies à l'heure, en UTC |
| `cible.type` | `agent` ou `skill` |
| `cible.nom` | nom de la liste autorisée (agents et skills intégrés, et noms partagés ajoutés à la liste), sinon `autre` |
| `cible.nom_hmac` | pseudonyme HMAC du nom, pour regrouper les `autre` sans les révéler |
| `cible.origine` | `integre`, `personnel`, `projet`, `plugin`, `distant` ou `inconnue` |
| `cible.declenchement` | `utilisateur`, `agent`, `contexte` ou `inconnu` |
| `cible.sha256` | empreinte de la définition (SKILL.md ou fichier d'agent), ou absente |
| `type` | nature de l'observation (énumération de 12 valeurs, par ex. `echec_execution`, `bonne_delegation`) |
| `categorie` | `erreur`, `bon_coup` ou `amelioration` |
| `suggestions` | 0 à 4 codes du catalogue (par ex. `PREREQUIS_A_DOCUMENTER`) |
| `severite` | `info`, `faible`, `moyenne`, `elevee` ou `critique` |
| `confiance` | nombre entre 0 et 1 |
| `compteurs` | entiers : invocations, appels d'outils, échecs d'outils, refus de permission, messages de l'utilisateur, interruptions, erreurs, durée en secondes, tokens |

Les attributs OTLP sont préfixés par `session_retro.`. La ressource ne porte que `service.name` et `service.version` : pas de nom d'hôte ni d'utilisateur. Le contrat complet est dans [`schema/finding.schema.json`](schema/finding.schema.json), et le catalogue des codes dans [`SKILL.md`](SKILL.md).

## Ce qui n'est pas collecté

- Aucun message, réponse, extrait, code, diff, commande ou sortie d'outil.
- Aucun chemin, nom de fichier, nom de dépôt ou de branche, ni URL.
- Aucun secret : un validateur strict refuse toute valeur hors des énumérations, des nombres, des dates et des pseudonymes.
- Aucun identifiant en clair : ni session, ni développeur, ni nom d'agent ou de skill hors de la liste autorisée.
- Aucun nom d'hôte, adresse IP du poste ou nom d'utilisateur dans les attributs.

## Fonctionnement

1. **Lecture** (`scripts/copilot_format.py`, seul module qui connaît le format de Copilot CLI) : les sessions de `~/.copilot/session-state/` sont lues en lecture seule. Seules les colonnes `id`, `created_at` et `updated_at` de la table `sessions` de `~/.copilot/session-store.db` sont lues.
2. **Extraction déterministe** (`scripts/extract.py`) : pour chaque agent ou skill utilisé, des compteurs et une courte chronologie. Les extraits sont nettoyés des secrets évidents et tronqués à 240 caractères.
3. **Classification locale** (`scripts/llm.py`) : `copilot -p` reçoit les consignes de `SKILL.md` et ce résumé. Il tourne **sans aucun outil**, sans MCP, sans instructions personnalisées et sans synchronisation de session. Le texte du résumé va au service de modèles de Copilot, comme pendant la session d'origine. Avec `SESSION_RETRO_EXCERPTS=0`, il ne contient plus aucun texte de la session.
4. **Validation stricte** (`scripts/validate.py`) : la réponse doit être exactement conforme à `$defs/sortie_modele`, sinon la session est rejetée. Le finding complété (pseudonymes, dates, compteurs) est revalidé.
5. **Export** (`scripts/otlp.py`) : les findings passent par une file locale. Juste avant l'envoi, la charge OTLP est reconstruite et revalidée. Les erreurs réseau, 408, 429 et 5xx sont reprises avec un délai croissant. Hors ligne, la file attend la prochaine exécution.
6. **Idempotence** (`scripts/state.py`) : une session analysée ne l'est plus jamais, et un finding accepté par le collecteur n'est plus renvoyé. Les identifiants de findings sont stables, ce qui permet aussi de dédoublonner à la réception.

**Plafonds par exécution** : 20 sessions, 150 000 tokens au total, 20 000 tokens de résumé par session, sessions des 14 derniers jours. Une session est considérée comme terminée si elle s'est fermée normalement, ou après 24 h d'inactivité.

## Installation

Prérequis : Copilot CLI connecté (`copilot login`), `python3` 3.8 ou plus, `bash` et `flock` (paquet `util-linux`). Sous WSL, le timer systemd demande `[boot]` / `systemd=true` dans `/etc/wsl.conf`. Sinon, l'installation utilise le Planificateur de tâches Windows.

```bash
bash skills/session-retro/scripts/install.sh
```

Le script est idempotent. Il :

1. copie le skill dans `~/.copilot/skills/session-retro/` (sauf avec `--sur-place`) ;
2. crée `~/.config/session-retro/` en mode 700, avec `config.env`, `otlp-headers`, `noms-autorises.txt` et `hmac.key` en mode 600, sans jamais écraser un fichier existant ;
3. mémorise l'emplacement de `copilot` et de `node`, car un service planifié n'a pas le PATH d'un terminal ;
4. planifie l'exécution quotidienne : timer systemd utilisateur (`Persistent=true`) ; à défaut, sous WSL, tâche Windows qui lance `wsl.exe` (`StartWhenAvailable`) ; à défaut, rien (le script le signale) ;
5. affiche l'état.

Options : `--planificateur auto|systemd|windows|aucun`, `--heure HH:MM` (12:40 par défaut, avec un délai aléatoire de 20 minutes au plus sous systemd), `--sur-place`, `--destination DOSSIER`, `--cle-hmac FICHIER`.

Ensuite :

1. Dans `~/.config/session-retro/config.env`, remplacez `SESSION_RETRO_OTLP_ENDPOINT` par l'URL de votre collecteur (`/v1/logs` est ajouté automatiquement). Tant que la valeur fictive reste en place, rien n'est envoyé et les findings attendent dans la file.
2. Dans `~/.config/session-retro/otlp-headers`, mettez les en-têtes d'authentification, un `Nom=valeur` par ligne (par ex. `Authorization=Bearer …`).
3. Pour relier les pseudonymes de tous les postes, distribuez la **même clé HMAC** (`install.sh --cle-hmac /chemin/vers/cle`) par un canal sûr. Une clé par poste convient si les données n'ont pas à être croisées entre postes.
4. Ajoutez à `~/.config/session-retro/noms-autorises.txt` les noms d'agents et de skills partagés qui peuvent apparaître en clair.
5. Vérifiez :

```bash
python3 ~/.copilot/skills/session-retro/scripts/session_retro.py --status
```
```bash
python3 ~/.copilot/skills/session-retro/scripts/session_retro.py --dry-run --max-sessions 1
```

`--dry-run` appelle le modèle et affiche la charge OTLP, mais n'envoie rien et ne marque aucune session. Il n'enregistre que l'identifiant de sa propre session d'analyse, pour l'exclure plus tard.

## Exploitation

| Commande | Effet |
|---|---|
| `session_retro.py --status` | dernière exécution, sessions par statut, file d'export, planification |
| `session_retro.py --dry-run` | simulation complète, charge OTLP affichée |
| `session_retro.py --digest <id>` | résumé local d'une session, sans appel au modèle (rien ne sort) |
| `session_retro.py --session <id>` | analyse d'une seule session, même récente |
| `session_retro.py --max-sessions N --max-tokens N` | plafonds pour cette exécution |
| `scripts/run.sh` | exécution planifiée, sous verrou `flock` (une seule à la fois) |
| `journalctl --user -u session-retro` | journaux du timer systemd |

Toutes les options de `config.env` peuvent aussi être passées en variables d'environnement. Le fichier [`config/config.example.env`](config/config.example.env) les documente.

Fichiers locaux, dans `~/.local/state/session-retro/` :
- `state.json` : état d'idempotence (identifiants et statuts, aucun texte) ;
- `file/` : findings validés en attente d'envoi (au plus 500 fichiers et 30 jours) ;
- `rejets/` : charges refusées par le collecteur (HTTP 400 ou 413), à examiner.

## Désinstallation

```bash
bash ~/.copilot/skills/session-retro/scripts/uninstall.sh
```

Le script est idempotent. Il retire le timer, la tâche Windows et la copie installée du skill. Il conserve la configuration et la clé HMAC, pour qu'une réinstallation garde les mêmes pseudonymes. `--purger` supprime aussi la configuration, la clé, l'état et la file.

## Tests

```bash
cd skills/session-retro && python3 -m unittest discover -s tests -t tests
```

Les tests n'utilisent que la bibliothèque standard. Ils remplacent `copilot` par `tests/fake_copilot.py` et le collecteur par un serveur HTTP local. Ils couvrent :
- l'extracteur, sur des fixtures synthétiques (`tests/fixtures/`, régénérables avec `tests/generer_fixtures.py`) ;
- le rejet des sorties malformées : texte autour du JSON, clé en trop, code inventé, référence inconnue, doublon, NaN, incohérences catégorie, sévérité ou type ;
- l'anti-fuite : aucun secret, chemin, code ou morceau de texte des fixtures dans la charge OTLP, et uniquement des valeurs fermées ;
- l'idempotence : relance, file hors ligne puis reprise, plafonds, verrou, exclusion des sessions d'analyse.

## À VALIDER

Le format des sessions de Copilot CLI n'est pas documenté. Il a été déduit de la version 1.0.124 (aide intégrée et types du SDK fournis avec le CLI), sans échantillon réel. Avant un déploiement large, vérifiez sur un poste les points listés dans [`references/format-copilot.md`](references/format-copilot.md), notamment :

- l'enveloppe des événements de `events.jsonl` et les champs lus pour `skill.invoked`, `subagent.*`, `tool.execution_*`, `permission.completed` et `session.shutdown` ;
- l'association entre `agentId` et le `toolCallId` d'un sous-agent ;
- l'identifiant du niveau Copilot Fusion (`--fusion-tier standard`) : l'option existe dans le code, mais n'apparaît pas dans `copilot --help` ;
- que `--excluded-tools` et `--deny-tool` répétés retirent bien tous les outils en mode `-p` ;
- la structure du fichier `--usage-output-file`, utilisée pour compter les tokens (sinon, le budget repose sur une estimation) ;
- l'emplacement des définitions d'agents personnalisés (`~/.copilot/agents/`, `.github/agents/`) ;
- sous Windows : l'enregistrement de la tâche depuis un chemin `\\wsl.localhost\…`, et la console qui peut s'afficher brièvement au lancement de `wsl.exe`.

Si le format diffère, seul `scripts/copilot_format.py` est à adapter.

## Texte de transparence pour les développeurs

> **Rétrospective automatique des sessions Copilot CLI**
>
> Une fois par jour, un script local analyse vos sessions Copilot CLI terminées pour repérer ce qui fonctionne et ce qui coince dans les agents et les skills que vous utilisez. Le script tourne sur votre poste. La classification passe par Copilot CLI, comme vos sessions : le modèle reçoit un résumé de la session, nettoyé des secrets évidents, et aucun outil, donc aucun accès à vos fichiers ni à vos commandes.
>
> **Ce qui est envoyé :** uniquement des catégories (erreur, bon coup, amélioration), des codes de suggestion tirés d'une liste fermée, des compteurs (nombre d'appels d'outils, durée, tokens…) et des dates arrondies à l'heure. Votre identité et vos identifiants de session sont remplacés par des pseudonymes (HMAC).
>
> **Ce qui n'est jamais envoyé :** vos messages, le code, les commandes, les chemins, les noms de dépôts ou de fichiers, les secrets. Un validateur bloque tout envoi qui contiendrait autre chose que des valeurs prévues.
>
> **Le but** est d'améliorer les agents et les skills, pas d'évaluer les personnes.
>
> Pour voir ce qui serait envoyé : `session_retro.py --dry-run`. Pour voir l'état local : `session_retro.py --status`. Pour arrêter : `uninstall.sh`.
