# session-retro

Rétrospective quotidienne et automatique des sessions **GitHub Copilot CLI**. Chaque jour, sur le poste du développeur, un job analyse les sessions terminées. Pour chaque agent ou skill utilisé, il classe ce qui s'est passé en `erreur`, `bon_coup` ou `amelioration`, puis envoie le résultat en logs OTLP/HTTP à une application d'observabilité.

Le but est d'améliorer les agents et les skills, pas d'évaluer les personnes. **Deux destinations sont à distinguer** : le service de modèles Copilot reçoit un résumé structuré, sans extrait par défaut ; le collecteur OTLP ne reçoit que des constats pseudonymisés. Seuls `--digest` et `--status` fonctionnent sans appeler l'un ou l'autre.

> **Mise à jour depuis 1.0** : l'installateur conserve `config.env`, mais l'ancienne valeur par défaut `SESSION_RETRO_EXCERPTS=1` ne transmet plus d'extraits, y compris dans l'environnement. Remplacez-la par `0` pour lever l'avertissement. Seule la valeur explicite `copilot` active les extraits. Vérifiez `--status`. Configurez un collecteur HTTPS et un fichier `otlp-headers` privé si vous utilisiez les en-têtes OTEL globaux. Les empreintes SHA-256 de définitions ne sont plus exportées, même lors de la reprise d'une ancienne file.

## Ce que reçoit le collecteur OTLP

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
| `type` | nature de l'observation (énumération de 12 valeurs, par ex. `echec_execution`, `bonne_delegation`) |
| `categorie` | `erreur`, `bon_coup` ou `amelioration` |
| `suggestions` | 0 à 4 codes du catalogue (par ex. `PREREQUIS_A_DOCUMENTER`) |
| `severite` | `info`, `faible`, `moyenne`, `elevee` ou `critique` |
| `confiance` | de 0,3 à 1 pour les nouveaux constats, arrondie à deux décimales |
| `compteurs` | entiers : invocations, appels d'outils, échecs d'outils, refus de permission, messages de l'utilisateur, interruptions, erreurs, durée en secondes, tokens |

Les attributs OTLP sont préfixés par `session_retro.`. La ressource ne porte que `service.name` et `service.version` : pas de nom d'hôte ni d'utilisateur. Le contrat complet est dans [`schema/finding.schema.json`](schema/finding.schema.json), et le catalogue des codes dans [`SKILL.md`](SKILL.md).

## Ce que les logs OTLP excluent

- Aucun message, réponse, extrait, code, diff, commande ou sortie d'outil.
- Aucun chemin, nom de fichier, nom de dépôt ou de branche, ni URL.
- Ni chronologie, ni indices textuels, ni empreinte de fichier. Le champ historique `cible.sha256` reste nul dans les nouveaux fichiers de la file et est toujours omis sur le réseau.
- Aucun identifiant en clair : ni session, ni développeur, ni nom d'agent ou de skill hors de la liste autorisée.
- Aucun nom d'hôte, adresse IP du poste ou nom d'utilisateur ajouté automatiquement dans les attributs.

**Limites** : ces données ne sont pas anonymes. Les pseudonymes stables, compteurs et heures permettent des rapprochements ; le collecteur voit aussi l'adresse réseau de la connexion. Limitez l'accès, la durée de conservation et les noms en clair, y compris `SESSION_RETRO_SERVICE_NAME`. Les en-têtes d'authentification configurés sont transmis au collecteur, séparément du corps JSON. Vérifiez aussi les enrichissements éventuels du collecteur.

## Fonctionnement

