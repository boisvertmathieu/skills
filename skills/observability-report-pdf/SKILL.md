---
name: observability-report-pdf
description: Produit un rapport d'observation structuré en PDF à partir d'une investigation faite sur des plateformes de surveillance (Dynatrace, Splunk, Grafana, Prometheus, OpenShift…), lisible par un gestionnaire et partageable dans Teams ou par courriel, avec une carte adaptative Teams optionnelle. Utiliser quand l'utilisateur ou l'agent doit livrer les résultats d'une investigation d'incident, d'une analyse de performance, d'un bilan de santé ou d'une validation de changement sous forme de rapport, de compte rendu, de post-mortem ou de PDF — aussi en anglais (observation report, incident report, investigation summary, RCA report, PDF report).
compatibility: Indépendant de l'agent et du modèle. Requiert python3 (bibliothèque standard) pour la validation et le HTML ; la conversion en PDF requiert WeasyPrint (pip install weasyprint) ou Chrome/Chromium/Edge, ou wkhtmltopdf.
---

# Rapport d'observation en PDF

Tu transformes le résultat d'une investigation sur des plateformes de surveillance en un **rapport PDF structuré**. Le PDF s'ouvre sur n'importe quel poste, s'affiche directement dans Teams et ne peut pas être modifié après coup, ce qui en fait une trace fiable de l'analyse.

Tu ne rédiges pas le PDF directement. Tu écris une **source JSON** conforme à `references/report-schema.json` ; le script la valide, masque les données sensibles et produit le PDF (et une carte Teams au besoin). La qualité du rapport dépend surtout du contenu de ce JSON.

Deux lecteurs :
- le **gestionnaire**, qui lit seulement la première page (résumé, impact) ;
- l'**expert**, qui doit pouvoir refaire l'analyse à partir des preuves (requêtes exactes, liens profonds).

## Prérequis et portabilité

Ce skill suppose seulement que tu peux lire et écrire des fichiers et exécuter des commandes. `<SKILL_DIR>` désigne le répertoire qui contient ce `SKILL.md` ; les chemins `scripts/`, `references/`, `assets/` et `examples/` sont relatifs à ce répertoire.

Les données d'observabilité viennent des outils dont tu disposes déjà (connecteurs, API, CLI ou données fournies par l'utilisateur). Ce skill ne les interroge pas lui-même : il met en forme ce que l'investigation a trouvé.

Si tu ne peux pas exécuter de commandes : produis le JSON, applique à la main les vérifications de l'étape 4, et remets le JSON avec la commande de rendu à lancer.

## Options (exprimées dans la demande)

- **Type de rapport** : `incident`, `investigation`, `health-check`, `performance`, `capacity`, `change-validation` (déduis-le si non précisé).
- **Fichier de sortie** : défaut `<id-du-rapport>.pdf` dans le répertoire courant.
- **Langue** : défaut, la langue de la demande (`fr` ou `en` pour les libellés du PDF). Les clés JSON et les énumérations restent en anglais.
- **Format de page** : `Letter` (défaut) ou `A4`.
- **Carte Teams** : si l'utilisateur veut publier dans Teams, génère aussi la carte (étape 6).
- **Classification** : défaut `internal`. Utiliser `confidential` ou `restricted` si le rapport touche des données clients ou réglementées.

## Workflow

### 1. Rassembler le matériel

Avant d'écrire, assure-toi d'avoir, pour la fenêtre de temps analysée :
- la **question** à l'origine de l'investigation ;
- les **sources consultées** (plateforme, type de données, lien) : elles deviennent `scope.sources` (S1, S2…) ;
- pour chaque constat : la **requête exacte** exécutée (DQL, SPL, PromQL…), le résultat chiffré, et si possible un **lien profond** ;
- pour les graphes : les **points de données** de la série temporelle (agrégés à 200 points ou moins), plutôt qu'une capture d'écran ;
- le **dernier changement** avant l'événement (déploiement, configuration, infrastructure) ;
- ce que tu **n'as pas pu vérifier** (accès refusé, rétention dépassée, échantillonnage).

S'il manque une information essentielle (fenêtre de temps, service visé), demande-la. Sinon, note-la dans `limitations` ou `openQuestions` plutôt que de l'inventer.

### 2. Rédiger la source JSON

Lis `references/report-schema.json` (schéma qui fait foi) et `references/writing-guide.md` (comment rédiger chaque section, échelles de sévérité et de confiance). Un exemple complet se trouve dans `examples/example-report.json` et son rendu dans `examples/example-report.pdf`.

