# session-retro

Rétrospective quotidienne des sessions **GitHub Copilot CLI** terminées. Pour chaque agent ou skill utilisé dans une session, le skill classe ce qui s'est passé en `erreur`, `bon_coup` ou `amelioration`, avec des codes de suggestion tirés d'un catalogue fermé. Les constats partent ensuite en logs OTLP/HTTP (`/v1/logs`) vers une application d'observabilité.

**Métadonnées seulement :** aucun texte de session ne quitte le poste. Ni prompt, ni réponse, ni code, ni commande, ni chemin, ni nom de fichier, ni message d'erreur.

## Fonctionnement

```
~/.copilot/session-state/<id>/events.jsonl
        │  (1) lecture du format : scripts/retro/copilot_format.py (seul module qui connaît le format)
        ▼
  extracteur déterministe ──► dossier de métadonnées (énumérations + nombres, schema/dossier.schema.json)
        │  (2) copilot -p, sans aucun outil ni serveur MCP, avec les instructions de SKILL.md
        ▼
  jugements du modèle ──► validation stricte (schema/finding.schema.json) + règles de cohérence
        │  (3) assemblage déterministe : pseudonymes HMAC, compteurs, dates
        ▼
  garde-fou anti-fuite sur la charge OTLP ──► file locale ──► POST /v1/logs (une LogRecord par constat)
```

Le modèle ne produit que des **jugements** (cible, type, catégorie, codes, sévérité, confiance). Les identifiants, les compteurs et les dates sont ajoutés ensuite par le code, jamais par le modèle.

## Ce qui est collecté

Un constat par cible et par type, avec seulement ces champs (schéma : [`schema/finding.schema.json`](schema/finding.schema.json)) :

| Champ | Contenu |
|---|---|
| `session`, `dev` | Pseudonymes HMAC-SHA256 (32 caractères hexadécimaux) calculés avec une clé locale qui ne quitte jamais le poste |
| `id_finding` | Pseudonyme du constat, stable d'une exécution à l'autre (dédoublonnage côté récepteur) |
| `equipe` | Code d'équipe tiré d'une liste fermée configurée à l'installation |
| `debut_session`, `fin_session`, `date_analyse` | Dates UTC à la seconde |
| `version_copilot`, `version_skill` | Numéros de version `x.y.z` |
| `cible.type`, `cible.nom` | `agent` ou `skill` ; nom **seulement s'il est au catalogue configuré**, sinon `hors_catalogue` (et `principal` pour l'agent principal) |
| `cible.sha256`, `cible.sha_statut` | Empreinte du contenu du skill ou du fichier de l'agent, pour savoir quelle version a été utilisée ; jamais le contenu |
| `cible.origine`, `cible.declencheur` | Énumérations (`personnel`, `projet`, `plugin`, `integre`… ; `utilisateur`, `agent`, `delegation`…) |
| `type`, `categorie`, `severite` | `erreur` / `bon_coup` / `amelioration` ; domaine (`instructions`, `outils`, `permissions`, `contexte`, `delegation`, `validation`, `performance`, `interaction`) ; `info` à `critique` |
| `suggestions` | 1 à 3 codes parmi 26 (ex. `VERIFIER_PREREQUIS`, `RESTREINDRE_OUTILS`, `CONSERVER_PRATIQUE`) ; table complète dans [`SKILL.md`](SKILL.md) |
| `confiance` | Nombre entre 0 et 1 |
| `indices` | Signaux déterministes observés (ex. `ECHECS_REPETES`, `PERMISSION_REFUSEE`, `PREMIER_ESSAI`) |
| `compteurs` | 13 entiers : invocations, appels et échecs d'outils, permissions demandées et refusées, relances, échecs consécutifs, corrections, interruptions, durée, tokens, tours et compactions de la session |

En OTLP, chaque constat devient une LogRecord : `body` = `session_retro.finding`, `timeUnixNano` = fin de session, sévérité OTLP dérivée de la sévérité du constat (`info` → INFO, `moyenne` → WARN, `elevee` → ERROR, `critique` → FATAL), attributs `session_retro.*`. La ressource porte `service.name=session-retro`.

## Ce qui n'est pas collecté

- Aucun texte : ni prompts, ni réponses, ni résumés, ni plans, ni contenu de fichiers, ni sortie de commandes, ni messages d'erreur.
- Aucun chemin, nom de dépôt, nom de branche, nom de fichier, URL, nom de machine ou nom d'utilisateur.
- Aucun identifiant en clair : la session et le dev sont pseudonymisés ; la clé HMAC est générée sur le poste (`~/.local/state/session-retro/cle-hmac`, 0600) et n'en sort jamais. Sans elle, on ne peut pas relier un pseudonyme à une personne.
- Aucun nom d'agent ou de skill hors catalogue, ni nom d'outil ou de serveur MCP.

