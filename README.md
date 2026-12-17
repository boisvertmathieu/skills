# Skills

Collection personnelle de skills pour agents IA. Les skills suivent le format ouvert **Agent Skills** (un dossier contenant un `SKILL.md` avec un frontmatter `name` / `description`, accompagné de références et de scripts) et ne dépendent d'aucun agent, IDE ou modèle en particulier.

## Skills disponibles

| Skill | Description |
|---|---|
| [`qa-test-cases`](skills/qa-test-cases/SKILL.md) | Analyse les modifications courantes d'un dépôt git et extrait, comme un analyste QA, tous les cas de tests pertinents dans un JSON structuré et validé, prêt à être transformé en collection Postman ou en scénarios Gherkin. |
| [`rapport-observation-pdf`](skills/rapport-observation-pdf/SKILL.md) | Transforme le résultat d'une investigation sur des plateformes de surveillance (Dynatrace, Splunk…) en rapport d'observation PDF lisible par un gestionnaire et partageable dans Teams. La structure s'adapte à la situation (plan, concepts clés, sections personnalisées) ; masquage des données sensibles et carte adaptative Teams facultative. |
| [`rapport-incident-visuel`](skills/rapport-incident-visuel/SKILL.md) | Produit un rapport HTML autonome avec Archify, une chronologie interactive, des taux d’erreurs pondérés, des comparaisons par critère et des diagrammes reliés aux preuves. |
| [`session-retro`](skills/session-retro/SKILL.md) | Rétrospective quotidienne des sessions GitHub Copilot CLI terminées : classe l'usage de chaque agent ou skill (erreur, bon coup, amélioration) avec des codes de suggestion d'un catalogue fermé et exporte uniquement des métadonnées pseudonymisées en logs OTLP/HTTP. Propre à Copilot CLI (exception documentée à la règle d'agnosticisme). |

## Installation

### Agents qui prennent en charge les skills

Copiez le dossier du skill dans le répertoire de skills de votre agent :

```bash
git clone https://github.com/boisvertmathieu/skills.git
```

```bash
cp -r skills/skills/qa-test-cases <REPERTOIRE_DE_SKILLS_DE_VOTRE_AGENT>/
```

Exemples de répertoires (ils évoluent : vérifiez la documentation de votre agent) :

| Agent | Personnel | Par projet |
|---|---|---|
| Claude Code | `~/.claude/skills/` | `.claude/skills/` |
| GitHub Copilot | `~/.copilot/skills/` | `.github/skills/` |
| OpenAI Codex | `~/.codex/skills/` | — |

### Agents sans prise en charge native

Le `SKILL.md` est un simple fichier Markdown d'instructions. Vous pouvez :
- le référencer depuis le fichier d'instructions de votre agent (ex. `AGENTS.md`) : « Pour extraire des cas de tests, suis `skills/qa-test-cases/SKILL.md` » ;
- ou le fournir directement comme instructions ou prompt, avec le dossier du skill accessible pour les scripts et références.

### Intégrations optionnelles

Le fichier `.claude-plugin/marketplace.json` permet aussi d'installer les skills comme plugins dans Claude Code (`/plugin marketplace add boisvertmathieu/skills`). Il ne sert qu'à cette intégration : les skills eux-mêmes n'en dépendent pas.

## Utilisation de `qa-test-cases`

Dans un dépôt avec des modifications en cours, demandez à votre agent par exemple :

- « Extrais les cas de tests de mes changements »
- « Fais l'analyse QA de ma branche par rapport à `main` »

Options possibles dans la demande : base de comparaison, index seulement, chemin de sortie, langue, focus (API, UI…).

Le skill produit `qa-test-cases.json` (schéma : [`references/output-schema.json`](skills/qa-test-cases/references/output-schema.json), exemple : [`examples/example-output.json`](skills/qa-test-cases/examples/example-output.json)). Ensuite :

- « Génère une collection Postman à partir de `qa-test-cases.json` »
- « Génère les fichiers `.feature` Gherkin à partir de `qa-test-cases.json` »

La correspondance JSON → Postman / Gherkin est documentée dans [`references/consumer-mapping.md`](skills/qa-test-cases/references/consumer-mapping.md).

Prérequis des scripts : `git`, `bash`, `python3` (bibliothèque standard uniquement).

## Utilisation de `rapport-observation-pdf`

À la fin d'une investigation, demandez à votre agent par exemple :

- « Fais-moi un rapport PDF de cette investigation »
- « Produis le rapport d'incident pour le gestionnaire, avec la carte Teams »
- « Fais le bilan de capacité de la grappe en PDF, avec une projection pour le pic des Fêtes »

L'agent conçoit d'abord la structure selon la situation : type de rapport, concepts clés à expliquer, sections personnalisées (calcul, comparaison, projection…) et ordre des sections. Il rédige ensuite une source JSON (schéma : [`references/schema-rapport.json`](skills/rapport-observation-pdf/references/schema-rapport.json), guide : [`references/guide-redaction.md`](skills/rapport-observation-pdf/references/guide-redaction.md)), la valide, masque les données sensibles et génère le PDF.

Deux exemples de structures différentes :
- incident : [`exemple-incident.json`](skills/rapport-observation-pdf/examples/exemple-incident.json) → [`exemple-incident.pdf`](skills/rapport-observation-pdf/examples/exemple-incident.pdf) ;
- analyse de capacité : [`exemple-capacite.json`](skills/rapport-observation-pdf/examples/exemple-capacite.json) → [`exemple-capacite.pdf`](skills/rapport-observation-pdf/examples/exemple-capacite.pdf).

```bash
python3 skills/rapport-observation-pdf/scripts/valider_rapport.py rapport.json [--masquer rapport.json]
python3 skills/rapport-observation-pdf/scripts/generer_rapport.py rapport.json -o rapport.pdf \
  [--carte-teams carte.json --url-rapport <URL du PDF>]
```

Prérequis : `python3` ; pour le PDF, WeasyPrint (`pip install weasyprint`), Chrome, Chromium ou Edge, ou wkhtmltopdf. Sans moteur PDF, `--html-seulement` produit un HTML autonome imprimable depuis un navigateur.

## Utilisation de `rapport-incident-visuel`

« À partir de l’investigation, montre quand les erreurs ont augmenté, quels canaux ont été touchés et ce qui a changé après le retour arrière. Relie chaque constat à sa source. »

[Télécharger le rapport fictif](https://raw.githubusercontent.com/boisvertmathieu/skills/main/skills/rapport-incident-visuel/examples/incident.html) et ouvrir le fichier dans un navigateur pour explorer la chronologie et la séquence d’appels. Le menu **Export** permet de produire une image ou d’imprimer en PDF.

![Exemple de taux d’erreurs dans le temps et de comparaison des canaux](skills/rapport-incident-visuel/examples/apercu.png)

Avec Node.js 20+ et Git, depuis la racine du dépôt, installer le [moteur Archify](https://github.com/tt-a1i/archify/tree/694919b8b402137380e97b4f65f0f9ae244cf622/archify) une fois puis générer l’exemple hors ligne.

```sh
node skills/rapport-incident-visuel/scripts/archify.mjs installer
node skills/rapport-incident-visuel/scripts/generer.mjs skills/rapport-incident-visuel/examples/incident.json -o rapport.html
```

L’agent peut fournir le JSON de `rapport-observation-pdf` et ajouter un fichier `--visuels visuels.json` sans modifier la source existante. Le [guide d’intégration](skills/rapport-incident-visuel/references/integration.md) décrit l’entrée standard, les calculs, l’installation sans réseau et les extensions. Voir aussi le [schéma](skills/rapport-incident-visuel/references/schema-rapport.json) et [l’exemple complet](skills/rapport-incident-visuel/examples/incident.json).

## Utilisation de `session-retro`

Contrairement aux autres skills, `session-retro` est propre à **GitHub Copilot CLI** : il lit le format de session de cet agent et appelle `copilot -p` pour la classification. Cette exception à la règle d'agnosticisme est isolée dans un seul module, `scripts/copilot_format.py`.

Installation sous Linux avec un timer systemd utilisateur facultatif

```bash
bash skills/session-retro/scripts/install.sh
```

Puis, par exemple : « Montre-moi l'état de session-retro », « Sors les constats de mes sessions Copilot de la dernière journée » (`--rapport --heures 24`) ou « Simule la rétro de mes sessions Copilot sans export OTLP » (`--dry-run`). Le skill compare les événements aux définitions installées sous `~/.github/`. Par défaut, **Copilot Fusion High** reçoit les indices structurés, des extraits des messages et erreurs de session et jusqu'à quatre passages par définition. Pour examiner le résumé sans réseau, utilisez `--lister` ou `--digest <id>`. Les données transmises, la configuration OTLP et le texte de transparence sont décrits dans [`skills/session-retro/README.md`](skills/session-retro/README.md).

Prérequis : Copilot CLI, `python3` 3.8 ou plus (bibliothèque standard uniquement), `bash` et `flock`.

## Structure du dépôt

```
skills/
  <nom-du-skill>/
    SKILL.md                      # frontmatter (name, description) + instructions
    references/                   # documentation chargée à la demande
    scripts/                      # scripts exécutables utilisés par le skill
    assets/                       # gabarits et feuilles de style
    examples/                     # exemples de sortie
.claude-plugin/marketplace.json   # optionnel : intégration plugin Claude Code
```

## Ajouter un skill

1. Créer `skills/<nom-du-skill>/SKILL.md` avec un frontmatter `name` (identique au nom du dossier, en minuscules et tirets) et une `description` qui dit **quoi** faire et **quand** l'utiliser.
2. Rester agnostique : pas d'outils, de commandes ou de chemins propres à un agent dans les instructions (sauf skill explicitement dédié à un agent, comme `session-retro`, qui isole cette dépendance et la documente). Les scripts doivent utiliser des outils standards, et les chemins être relatifs au dossier du skill.
3. Ajouter une ligne au tableau « Skills disponibles » ci-dessus.
4. Optionnel : ajouter une entrée dans `plugins` de `.claude-plugin/marketplace.json`.
