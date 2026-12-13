# session-retro

Rétrospective quotidienne et automatique des sessions **GitHub Copilot CLI**. Chaque jour, sur le poste du développeur, un job analyse les sessions terminées. Pour chaque agent ou skill utilisé, il classe ce qui s'est passé en `erreur`, `bon_coup` ou `amelioration`, puis envoie le résultat en logs OTLP/HTTP à une application d'observabilité.

Le but est d'améliorer les agents et les skills. Par défaut, le service de modèles Copilot reçoit un résumé structuré et de courts passages des définitions installées. Les messages et erreurs de session restent exclus. Le collecteur OTLP ne reçoit que des constats pseudonymisés. Les commandes `--digest`, `--lister` et `--status` fonctionnent hors ligne.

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
3. **Classification** (`scripts/llm.py`). Copilot CLI utilise par défaut `--model fusion --fusion-tier high` avec repli sur `--effort high` si nécessaire. Le script demande de désactiver outils, MCP, instructions personnalisées et synchronisation. Il remplace les noms par des références locales et ajoute les indices de la définition installée.
4. **Validation** (`scripts/validate.py`, `scripts/llm.py`). Le script vérifie le schéma, les références du lot, les doublons et les indices disponibles. **Sans extrait utilisateur, 3 types sur 12 sont indisponibles** (`resultat_incorrect`, `consigne_ignoree`, `declenchement_inapproprie`). Le bilan et `--status` le rappellent. Pour `resultat_incorrect`, il faut une réaction après une réponse ou la fin réussie d'une délégation dans la même invocation. Le modèle doit encore déterminer si elle conteste le résultat. Un lot invalide fait rejeter la session entière. Une liste de constats vide reste valide.
5. **Export** (`scripts/otlp.py`). Le script valide le fichier en attente puis la charge OTLP reconstruite. Il réessaie après une erreur réseau, un HTTP 408, 429 ou certains 5xx. Seul un HTTP 200 avec `{}` ou un objet `partialSuccess` conforme sans enregistrement refusé confirme la réception. Le script isole les lots à réception incertaine dans `rejets/`, notamment si une passerelle répond par une erreur JSON sous HTTP 200. Il ne les marque pas comme exportés et ne les renvoie pas automatiquement.
6. **Idempotence** (`scripts/state.py`) : une session analysée est ignorée lors des prochaines exécutions automatiques, y compris si elle a repris. `--session` force une nouvelle analyse. Les identifiants de findings sont stables ; dédoublonnez aussi à la réception sur `id_finding` en cas de réponse perdue.

**Plafonds par défaut** : 20 sessions, 150 000 tokens estimés par exécution, 20 000 tokens estimés par résumé (`SESSION_RETRO_MAX_TOKENS_SESSION`), sessions des 14 derniers jours. Un `session.shutdown` final ou 24 h d'inactivité rendent la session admissible. Au-delà de 10 cibles ou si le résumé ne tient pas dans le budget, le script utilise plusieurs lots (20 constats maximum par réponse). Chaque appel inclut les consignes et une marge de sortie dans l'estimation. Si l'ensemble ne tient pas, la session est reportée, jamais marquée comme analysée après un sous-ensemble. Si `sessions_reportees` persiste, augmentez le budget. Le coût réel peut différer de l'estimation.

## Relier un constat à la définition installée

`SESSION_RETRO_GITHUB_HOME` désigne la racine des définitions. Par défaut, `scripts/definitions.py` lit `~/.github/skills/<nom>/SKILL.md` et `~/.github/agents/<nom>.agent.md` ou `<nom>.md`. Il ne lit que les cibles utilisées, une fois par exécution, en UTF-8 et jusqu'à 128 Kio par fichier. Les chemins du journal ne sont jamais ouverts. Les homonymes intégrés, distants, de plugins ou de projets externes sont exclus. Une absence, deux fichiers d'agent possibles ou une lecture impossible sont signalés.

Le résumé `--digest` et la classification utilisent le même rapprochement. `definition.mentions` situe des thèmes dans le fichier. `correspondances` indique où une commande, une option ou une dépendance citée dans une erreur apparaît aussi dans la définition. Par exemple, si une option rejetée figure à la ligne 18, vérifiez cette ligne puis rejouez la commande corrigée. Une simple mention ne suffit pas à établir la cause, et une recherche sans résultat ne prouve aucune omission.

Si le journal fournit le contenu chargé, la comparaison en mémoire distingue `identique` et `differente`. Sans cette preuve, la version installée sert de référence actuelle. Un autre chemin déclaré est signalé. Le rapport affiche la couverture et les numéros de ligne, sans recopier le texte. La synthèse classe les actions par gravité, nombre de sessions distinctes puis confiance. Pour chaque cible, le dénominateur inclut aussi les sessions classées sans constat.