Garanties techniques, vérifiées par les tests :

1. Le dossier remis au modèle est validé contre [`schema/dossier.schema.json`](schema/dossier.schema.json) : uniquement des énumérations et des nombres.
2. La réponse du modèle est rejetée en bloc si elle ne respecte pas exactement le schéma : champ en trop, texte libre, code inconnu, valeur hors bornes, JSON non strict.
3. Chaque constat est revalidé après assemblage, puis la charge OTLP complète passe un garde-fou : chaque chaîne doit être une énumération connue, un pseudonyme, une empreinte, une date, une version ou un nombre. Toute autre chaîne bloque l'envoi.
4. Le test `tests/test_anti_fuite.py` plante de faux secrets dans des sessions (jetons, mot de passe, code, SQL, courriel, chemins) et vérifie qu'aucun n'apparaît dans la charge envoyée, la sortie ou l'état local.

### Ce que reçoit `copilot -p`

L'analyse passe par `copilot -p` sur le poste, avec le même compte et le même fournisseur que les sessions analysées. **L'inférence, elle, se fait chez GitHub**, comme pour toute session Copilot CLI. C'est pourquoi le prompt ne contient **que** le dossier de métadonnées décrit plus haut, jamais le texte des sessions.

L'appel est fait avec le minimum de permissions : `--available-tools=` (aucun outil), `--deny-tool` sur shell, lecture, écriture, URL et mémoire, `--disable-builtin-mcps`, `--disable-mcp-server` pour chaque serveur configuré, `--no-custom-instructions`, `--no-ask-user`, `--sync-session=off`, `--no-auto-update`. Il est lancé dans un dossier bac à sable vide. Les sessions créées par ces appels sont reconnues et ne sont jamais analysées à leur tour.

## Prérequis

- WSL (ou Linux) avec GitHub Copilot CLI installé et authentifié.
- Python 3.10 ou plus récent (bibliothèque standard seulement) et `flock` (util-linux).
- Pour la planification : systemd utilisateur (WSL : `systemd=true` dans `/etc/wsl.conf`), ou le Planificateur de tâches Windows en repli.

## Installation

Depuis un clone de ce dépôt, dans WSL :

```bash
./skills/session-retro/install.sh --equipe <<CODE_EQUIPE>> --equipes <<CODES_EQUIPES_SEPARES_PAR_VIRGULES>> --endpoint <<URL_OTLP>>/v1/logs --demander-jeton
```

Options :

| Option | Effet |
|---|---|
| `--equipe`, `--equipes` | Code d'équipe du poste et liste fermée des codes permis (`[a-z][a-z0-9-]{1,31}`) |
| `--endpoint` | URL du récepteur OTLP/HTTP, terminée par `/v1/logs` ; https requis, sauf en local |
| `--encodage json\|protobuf` | Encodage OTLP (`json` par défaut) |
| `--modele NOM` | Modèle passé à `copilot --model` (par défaut : celui de Copilot CLI) |
| `--demander-jeton` | Demande le jeton d'ingestion sans l'afficher et l'enregistre dans `~/.config/session-retro/jeton` (0600) |
| `--heure HH:MM` | Heure du passage quotidien (12:15 par défaut) |
| `--planif auto\|systemd\|windows\|aucune` | Mode de planification (`auto` : systemd si disponible, sinon Windows) |
| `--distro NOM` | Distribution WSL pour le repli Windows (par défaut : `$WSL_DISTRO_NAME`) |

Le script est idempotent : on peut le relancer sans risque. Il copie le skill dans `~/.copilot/skills/session-retro/`, crée la configuration si elle n'existe pas (sans jamais l'écraser ensuite ; seules les options passées sont appliquées), crée la clé HMAC une seule fois, vérifie la configuration, puis installe la planification.

## Configuration

Fichier : `~/.config/session-retro/config.json` (modèle commenté : [`config/config.example.json`](config/config.example.json)). Les clés qui commencent par `_` sont des commentaires.