1. **Lecture** (`scripts/copilot_format.py`, seul module qui connaît le format de Copilot CLI) : les sessions de `~/.copilot/session-state/` sont lues en lecture seule. Seules les colonnes `id`, `created_at` et `updated_at` de la table `sessions` de `~/.copilot/session-store.db` sont lues.
2. **Extraction déterministe** (`scripts/extract.py`) : une passe attribue les événements à l'agent et au dernier skill actif dans leur contexte. Un appel d'outil appartient au contexte de son lancement, même si un autre skill démarre avant le résultat. Les appels sans fin connue sont comptés comme indéterminés. Les événements ambigus sont signalés plutôt que rattachés au hasard. Les compteurs couvrent toutes les invocations, même si la chronologie est réduite. Elle privilégie les erreurs, refus, issues et réactions. Les séries d'échecs d'un même outil, reprises réussies et indices d'erreurs courantes sont calculés localement.
3. **Classification via Copilot** (`scripts/llm.py`) : `copilot -p` reçoit les consignes de `SKILL.md` et le résumé. Le script demande de désactiver outils, MCP, instructions personnalisées et synchronisation. Les noms de cibles et d'outils sont remplacés par des références locales. **Par défaut, aucun extrait**. `SESSION_RETRO_EXCERPTS=copilot` autorise des fragments de messages et d'erreurs (240 caractères maximum) dans le prompt, transmis au service Copilot et potentiellement visibles dans les arguments du processus ou le journal local de Copilot. Le masquage de secrets évidents n'est pas une garantie d'anonymisation.
4. **Validation** (`scripts/validate.py`, `scripts/llm.py`) : schéma fermé, références limitées au lot, absence de doublons, puis vérification des indices disponibles. Par exemple, un blocage exige un refus compté ; une correction de résultat exige un extrait utilisateur. Le script rejette la session entière si un lot échoue. Une réponse vide reste valide : une analyse complète n'implique pas un constat par cible.
5. **Export** (`scripts/otlp.py`) : validation du fichier de la file avant conversion, puis de la charge OTLP reconstruite. Les erreurs réseau, 408, 429 et certains 5xx sont repris avec délai croissant. En cas d'indisponibilité, la file attend la prochaine exécution. Seul un HTTP 200 avec une réponse JSON OTLP lisible confirme la réception. Un succès partiel avec refus, un autre 2xx ou une réponse illisible entraîne l'isolement du lot, sans confirmation individuelle ni rejeu automatique.
6. **Idempotence** (`scripts/state.py`) : une session analysée est ignorée lors des prochaines exécutions automatiques, y compris si elle a repris. `--session` force une nouvelle analyse. Les identifiants de findings sont stables ; dédoublonnez aussi à la réception sur `id_finding` en cas de réponse perdue.

**Plafonds par défaut** : 20 sessions, 150 000 tokens estimés par exécution, 20 000 tokens estimés par résumé (`SESSION_RETRO_MAX_TOKENS_SESSION`), sessions des 14 derniers jours. Un `session.shutdown` final ou 24 h d'inactivité rendent la session admissible. Au-delà de 10 cibles ou si le résumé ne tient pas dans le budget, le script utilise plusieurs lots (20 constats maximum par réponse). Chaque appel inclut les consignes et une marge de sortie dans l'estimation. Si l'ensemble ne tient pas, la session est reportée, jamais marquée comme analysée après un sous-ensemble. Si `sessions_reportees` persiste, augmentez le budget. Le coût réel peut différer de l'estimation.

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

Options : `--planificateur auto|systemd|windows|aucun`, `--heure HH:MM` (12:40 par défaut, avec un délai aléatoire de 20 minutes au plus sous systemd), `--sur-place`, `--destination DOSSIER`, `--cle-hmac FICHIER`. Pour arrêter la planification sans désinstaller le skill, relancez l'installation avec `--planificateur aucun` : ce choix explicite retire le timer et la tâche Windows accessibles.

Ensuite :

1. Dans `~/.config/session-retro/config.env`, renseignez `SESSION_RETRO_OTLP_ENDPOINT` : URL **HTTPS** sans identifiants, paramètres, fragment ni redirection. `/v1/logs` est ajouté si nécessaire. HTTP est limité à `127.0.0.1` et `[::1]`, sans proxy, pour un collecteur local de confiance. Une autorité privée peut être fournie via `SESSION_RETRO_OTLP_CA_FILE`. La valeur fictive désactive uniquement OTLP : les analyses Copilot continuent et les findings attendent dans la file.
2. Dans `~/.config/session-retro/otlp-headers`, mettez uniquement les en-têtes nécessaires, un `Nom=valeur` par ligne (par ex. `Authorization=Bearer …`). `OTEL_EXPORTER_OTLP_HEADERS` n'est pas repris. Les fichiers d'en-têtes et de clé doivent être privés (`chmod 600`).
3. Gardez la clé HMAC propre au poste. Une clé partagée (`--cle-hmac`) facilite les rapprochements et permet à ses détenteurs de tester des identités supposées. Réservez-la aux cas justifiés.
4. Ajoutez à `~/.config/session-retro/noms-autorises.txt` les noms d'agents et de skills partagés qui peuvent apparaître en clair.
5. Vérifiez :

```bash
python3 ~/.copilot/skills/session-retro/scripts/session_retro.py --status
```
```bash
python3 ~/.copilot/skills/session-retro/scripts/session_retro.py --dry-run --max-sessions 1
```

`--dry-run` appelle le modèle et affiche la charge validée, sans l'envoyer au collecteur ni marquer les sessions sources. Les identifiants des appels d'analyse et le bilan d'exécution sont conservés.

## Exploitation

| Commande | Effet |
|---|---|
| `session_retro.py --status` | dernière exécution, sessions par statut, file d'export, planification |
| `session_retro.py --dry-run` | simulation complète, charge OTLP affichée |
| `session_retro.py --digest <id>` | aperçu local du résumé (`digest`, ou `lots[].digest` si plusieurs appels), sans appel au modèle ni au collecteur |
| `session_retro.py --session <id>` | analyse d'une seule session, même récente |
| `session_retro.py --max-sessions N --max-tokens N` | plafonds pour cette exécution |
| `scripts/run.sh` | exécution planifiée, sous verrou `flock` (une seule à la fois) |
| `journalctl --user -u session-retro` | journaux du timer systemd |