Règles essentielles :
- **La conclusion d'abord** : `summary.headline` (quoi, impact, cause probable, état) et 3 à 5 `keyPoints` chiffrés.
- **Un fait = une preuve** : chaque constat (`findings[]`) a au moins une preuve (`evidence[]`) liée à une source (`sourceId`).
- **Faits et hypothèses séparés** : les constats décrivent ce qui est observé ; `rootCause` est une hypothèse avec un niveau de confiance et au moins une alternative écartée.
- **Toujours des limites** : `limitations` est obligatoire.
- **Valeurs de référence** : chaque indicateur d'impact a sa valeur normale (`baseline`).
- **Graphes** : une preuve `type: "chart"` avec `chart.series` (horodatage ISO 8601 avec fuseau, valeur). Ajoute `highlight` pour la fenêtre d'incident, `threshold` pour un SLO ou une limite, `markers` pour les déploiements ou actions (5 au plus).
- **Statut** : `report.status` reste `draft` tant qu'un humain n'a pas relu le rapport. `final` exige `report.reviewedBy`. Ne mets jamais `final` de ta propre initiative.
- **Dates** : ISO 8601 avec fuseau (ex. `2026-11-27T14:05:00-05:00`) ; `scope.timeWindow.timezone` fixe le fuseau d'affichage (ex. `America/Toronto`).

### 3. Masquer les données sensibles

Les journaux et les traces contiennent souvent des renseignements personnels ou des secrets. Retire-les à la source quand tu rédiges les extraits. Le validateur bloque ensuite le rendu s'il détecte des courriels, des numéros de carte ou de NAS, des jetons (JWT, Bearer), des mots de passe, des clés ou des identifiants dans une URL.

Pour masquer automatiquement ce qui est détecté :

```bash
python3 <SKILL_DIR>/scripts/validate_report.py rapport.json --redact rapport.json
```

Le masquage automatique ne remplace pas une relecture : vérifie aussi les noms de clients, les adresses et les identifiants internes inutiles (voir `references/writing-guide.md`).

### 4. Valider

```bash
python3 <SKILL_DIR>/scripts/validate_report.py rapport.json
```

Le validateur vérifie le schéma, l'unicité des identifiants, les références croisées (sources, constats, images), les dates, la règle `final` ⇒ validé par un humain, et les données sensibles. **Corrige toutes les erreurs** et examine les avertissements. Recommence jusqu'à obtenir `OK`.

### 5. Générer le PDF

```bash
python3 <SKILL_DIR>/scripts/render_report.py rapport.json -o rapport.pdf
```

Le script valide la source de nouveau (et refuse de générer s'il trouve une erreur), construit un HTML autonome (CSS, images et graphes SVG intégrés), puis le convertit avec le premier moteur disponible : WeasyPrint, puis Chrome/Chromium/Edge sans interface, puis wkhtmltopdf. Options utiles : `--engine`, `--page-size A4`, `--html rapport.html` pour garder le HTML, `--html-only` si aucun moteur PDF n'est installé.

Si aucun moteur n'est disponible, dis-le à l'utilisateur et propose `pip install weasyprint` ou l'installation de Chrome/Edge. En attendant, livre le HTML (`--html-only`), qui s'ouvre et s'imprime en PDF depuis n'importe quel navigateur.

Si tu peux lire des images ou des PDF, ouvre le PDF produit et vérifie la première page et les graphes avant de livrer.

### 6. Carte Teams (optionnel)

```bash
python3 <SKILL_DIR>/scripts/render_report.py rapport.json -o rapport.pdf \
  --teams-card carte.json --report-url "<URL du PDF une fois déposé>"
```

`carte.json` est un message contenant une carte adaptative (v1.5) : titre, sévérité, état, résumé, points clés, faits (services, durée, fenêtre, confiance, cause probable) et boutons vers le rapport et les sources. Il peut être envoyé tel quel à un webhook de flux de travail Teams (« Publier dans un canal lors de la réception d'une demande webhook ») ou à Power Automate. Le PDF lui-même doit être déposé ailleurs (fichiers du canal, SharePoint) : son URL alimente le bouton « Ouvrir le rapport ».

N'envoie la carte à un webhook que si l'utilisateur le demande explicitement et fournit l'URL du webhook.

### 7. Livrer

- Remets le PDF (et la carte si demandée). Garde le JSON source à côté du PDF : il permet de régénérer le rapport et de comparer des investigations.
- Réponds avec un résumé court : titre, sévérité, cause probable et confiance, nombre de constats et de recommandations, limites importantes, et le rappel que le rapport est un **brouillon à faire valider par un humain**.
- Ne commite pas et ne publie pas le rapport sans demande explicite.

## Personnaliser l'apparence

Les couleurs, polices et marges sont dans `assets/report.css` (variables en tête de fichier). Les libellés français et anglais sont dans le dictionnaire `LABELS` de `scripts/render_report.py`. Le format de page, l'en-tête (classification) et le pied de page (identifiant, agent, validation, numéro de page) sont générés par ce même script.