| Clé | Rôle |
|---|---|
| `equipe`, `equipes` | Code d'équipe du poste ; liste fermée des codes permis |
| `otlp.endpoint`, `otlp.encodage`, `otlp.gzip` | Récepteur, `json` ou `protobuf`, compression |
| `otlp.entete_auth`, `otlp.prefixe_auth`, `otlp.fichier_jeton` | Authentification : par défaut `Authorization: Bearer <jeton lu dans le fichier>` |
| `otlp.tentatives`, `otlp.delai_s`, `otlp.ca_bundle` | Reprises (408, 429, 5xx, réseau ; `Retry-After` respecté), délai, autorité de certification interne |
| `modele.commande`, `modele.nom` | Commande copilot (chemin absolu posé par l'installation), modèle |
| `plafonds.sessions_par_execution` | Nombre maximal de sessions analysées par passage (10) |
| `plafonds.tokens_par_execution`, `plafonds.tokens_par_session` | Budget de tokens par passage (150 000) et taille maximale d'un dossier (20 000) |
| `sessions.inactivite_heures` | Une session sans événement de fin est considérée terminée après ce délai (4 h) |
| `sessions.age_max_jours` | Sessions plus anciennes ignorées (14 j) |
| `catalogue.agents`, `catalogue.skills` | Seuls ces noms sortent du poste ; les autres deviennent `hors_catalogue` |
| `catalogue.agents_integres` | Agents intégrés à Copilot CLI dont le nom peut sortir |

Variables d'environnement facultatives : `SESSION_RETRO_CONFIG` (chemin de la configuration), `SESSION_RETRO_ETAT` (dossier d'état), `COPILOT_HOME`. Le fichier `~/.config/session-retro/env`, s'il existe, est chargé par le lanceur (par exemple pour `HTTPS_PROXY`).

## Utilisation

```bash
python3 ~/.copilot/skills/session-retro/scripts/session_retro.py --status
```

```bash
python3 ~/.copilot/skills/session-retro/scripts/session_retro.py --extraire
```

```bash
python3 ~/.copilot/skills/session-retro/scripts/session_retro.py --dry-run --max-sessions 2
```

- `--status` (`--json`) : configuration, sessions suivies par statut, file d'attente, dernière exécution, minuteur.
- `--extraire` : affiche les dossiers exacts qui seraient remis au modèle, sans l'appeler. C'est la meilleure façon de voir ce qui est lu.
- `--dry-run` : analyse complète et affichage de la charge OTLP, sans rien envoyer ni enregistrer.
- `--session <id>` : limite le passage à une session (avec `--extraire` ou `--dry-run`, même si elle a déjà été traitée).

On peut aussi demander à Copilot CLI « montre l'état de ma rétro de sessions » : le skill sait lancer ces commandes.

## Planification, idempotence et mode hors ligne

- **systemd utilisateur** : `session-retro.timer` (`OnCalendar` quotidien, `Persistent=true` pour rattraper un passage manqué, délai aléatoire de 20 min) lance `scripts/lancer.sh`, qui prend un verrou `flock` : deux passages ne peuvent pas se chevaucher.
- **Repli Windows** : si systemd n'est pas actif dans WSL, une tâche planifiée Windows lance `wsl.exe -d <distro> --exec .../lancer.sh` (avec `StartWhenAvailable`).
- **Idempotence** : l'état local (`~/.local/state/session-retro/etat.json`) retient chaque session traitée ; une session n'est analysée et envoyée qu'une fois. Une réponse invalide du modèle est retentée au plus `modele.tentatives_par_session` fois.
- **Hors ligne** : les constats attendent dans `file/` et partent au passage suivant, sans nouvelle analyse. Un lot refusé par le récepteur (4xx) va dans `rejets/` ; en cas de 401/403, la file est gardée intacte.

## Désinstallation

```bash
~/.copilot/skills/session-retro/uninstall.sh
```

Retire la planification (systemd et Windows) et le skill ; garde la configuration, la clé et l'état. Ajoutez `--purger` pour tout supprimer, y compris la file non envoyée.

## Texte de transparence pour les devs

> **Rétro des sessions Copilot CLI.** Une fois par jour, un script sur votre poste relit les sessions Copilot CLI terminées et note, pour chaque agent ou skill utilisé, ce qui a bien marché, ce qui a bloqué et ce qui pourrait être amélioré. Il envoie seulement des codes et des nombres : type de constat, codes de suggestion, nombre d'appels d'outils et d'échecs, durée, tokens. **Rien de ce que vous avez écrit ou de ce que Copilot a répondu ne quitte votre poste** : ni prompt, ni code, ni commande, ni chemin, ni nom de projet. Votre identité et vos sessions sont remplacées par des pseudonymes calculés avec une clé qui reste sur votre poste. Le but est d'améliorer les agents et les skills partagés, pas d'évaluer les personnes. Pour voir exactement ce qui est lu et envoyé : `session_retro.py --extraire` et `session_retro.py --dry-run`. Pour arrêter : `uninstall.sh`.