Toutes les options de `config.env` peuvent aussi être passées en variables d'environnement. Le fichier [`config/config.example.env`](config/config.example.env) les documente.

**Diagnostic** : `--session` avec un identifiant introuvable retourne 1 avant tout export. Un binaire Copilot absent, un délai dépassé ou une sortie non nulle suspendent la classification (code 1, `erreurs_copilot`). La session est reportée, sans consommer une tentative ; les lots déjà prêts restent exportables. Seules les réponses reçues mais invalides épuisent `SESSION_RETRO_MAX_TENTATIVES_ANALYSE` (3 par défaut, `sessions_abandonnees` dans le bilan). `--session` permet de réessayer après correction. L'échec d'une réanalyse forcée ne remet pas une session analysée dans le traitement automatique.

Fichiers locaux, dans `~/.local/state/session-retro/` :
- `state.json` : état d'idempotence (identifiants et statuts, aucun texte) ;
- `file/` : constats en attente. Les lots expirés (30 jours par défaut) sont retirés **avant** tout envoi. Le plafond de 500 fichiers s'applique **après** les tentatives d'envoi, aux lots encore en attente. Les suppressions sont signalées dans le journal et comptées dans `lots_purges` ; les deux limites doivent être positives ;
- `rejets/` : fichiers non conformes, refus HTTP 400 ou 413 et lots à réception incertaine (succès partiel ou réponse illisible). À examiner et purger manuellement ; la rétention automatique de la file ne s'y applique pas.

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
- l'extracteur sur des fixtures synthétiques (`tests/fixtures/`), les agents parallèles, les skills successifs, les événements rares et les sessions à plusieurs lots ;
- le rejet des sorties malformées : texte autour du JSON, clé en trop, code inventé, référence inconnue, doublon, NaN, incohérences catégorie, sévérité ou type ;
- l'anti-fuite : contrôle du prompt par défaut, absence des textes des fixtures dans les logs, refus de HTTP distant et des redirections, isolement des fichiers altérés ;
- l'idempotence : relance, file hors ligne puis reprise, plafonds, verrou, exclusion des sessions d'analyse.

Pour mesurer l'extraction seule, sans réseau ni lecture de sessions réelles : `PYTHONPATH=scripts python3 tests/mesurer_extraction.py` depuis ce dossier. Le script contrôle les volumes d'appels et d'échecs, puis donne la médiane de sept passages sur des délégations synthétiques. Il ne mesure ni la latence ni la justesse du modèle.

Pour évaluer la qualité avant déploiement, annotez un jeu de sessions jetables, y compris des sessions sans constat attendu. Préparez un fichier JSONL local, une ligne par session. `attendus` contient vos annotations ; `obtenus` regroupe les `findings` des réponses validées de tous les lots de la session, avant pseudonymisation. Les trois champs indiqués suffisent : ne joignez aucun extrait.

```jsonl
{"attendus":[{"cible":"c1","type":"echec_execution","categorie":"erreur"}],"obtenus":[]}
{"attendus":[],"obtenus":[]}
{"statut":"rejetee"}
{"statut":"reportee"}
```

`python3 tests/evaluer_classification.py corpus.jsonl` calcule hors ligne la précision, le rappel et les faux positifs/négatifs, globalement et par type. Les références sont propres à chaque session. Les rejets et reports sont comptés séparément, hors des scores. Une métrique sans dénominateur vaut `null`.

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
> Une fois par jour, un script local analyse vos sessions Copilot CLI terminées pour repérer ce qui fonctionne et ce qui coince dans les agents et les skills que vous utilisez.
>
> **Vers Copilot :** le service de modèles reçoit un résumé structuré sans extraits par défaut. Si vous activez explicitement `SESSION_RETRO_EXCERPTS=copilot`, il peut aussi recevoir de courts fragments de messages et d'erreurs, dont le nettoyage reste imparfait. Vérifiez le réglage avec `--status`.
>
> **Vers le collecteur OTLP :** pas de texte libre de session. Les logs contiennent des catégories, suggestions, sévérités et niveaux de confiance, des compteurs, des heures arrondies, les noms autorisés et des pseudonymes HMAC. Ces données peuvent être rapprochées entre sessions ; elles ne sont pas anonymes.
>
> **Le but** est d'améliorer les agents et les skills, pas d'évaluer les personnes.
>
> Pour examiner le résumé localement : `session_retro.py --digest <id>`. Pour simuler l'export avec appel à Copilot : `session_retro.py --dry-run`. Pour arrêter : `uninstall.sh`.
