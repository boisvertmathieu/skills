---
name: rapport-observation-pdf
description: Produit un rapport d'observation structuré en PDF à partir d'une investigation faite sur des plateformes de surveillance (Dynatrace, Splunk, Grafana, Prometheus, OpenShift…), dont la structure s'adapte à la situation et à ses concepts clés, lisible par un gestionnaire et partageable dans Teams ou par courriel, avec une carte adaptative Teams facultative. Utiliser quand il faut livrer les résultats d'une investigation d'incident, d'une analyse de performance ou de capacité, d'un bilan de santé ou d'une validation de changement sous forme de rapport, de compte rendu, de post-mortem, d'analyse de cause racine ou de PDF.
compatibility: Indépendant de l'agent et du modèle. Requiert python3 (bibliothèque standard) pour la validation et le HTML ; la conversion en PDF requiert WeasyPrint (pip install weasyprint), Chrome, Chromium ou Edge, ou wkhtmltopdf.
---

# Rapport d'observation en PDF

Tu transformes le résultat d'une investigation sur des plateformes de surveillance en un **rapport PDF structuré**. Le PDF s'ouvre sur n'importe quel poste, s'affiche directement dans Teams et ne peut pas être modifié après coup, ce qui en fait une trace fiable de l'analyse.

Tu ne rédiges pas le PDF directement. Tu écris une **source JSON** conforme à `references/schema-rapport.json` ; les scripts la valident, masquent les données sensibles et produisent le PDF (et une carte Teams au besoin). La qualité du rapport dépend surtout du contenu et de la structure de ce JSON.

**La structure n'est pas figée.** Seuls l'en-tête, le résumé, les constats et les limites sont obligatoires. Tu choisis les autres sections, leur ordre et leurs titres, et tu ajoutes des sections personnalisées selon la nature du problème et ses concepts clés.

Deux lecteurs :
- le **gestionnaire**, qui lit surtout la première page ;
- l'**expert**, qui doit pouvoir refaire l'analyse à partir des preuves (requêtes exactes, liens profonds).

## Prérequis et portabilité

Ce skill suppose seulement que tu peux lire et écrire des fichiers et exécuter des commandes. `<DOSSIER_SKILL>` désigne le répertoire qui contient ce `SKILL.md` ; les chemins `scripts/`, `references/`, `assets/` et `examples/` sont relatifs à ce répertoire.

Les données d'observabilité viennent des outils dont tu disposes déjà (connecteurs, API, CLI ou données fournies par l'utilisateur). Ce skill ne les interroge pas lui-même : il met en forme ce que l'investigation a trouvé.

Si tu ne peux pas exécuter de commandes : produis le JSON, applique à la main les vérifications de l'étape 5 et remets le JSON avec la commande de génération à lancer.

## Options (exprimées dans la demande)

- **Type de rapport** : `incident`, `investigation`, `performance`, `capacite`, `bilan-sante`, `validation-changement` (déduis-le si non précisé).
- **Fichier de sortie** : défaut `<id-du-rapport>.pdf` dans le répertoire courant.
- **Langue des libellés** : français par défaut ; `rapport.langue: "en"` pour un lecteur anglophone.
- **Format de page** : `Letter` (défaut) ou `A4`.
- **Carte Teams** : si l'utilisateur veut publier dans Teams, génère aussi la carte (étape 7).
- **Classification** : défaut `interne` ; `confidentiel` ou `restreint` si le rapport touche des données clients ou réglementées.
- **Structure imposée** : si l'utilisateur demande des sections précises ou un ordre précis, respecte-le avec `plan` et `titresSections`.

## Déroulement

### 1. Rassembler le matériel