Les deux réglages sont indépendants et s'appliquent également à `--rapport` et `--dry-run`.

- `SESSION_RETRO_DEFINITION_EXCERPTS=copilot` est le réglage par défaut, y compris lors d'une mise à jour si la clé est absente. Copilot peut recevoir jusqu'à quatre passages par définition, en privilégiant les lignes associées aux erreurs et les thèmes pertinents. La valeur `0` conserve uniquement les indices structurés de la définition.
- `SESSION_RETRO_EXCERPTS=0` exclut les extraits de messages et d'erreurs. Seule la valeur explicite `copilot` les active.

Chaque extrait fait au plus 240 caractères. Malgré le masquage, il peut contenir des informations sensibles et apparaître dans les arguments ou le journal du CLI. Inspectez `--digest` hors ligne avant de décider. Aucun passage, numéro de ligne, indice ou empreinte de définition ne rejoint la file OTLP.

## Installation

Sous Linux, installez Copilot CLI et connectez-vous avec `copilot login`. Il faut aussi Python 3.8 ou plus, Bash et `flock` (paquet `util-linux`). Pour une migration, désactivez toute ancienne tâche Windows avant de passer à cette version. L'installateur et le désinstallateur gèrent désormais uniquement le timer systemd utilisateur.

```bash
bash skills/session-retro/scripts/install.sh
```

L'installation est idempotente. Le script effectue les opérations suivantes.

1. Il copie le skill dans `~/.copilot/skills/session-retro/` (sauf avec `--sur-place`) ;
2. Il crée `~/.config/session-retro/` en mode 700, avec `config.env`, `otlp-headers`, `noms-autorises.txt` et `hmac.key` en mode 600, sans jamais écraser un fichier existant ;
3. Il mémorise l'emplacement de `copilot` et de `node`, car un service planifié n'a pas le PATH d'un terminal ;
4. Il active un timer systemd utilisateur (`Persistent=true`) si disponible et signale sinon l'absence de planification.
5. Il affiche l'état.