## À VALIDER

Le format des sessions de Copilot CLI n'est pas documenté. Le lecteur a été écrit à partir des types d'événements publiés par le SDK de Copilot et d'une session réelle créée par Copilot CLI 1.0.124 (sans requête au modèle). Points à confirmer sur un poste réel, avec `scripts/sonder_format.py` :

- **Contenu réel d'`events.jsonl`** : noms des types d'événements et des champs, notamment `skill.invoked`, `subagent.*`, `tool.execution_*`, `permission.*`, `assistant.usage` et `session.shutdown`.
- **`session-store.db`** : non lu pour l'instant, faute de schéma observable. Le lecteur s'appuie sur `session-state/`.
- **Rattachement des appels d'outils aux sous-agents** par `parentToolCallId` et `agentId`.
- **Noms des outils intégrés** et leur catégorie (`CATEGORIES_OUTILS` dans `copilot_format.py`), ainsi que la liste des agents intégrés (`catalogue.agents_integres`).
- **`--available-tools=` (liste vide)** : effet exact à confirmer, en plus des `--deny-tool`.
- **Fichier `--usage-output-file`** : structure ; à défaut, les tokens sont estimés.
- **Authentification de copilot sous systemd et `wsl.exe`** : sans session interactive, le trousseau d'identifiants peut être inaccessible. Vérifiez avec `systemctl --user start session-retro.service` puis `journalctl --user -u session-retro`.
- **Taille du prompt** : il est passé en argument, limité à 120 000 octets ; un dossier trop gros est marqué `trop_grosse`.
- **Heuristique des corrections utilisateur** : mots-clés simples dans le message qui suit une action ; le texte n'est jamais conservé.
- **Encodage accepté par le récepteur** : JSON ou protobuf (les deux sont implémentés ; le protobuf est vérifié contre `opentelemetry-proto`).
- **Repli Windows** : stratégies de groupe, politique d'exécution PowerShell, fenêtre de console visible au lancement.
- **Modèle par défaut** : préférer un modèle inclus, sans requêtes premium.

Pour sonder le format sur votre poste (la sortie ne montre que la structure : types de champs, longueur des chaînes et quelques énumérations ; relisez-la avant de la partager) :

```bash
python3 skills/session-retro/scripts/sonder_format.py --sessions 5
```

## Architecture

```
SKILL.md                     instructions de classification (section lue par copilot -p) et usage interactif
schema/finding.schema.json   schéma d'un constat et de la réponse du modèle
schema/dossier.schema.json   schéma du dossier de métadonnées remis au modèle
scripts/session_retro.py     orchestrateur : sélection, plafonds, état, file, --status, --dry-run, --extraire
scripts/lancer.sh            point d'entrée planifié (verrou flock)
scripts/sonder_format.py     sonde de structure des sessions locales (diagnostic)
scripts/retro/copilot_format.py   seul module qui connaît le format de Copilot CLI
scripts/retro/extracteur.py       attribution aux cibles, compteurs et indices déterministes
scripts/retro/modele.py           appel de copilot -p avec le minimum de permissions
scripts/retro/findings.py         contrôle des jugements et assemblage des constats
scripts/retro/validation.py       validateur JSON Schema strict et garde-fou anti-fuite
scripts/retro/otlp.py             charge OTLP, encodage JSON/protobuf, envoi avec reprises
scripts/retro/etat.py             état d'idempotence, verrou, file hors ligne
scripts/retro/config.py           configuration, jeton, clé HMAC, pseudonymes
planification/               unités systemd utilisateur et tâche Windows
install.sh, uninstall.sh     installation et retrait idempotents
tests/                       tests (fixtures synthétiques, faux copilot, faux récepteur OTLP)
```

## Tests

```bash
cd skills/session-retro/tests && python3 -m unittest -v
```

Les tests n'utilisent que la bibliothèque standard. Ils couvrent l'extracteur (fixtures synthétiques : `tests/fixtures/generer_fixtures.py`), le rejet des sorties malformées, l'anti-fuite, l'idempotence (file, reprises, plafonds, verrou), l'encodage OTLP et les scripts d'installation. Si `opentelemetry-proto` est installé, l'encodeur protobuf est aussi comparé à l'implémentation officielle.