Avant d'écrire, assure-toi d'avoir, pour la fenêtre de temps analysée :
- la **question** à l'origine de l'investigation ;
- les **sources consultées** (plateforme, nature des données, lien) : elles deviennent `portee.sources` (S1, S2…) ;
- pour chaque constat : la **requête exacte** exécutée (DQL, SPL, PromQL…), le résultat chiffré et, si possible, un **lien profond** ;
- pour les graphiques : les **points de données** de la série temporelle (200 points au plus, agrégés), plutôt qu'une capture d'écran ;
- le **dernier changement** avant l'événement (déploiement, configuration, infrastructure) ;
- ce que tu **n'as pas pu vérifier** (accès refusé, rétention dépassée, échantillonnage).

S'il manque une information essentielle (fenêtre de temps, service visé), demande-la. Sinon, note-la dans `limites` ou `questionsOuvertes` plutôt que de l'inventer.

### 2. Concevoir la structure

Lis la section « Concevoir la structure » de `references/guide-redaction.md`, puis décide :

1. **La nature de la situation** → `rapport.type`, qui fixe un plan par défaut adapté (un incident met en avant la chronologie et la cause racine ; une analyse de capacité met en avant la marge et les projections ; un bilan de santé n'a souvent ni cause racine ni chronologie).
2. **Les concepts clés** → `conceptsCles` : les deux à quatre notions sans lesquelles un gestionnaire ne peut pas suivre la conclusion, chacune avec sa `pertinence` dans ce cas précis.
3. **Ce que les sections standard ne montrent pas** → des sections personnalisées (`sections`), faites de blocs : texte, liste, tableau, indicateurs, graphique, requête, extrait, encadré, image. Exemples : calcul de saturation, comparaison avant/après un déploiement, projection par scénario, systèmes touchés, critères d'acceptation d'un changement. Deux ou trois au plus.
4. **L'ordre et les titres** → `plan` si l'ordre par défaut ne sert pas le lecteur, `titresSections` pour renommer une section standard (ex. « Observations » au lieu de « Constats »).

Omet les sections standard qui n'apportent rien dans ce cas, sauf `constats` et `limites`, qui sont obligatoires.

### 3. Rédiger la source JSON

Lis `references/schema-rapport.json` (schéma qui fait foi) et le reste de `references/guide-redaction.md` (comment rédiger chaque section, échelles de sévérité et de confiance). Deux exemples complets, de structures différentes, accompagnent le skill :
- `examples/exemple-incident.json` → `examples/exemple-incident.pdf` : incident avec plan par défaut, concepts clés et une section personnalisée de calcul ;
- `examples/exemple-capacite.json` → `examples/exemple-capacite.pdf` : analyse de capacité avec plan explicite, titres renommés et une section de projection, sans chronologie ni cause racine.

Règles essentielles :
- **La conclusion d'abord** : `resume.essentiel` (quoi, impact, cause probable, état) et 3 à 5 `pointsCles` chiffrés.
- **Un fait = une preuve** : chaque constat a au moins une preuve liée à une source (`source`).
- **Faits et hypothèses séparés** : les constats décrivent ce qui est observé ; `causeRacine` est une hypothèse avec un niveau de confiance et au moins une alternative écartée.
- **Toujours des limites** : `limites` est obligatoire.
- **Valeurs de référence** : chaque indicateur a sa `reference` (valeur normale ou cible).
- **Graphiques** : `graphique.series` avec des paires [horodatage ISO 8601 avec fuseau, valeur] ; `surlignage` pour la période d'incident, `seuil` pour un objectif ou une limite, `reperes` pour les déploiements ou actions (5 au plus).
- **Statut** : `rapport.statut` reste `brouillon` tant qu'un humain n'a pas relu le rapport. `final` exige `rapport.valideePar`. Ne mets jamais `final` de ta propre initiative.
- **Dates** : ISO 8601 avec fuseau (ex. `2026-11-27T14:05:00-05:00`) ; `portee.fenetre.fuseau` fixe le fuseau d'affichage (ex. `America/Toronto`).
- **Clés et valeurs énumérées** : sans accents, exactement comme dans le schéma (`severite: "elevee"`, `etat: "resolu"`).

### 4. Masquer les données sensibles

Les journaux et les traces contiennent souvent des renseignements personnels ou des secrets. Retire-les à la source quand tu rédiges les extraits. Le validateur bloque ensuite la génération s'il détecte des courriels, des numéros de carte ou de NAS, des jetons (JWT, Bearer), des mots de passe, des clés ou des identifiants dans une URL.

Pour masquer automatiquement ce qui est détecté :

```bash
python3 <DOSSIER_SKILL>/scripts/valider_rapport.py rapport.json --masquer rapport.json
```

Le masquage automatique ne remplace pas une relecture : vérifie aussi les noms de clients, les adresses et les identifiants internes inutiles (voir `references/guide-redaction.md`).

### 5. Valider

```bash
python3 <DOSSIER_SKILL>/scripts/valider_rapport.py rapport.json
```

Le validateur vérifie le schéma, l'unicité des identifiants, le plan (sections connues, avec du contenu, sections obligatoires présentes), les références croisées (sources, constats, images), les dates, la règle « final ⇒ validé par un humain », les sections habituelles pour le type de rapport et les données sensibles. Il affiche aussi le **plan effectif**. **Corrige toutes les erreurs** et examine les avertissements. Recommence jusqu'à obtenir `OK`.

### 6. Générer le PDF

```bash
python3 <DOSSIER_SKILL>/scripts/generer_rapport.py rapport.json -o rapport.pdf
```

Le script valide la source de nouveau (et refuse de générer s'il trouve une erreur), construit un HTML autonome selon le plan (CSS, images et graphiques SVG intégrés), puis le convertit avec le premier moteur disponible : WeasyPrint, puis Chrome, Chromium ou Edge sans interface, puis wkhtmltopdf. Options utiles : `--moteur`, `--format-page A4`, `--html rapport.html` pour garder le HTML, `--html-seulement` si aucun moteur PDF n'est installé.

Si aucun moteur n'est disponible, dis-le à l'utilisateur et propose `pip install weasyprint` ou l'installation de Chrome ou Edge. En attendant, livre le HTML (`--html-seulement`), qui s'ouvre et s'imprime en PDF depuis n'importe quel navigateur.

Si tu peux lire des images ou des PDF, ouvre le PDF produit et vérifie la première page, les graphiques et les sections personnalisées avant de livrer.

### 7. Carte Teams (facultatif)

```bash
python3 <DOSSIER_SKILL>/scripts/generer_rapport.py rapport.json -o rapport.pdf \
  --carte-teams carte.json --url-rapport "<URL du PDF une fois déposé>"
```

`carte.json` est un message contenant une carte adaptative (v1.5) : titre, sévérité, état, résumé, points clés, faits (services, durée, fenêtre, confiance, cause probable) et boutons vers le rapport et les sources. Il peut être envoyé tel quel à un webhook de flux de travail Teams (« Publier dans un canal lors de la réception d'une demande webhook ») ou à Power Automate. Le PDF lui-même doit être déposé ailleurs (fichiers du canal, SharePoint) : son URL alimente le bouton « Ouvrir le rapport ».

N'envoie la carte à un webhook que si l'utilisateur le demande explicitement et fournit l'URL du webhook.

### 8. Livrer

- Remets le PDF (et la carte si demandée). Garde le JSON source à côté du PDF : il permet de régénérer le rapport et de comparer des investigations.
- Réponds avec un résumé court : titre, sévérité, cause probable et confiance, structure retenue (sections personnalisées ajoutées et pourquoi), nombre de constats et de recommandations, limites importantes, et le rappel que le rapport est un **brouillon à faire valider par un humain**.
- Ne commite pas et ne publie pas le rapport sans demande explicite.

## Personnaliser l'apparence

Les couleurs, polices et marges sont dans `assets/rapport.css` (variables en tête de fichier). Les libellés français et anglais sont dans le dictionnaire `LIBELLES` de `scripts/generer_rapport.py`. Le format de page, l'en-tête (classification) et le pied de page (identifiant, agent, validation, numéro de page) sont générés par ce même script.