Les options comprennent `--planificateur auto|systemd|aucun`, `--heure HH:MM` (12:40 par défaut, avec un délai aléatoire de 20 minutes au plus sous systemd), `--sur-place`, `--destination DOSSIER` et `--cle-hmac FICHIER`. Pour arrêter la planification sans désinstaller le skill, relancez l'installation avec `--planificateur aucun`.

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
python3 ~/.copilot/skills/session-retro/scripts/session_retro.py --rapport --heures 24
```
```bash
python3 ~/.copilot/skills/session-retro/scripts/session_retro.py --dry-run --max-sessions 1
```

`--rapport` et `--dry-run` appellent le modèle (**Copilot Fusion High** par défaut), sans rien envoyer au collecteur ni marquer les sessions sources. `--rapport` fonctionne même avant `install.sh` (sans clé HMAC), synthétise les actions prioritaires et affiche des constats locaux lisibles (avec les vrais noms locaux des agents/skills et le sens des codes de suggestion) pour améliorer vos définitions ; `--dry-run` affiche la charge OTLP pseudonymisée exacte. Les identifiants des appels d'analyse et le bilan d'exécution sont conservés.

## Exploitation

| Commande | Effet |
|---|---|
| `session_retro.py --status` | dernière exécution, modèle, sessions par statut, file d'export, planification |
| `session_retro.py --lister [--heures 24]` | liste locale des sessions Copilot CLI récentes (dates, état, cibles), sans réseau |
| `session_retro.py --rapport --heures 24` | rapport local détaillé sur les sessions terminées des dernières 24 h (Copilot, sans export OTLP) |
| `session_retro.py --rapport --heures 24 --inclure-analysees --inclure-en-cours` | rapport local complet des dernières 24 h, y compris les sessions déjà analysées ou encore en cours / sans `session.shutdown` |
| `session_retro.py --dry-run [--heures 24]` | simulation complète, charge OTLP pseudonymisée affichée |
| `session_retro.py --digest <id>` | aperçu local du résumé (`digest`, ou `lots[].digest` si plusieurs appels), sans appel au modèle ni au collecteur |
| `session_retro.py --session <id>` | analyse d'une seule session, même récente |
| `session_retro.py --max-sessions N --max-tokens N` | plafonds pour cette exécution |
| `scripts/run.sh` | exécution planifiée, sous verrou `flock` (une seule à la fois) |
| `journalctl --user -u session-retro` | journaux du timer systemd |

Toutes les options de `config.env` peuvent aussi être passées en variables d'environnement. Le fichier [`config/config.example.env`](config/config.example.env) les documente.

**Diagnostic**. Un identifiant `--session` introuvable retourne 1 avant tout export. Un binaire Copilot absent, un délai dépassé ou une sortie non nulle suspendent la classification (code 1, `erreurs_copilot`). La session reste admissible sans consommer de tentative. Les lots déjà prêts restent exportables. Après l'échec d'un processus lancé en mode automatique, le prochain passage commence après la session concernée puis revient au début de la liste. Les simulations et les analyses forcées ne déplacent pas ce point de reprise.

Le bilan compte chaque processus lancé dans `appels_modele`, même en cas d'échec, et chaque lot validé dans `reponses_validees`. Le total `tokens` inclut les relevés disponibles, même nuls, et les estimations de remplacement dont la somme figure dans `tokens_estimes`. Un démarrage impossible ne consomme aucun token. Seules les réponses invalides épuisent `SESSION_RETRO_MAX_TENTATIVES_ANALYSE` (3 par défaut). `--session` permet de réessayer après correction. L'échec d'une réanalyse forcée ne remet pas une session analysée dans le traitement automatique.

Fichiers locaux, dans `~/.local/state/session-retro/` :
- `state.json` : état d'idempotence (identifiants et statuts, aucun texte) ;
- `file/` : constats en attente. Les lots expirés (30 jours par défaut) sont retirés **avant** tout envoi. Le plafond de 500 fichiers s'applique **après** les tentatives d'envoi, aux lots encore en attente. Les suppressions sont signalées dans le journal et comptées dans `lots_purges` ; les deux limites doivent être positives ;
- `rejets/` : fichiers non conformes, refus HTTP 400 ou 413 et lots à réception incertaine (succès partiel ou réponse illisible). À examiner et purger manuellement ; la rétention automatique de la file ne s'y applique pas.

## Désinstallation

```bash
bash ~/.copilot/skills/session-retro/scripts/uninstall.sh
```

Le script est idempotent. Il retire le timer et la copie installée du skill. Il conserve la configuration et la clé HMAC, pour qu'une réinstallation garde les mêmes pseudonymes. `--purger` supprime aussi la configuration, la clé, l'état et la file.

## Tests

```bash
cd skills/session-retro && python3 -m unittest discover -s tests -t tests
```

Les tests n'utilisent que la bibliothèque standard. Ils remplacent `copilot` par `tests/fake_copilot.py` et le collecteur par un serveur HTTP local. Ils couvrent :
- l'extracteur sur des fixtures synthétiques (`tests/fixtures/`), les agents parallèles, les skills successifs, les événements rares et les sessions à plusieurs lots ;
- le rejet des sorties malformées : texte autour du JSON, clé en trop, code inventé, référence inconnue, doublon, NaN, incohérences catégorie, sévérité ou type ;
- l'anti-fuite : contrôle du prompt par défaut, absence des textes des fixtures dans les logs, refus de HTTP distant et des redirections, isolement des fichiers altérés ;
- l'idempotence : relance, file hors ligne puis reprise, plafonds, verrou, exclusion des sessions d'analyse.

Pour mesurer l'extraction seule, sans réseau ni lecture de sessions réelles : `PYTHONPATH=scripts python3 tests/mesurer_extraction.py` depuis ce dossier. Ajoutez `--definitions` pour inclure le rapprochement avec une définition synthétique déjà en mémoire. Le script contrôle les volumes d'appels et d'échecs, puis donne la médiane de sept passages sur des délégations synthétiques. Il ne mesure ni la latence ni la justesse du modèle.

### Mesurer la classification

Depuis le dossier du skill, reproduisez le calcul sur les deux sessions synthétiques annotées. Le faux Copilot applique des règles fixes. Ses scores vérifient le calcul et ne mesurent pas la qualité du modèle.

```bash
python3 tests/produire_corpus.py tests/fixtures/annotations.jsonl > corpus.jsonl
python3 tests/evaluer_classification.py corpus.jsonl
```

Un second corpus teste une option rejetée puis corrigée, une boucle de sous-agent, deux invocations sans preuve d'échec et une ancienne version dont l'option a déjà changé.

```bash
jeu=tests/fixtures/pertinence
python3 tests/produire_corpus.py "$jeu/annotations.jsonl" --racine "$jeu" --github "$jeu/github" > corpus.jsonl
python3 tests/evaluer_classification.py corpus.jsonl
```

`--github` pointe vers les définitions du corpus. Le profil personnel reste exclu par défaut. Ajoutez `--copilot copilot` pour évaluer le modèle réel. Le faux classificateur est volontairement naïf et manque des actions sur ce jeu.

`actions` compare les codes par cible, type et catégorie sur les sessions où tous les attendus précisent `suggestions`, y compris les négatifs (`attendus: []`). Une mauvaise action peut donc compter comme faux positif et comme action attendue manquée malgré le bon diagnostic. Les rejets et reports manquent toutes les actions attendues. `abstentions` mesure les réponses vides correctes sur les négatifs effectivement classés. Lisez aussi le taux de classification.

Pour une évaluation réelle, préparez un répertoire jetable contenant `session-state/<id>/events.jsonl` et annotez les sessions avant classification. Utilisez les références locales du résumé `--digest`. Incluez des sessions avec des cibles mais sans constat attendu. Une ligne par session suffit.

```jsonl
{"session":"exemple-a","attendus":[{"cible":"c1","type":"echec_execution","categorie":"erreur"}]}
{"session":"exemple-b","attendus":[]}
```

Pour appeler le vrai modèle, ajoutez `--racine /chemin/du/jeu --copilot copilot` à la première commande et remplacez le fichier d'annotations. Le service Copilot reçoit les résumés sans extraits de session, avec les passages des définitions du corpus sauf si la variable d'environnement `SESSION_RETRO_DEFINITION_EXCERPTS=0` est définie. Le CLI doit pouvoir s'authentifier avec un `COPILOT_HOME` temporaire. Le script utilise les plafonds de tokens par défaut et ne fait aucun export OTLP. Il produit les `obtenus` de tous les lots validés sans identifiants de session, ou indique le statut `rejetee` ou `reportee`.

La seconde commande reste hors ligne. `taux_classification` indique la proportion de sessions classées. `global` et `par_type` mesurent la précision et le rappel sur ces sessions. `corpus_complet` compte aussi comme faux négatifs les constats attendus des sessions rejetées ou reportées. Si une ancienne ligne de rejet ou de report ne contient pas d'annotations, `sans_annotations` la signale et `corpus_complet` vaut `null`. Une métrique sans dénominateur vaut également `null`.

## À VALIDER

Le format des sessions de Copilot CLI n'est pas documenté. Il a été déduit de la version 1.0.124 (aide intégrée et types du SDK fournis avec le CLI), sans échantillon réel. Avant un déploiement large, vérifiez sur un poste les points listés dans [`references/format-copilot.md`](references/format-copilot.md), notamment :

- l'enveloppe des événements de `events.jsonl` et les champs lus pour `skill.invoked`, `subagent.*`, `tool.execution_*`, `permission.completed` et `session.shutdown` ;
- l'association entre `agentId` et le `toolCallId` d'un sous-agent ;
- l'identifiant du niveau Copilot Fusion (`--fusion-tier high`, valeur par défaut, avec repli automatique sur `--effort high` si le CLI refuse `--fusion-tier`) : l'option varie selon la version de Copilot CLI ;
- que `--excluded-tools` et `--deny-tool` répétés retirent bien tous les outils en mode `-p` ;
- la structure du fichier `--usage-output-file`, utilisée pour compter les tokens (sinon, le budget repose sur une estimation) ;
- l'emplacement des définitions d'agents personnalisés (`~/.copilot/agents/`, `.github/agents/`).

Si le format diffère, seul `scripts/copilot_format.py` est à adapter.

## Texte de transparence pour les développeurs

> **Rétrospective automatique des sessions Copilot CLI**
>
> Une fois par jour, un script local analyse vos sessions Copilot CLI terminées pour repérer ce qui fonctionne et ce qui coince dans les agents et les skills que vous utilisez.
>
> **Vers Copilot** — le service reçoit un résumé structuré et, par défaut, jusqu'à quatre passages de 240 caractères par définition installée. Pour y renoncer, utilisez `SESSION_RETRO_DEFINITION_EXCERPTS=0`. Les extraits de messages et d'erreurs demandent une activation séparée avec `SESSION_RETRO_EXCERPTS=copilot`. Le masquage reste imparfait. Vérifiez les deux réglages avec `--status`.
>
> **Vers le collecteur OTLP :** pas de texte libre de session. Les logs contiennent des catégories, suggestions, sévérités et niveaux de confiance, des compteurs, des heures arrondies, les noms autorisés et des pseudonymes HMAC. Ces données peuvent être rapprochées entre sessions ; elles ne sont pas anonymes.
>
> **Le but** est d'améliorer les agents et les skills, pas d'évaluer les personnes.
>
> Pour examiner le résumé localement : `session_retro.py --digest <id>`. Pour simuler l'export avec appel à Copilot : `session_retro.py --dry-run`. Pour arrêter : `uninstall.sh`.
