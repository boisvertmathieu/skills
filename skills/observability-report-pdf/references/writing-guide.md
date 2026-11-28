# Guide de rédaction du rapport d'observation

Le lecteur principal est un **gestionnaire** qui ouvre le PDF depuis Teams ou un courriel, souvent entre deux rencontres. Le lecteur secondaire est un **développeur ou un analyste** qui doit pouvoir refaire l'analyse. Le rapport sert les deux : la première page pour le gestionnaire, le reste pour l'expert.

## Principes

1. **La conclusion d'abord.** Le gestionnaire doit tout comprendre en lisant seulement la première page (en-tête, résumé, impact). Le reste justifie.
2. **Un fait = une preuve.** Toute affirmation des constats s'appuie sur au moins une preuve : requête exacte, valeur mesurée, extrait de log, lien profond.
3. **Séparer les faits des hypothèses.** Les constats décrivent ce qui est observé. La cause racine est une hypothèse avec un niveau de confiance. Ne jamais présenter une hypothèse comme un fait.
4. **Dire ce qu'on ne sait pas.** La section des limites est obligatoire. Un rapport sans limites n'est pas crédible.
5. **Reproductible.** Les requêtes (DQL, SPL, PromQL…) sont copiées telles qu'exécutées, avec la fenêtre de temps. Un humain doit pouvoir les relancer.
6. **Sobre.** Pas d'adjectifs dramatiques (« catastrophique », « massif »). Des chiffres comparés à une référence.

## Section par section

### `summary.headline`
Une ou deux phrases, 280 caractères max. Elles répondent à : quoi, quel impact, cause probable, état actuel.

- Bon : « Le temps de réponse du service de paiement a triplé entre 14 h 05 et 14 h 52, à cause d'un pool de connexions saturé après le déploiement 4.12. Résolu par retour arrière ; aucune perte de transaction. »
- Mauvais : « Plusieurs anomalies ont été détectées sur différents composants et nécessitent une analyse approfondie. »

### `summary.keyPoints`
De 3 à 5 puces, chacune autonome, chiffrée si possible. C'est ce qui sera repris dans la carte Teams.

### `summary.severity`
| Valeur | Quand l'utiliser |
|---|---|
| `critical` | Service essentiel indisponible, perte ou corruption de données, impact client massif, enjeu de conformité |
| `high` | Dégradation importante visible par les clients ou bris de SLO |
| `medium` | Dégradation partielle, contournement possible, aucun bris de SLO |
| `low` | Anomalie sans impact client mesurable |
| `info` | Observation ou bilan de santé sans problème |

### Niveaux de confiance (`confidence`)
| Valeur | Critère |
|---|---|
| `high` | Plusieurs sources indépendantes concordent (ex. métriques + logs + changement corrélé dans le temps), aucune explication alternative plausible |
| `medium` | Corrélation claire, mais une seule source ou une alternative non exclue |
| `low` | Indices partiels ; il faut une vérification humaine avant d'agir |

### `impact`
- `business` : en langage non technique (clients, transactions, opérations, conformité). Pas de nom de pod ni de classe Java.
- `metrics` : de 2 à 4 indicateurs avec leur valeur normale (`baseline`). Une valeur sans référence ne dit rien.
- `slos` : seulement si des SLO sont définis. Ne pas inventer de cible.

### `timeline`
Ordre chronologique, heure locale du lecteur. Inclure le **dernier changement** avant l'incident (déploiement, configuration, infrastructure), même s'il semble sans lien : c'est la première chose qu'un gestionnaire demande.

### `findings`
- De 2 à 6 constats, du plus important au moins important.
- Titre = le fait observé, pas l'outil (« Saturation du pool de connexions JDBC », pas « Analyse Dynatrace »).
- Preuves :
  - `query` : la requête exacte + `queryLanguage` + `sourceId`, et `link` si possible.
  - `chart` : préférer les données (`chart.series`) à une capture d'écran. Le script dessine le graphe et surligne la fenêtre d'incident. Réduire à 200 points ou moins (agrégation par minute ou par 5 minutes).
  - `log-excerpt` : 30 lignes max, **masquées**, en gardant l'horodatage et le niveau.
  - `metric` : une valeur ponctuelle (`value`) avec son contexte dans `label`.
  - `image` : seulement si aucune donnée brute n'est disponible.

### `rootCause`
- `hypothesis` : une phrase.
- `reasoning` : la chaîne causale qui relie les constats (F1 → F2 → F3).
- `alternatives` : au moins une hypothèse écartée, avec la raison. C'est ce qui montre que l'analyse a été faite.
- Si aucune cause ne peut être établie, le dire avec `confidence: low` plutôt que d'omettre la section.

### `recommendations`
Actions concrètes et vérifiables, avec un verbe d'action. `immediate` = dans les 24 h, `short-term` = ce sprint ou le prochain, `long-term` = amélioration structurelle. Ne pas proposer de responsable (`owner`) si on ne le connaît pas.

### `limitations`
Exemples : rétention des logs dépassée, accès refusé à un index, échantillonnage des traces, horloges non synchronisées, absence de données avant telle heure, corrélation sans preuve de causalité.

## Données sensibles

Avant le rendu, retirer ou masquer :
- renseignements personnels : noms de clients, courriels, téléphones, adresses, numéros d'assurance sociale, dates de naissance ;
- données financières : numéros de carte, de compte, de transit ;
- secrets : jetons, mots de passe, clés d'API, chaînes de connexion, en-têtes `Authorization`, cookies de session ;
- identifiants internes non nécessaires à la compréhension.

Remplacer par un jeton explicite : `[COURRIEL]`, `[CARTE]`, `[JETON]`, `client-***42`. Le script `validate_report.py` détecte les cas les plus courants, mais **ne remplace pas une relecture**.

## Ton et langue

- Écrire dans la langue de la demande (`report.language`). Clés JSON et énumérations toujours en anglais.
- Phrases courtes, voix active, termes techniques expliqués au besoin dans `glossary`.
- Heures au format local (ex. 14 h 05 en français).
