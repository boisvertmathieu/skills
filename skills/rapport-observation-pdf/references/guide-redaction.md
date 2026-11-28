# Guide de rédaction du rapport d'observation

Le lecteur principal est un **gestionnaire** qui ouvre le PDF depuis Teams ou un courriel, souvent entre deux rencontres. Le lecteur secondaire est un **développeur ou un analyste** qui doit pouvoir refaire l'analyse. Le rapport sert les deux : la première page pour le gestionnaire, le reste pour l'expert.

## Principes

1. **La conclusion d'abord.** Le gestionnaire doit tout comprendre en lisant seulement la première page (en-tête, résumé et première section du plan). Le reste justifie.
2. **La structure suit le problème.** Il n'y a pas de gabarit unique : le plan et les sections personnalisées reflètent la nature de la situation et ses concepts clés (voir « Concevoir la structure »).
3. **Un fait = une preuve.** Toute affirmation des constats s'appuie sur au moins une preuve : requête exacte, valeur mesurée, extrait de journal, tableau, lien profond.
4. **Séparer les faits des hypothèses.** Les constats décrivent ce qui est observé. La cause racine est une hypothèse avec un niveau de confiance. Ne jamais présenter une hypothèse comme un fait.
5. **Dire ce qu'on ne sait pas.** La section des limites est obligatoire. Un rapport sans limites n'est pas crédible.
6. **Reproductible.** Les requêtes (DQL, SPL, PromQL…) sont copiées telles qu'exécutées, avec la fenêtre de temps. Un humain doit pouvoir les relancer.
7. **Sobre.** Pas d'adjectifs dramatiques (« catastrophique », « massif »). Des chiffres comparés à une référence.

## Concevoir la structure

Avant de rédiger, réponds à trois questions :

1. **Quelle est la nature de la situation ?** Panne, dégradation, risque à venir, bilan sans problème, validation d'un changement, enjeu de sécurité ou de données… Elle détermine `rapport.type`, donc le plan par défaut.
2. **Quels sont les concepts clés ?** Les deux à quatre notions sans lesquelles un gestionnaire ne peut pas suivre le raisonnement (ex. pool de connexions, marge de capacité, limite de débit d'une API externe, réplication de base de données). Elles vont dans `conceptsCles`, avec une `pertinence` qui les relie au cas.
3. **Que faut-il montrer que les sections standard ne montrent pas ?** Un calcul, une comparaison, une projection, une liste de systèmes touchés… Ça devient une section personnalisée (`sections`).

### Sections standard

| Clé | Contenu | Quand l'inclure |
|---|---|---|
| `impact` | Durée, indicateurs avec référence, impact d'affaires, SLO | Dès qu'il y a un effet mesurable ou un risque chiffrable |
| `conceptsCles` | Notions centrales expliquées simplement | Dès qu'un terme technique porte la conclusion |
| `portee` | Question, services, fenêtre, sources | Toujours (affichée au plan par défaut) |
| `chronologie` | Événements datés | Incidents, changements, tout ce qui a un « avant/après » |
| `constats` | Faits observés avec preuves | **Toujours** (obligatoire) |
| `causeRacine` | Hypothèse, raisonnement, alternatives | Incidents, investigations, problèmes de performance |
| `recommandations` | Actions priorisées | Dès qu'une action est utile ; facultatif pour un bilan sans problème |
| `limites` | Ce qui n'a pas été vérifié | **Toujours** (obligatoire) |
| `questionsOuvertes` | Points à trancher par un humain | S'il en reste |

Le **résumé** est toujours affiché en tête, juste après l'en-tête ; il n'apparaît pas dans le plan.

### Plan par défaut selon le type

Sans `plan`, les sections présentes s'affichent dans cet ordre, et les sections personnalisées s'insèrent juste après les constats :

| Type | Ordre |
|---|---|
| `incident` | impact, conceptsCles, portee, chronologie, constats, causeRacine, recommandations, limites, questionsOuvertes |
| `investigation` | conceptsCles, portee, impact, constats, causeRacine, chronologie, recommandations, limites, questionsOuvertes |
| `performance` | impact, conceptsCles, portee, constats, causeRacine, chronologie, recommandations, limites, questionsOuvertes |
| `bilan-sante` | impact, portee, constats, recommandations, conceptsCles, limites, questionsOuvertes, chronologie, causeRacine |
| `capacite` | impact, conceptsCles, portee, constats, recommandations, limites, questionsOuvertes, chronologie, causeRacine |
| `validation-changement` | impact, portee, chronologie, constats, recommandations, conceptsCles, limites, questionsOuvertes, causeRacine |

Écris un `plan` explicite quand l'ordre par défaut ne sert pas le lecteur. Par exemple, mettre une section personnalisée de projection juste après les constats et repousser la portée à la fin. Toute section qui a du contenu doit alors figurer au plan, sinon elle n'est pas affichée (le validateur avertit).

`titresSections` renomme une section standard pour coller au contexte : « Observations » plutôt que « Constats » pour un bilan de santé, « Marge de capacité » plutôt que « Impact » pour une analyse de capacité.

### Sections personnalisées

Une section personnalisée a un `id` (minuscules et tirets), un `titre` et une suite de `blocs` :

| Bloc | Champs | Usage typique |
|---|---|---|
| `texte` | `texte` | Explication, méthode, contexte |
| `liste` | `elements`, `ordonnee` | Systèmes touchés, étapes, critères |
| `tableau` | `colonnes`, `lignes` | Comparaison, scénarios, inventaire (30 lignes max.) |
| `indicateurs` | `indicateurs` | Chiffres clés sous forme de tuiles |
| `graphique` | `graphique` | Série temporelle (mêmes options que dans une preuve) |
| `requete` | `requete`, `langageRequete`, `lien` | Requête de la section |
| `extrait` | `extrait` | Extrait de journal ou de configuration (masqué) |
| `encadre` | `texte`, `ton` (info, attention, critique), `titre` | Mise en garde, hypothèse clé, décision à prendre |
| `image` | `image` | Schéma ou capture, seulement si rien d'autre ne convient |

Tous les blocs acceptent `titre`, `libelle` et `source` (identifiant d'une source, pour la traçabilité).

### Idées de sections selon la situation

| Situation | Sections personnalisées utiles |
|---|---|
| Saturation d'une ressource (pool, fils d'exécution, file) | Calcul de saturation (débit × durée d'occupation), comparaison des versions |
| Dépendance externe en cause | Carte des appels (liste ou tableau), temps de réponse de la dépendance, mécanismes de protection en place (délais, disjoncteur, nouvelles tentatives) |
| Problème lié à un déploiement | Comparaison avant/après par indicateur, différences de configuration |
| Capacité ou croissance | Projection par scénario, nœuds ou instances les plus chargés, date estimée d'atteinte de la limite |
| Erreurs fonctionnelles ou données | Répartition des erreurs par type, volume de données touchées, validation de l'intégrité |
| Sécurité ou accès | Comptes ou points d'entrée touchés, fenêtre d'exposition, mesures déjà prises (en restant factuel) |
| Bilan de santé sans problème | Tableau d'état par service, tendances à surveiller |
| Validation de changement | Critères d'acceptation et résultat de chacun (tableau) |

N'ajoute une section personnalisée que si elle aide à comprendre ou à décider. Deux ou trois au plus ; au-delà, le rapport perd sa clarté.

## Section par section

### `resume.essentiel`
Une ou deux phrases, 280 caractères au plus. Elles répondent à : quoi, quel impact, cause probable, état actuel.

- Bon : « Le temps de réponse du service de paiement a triplé entre 14 h 05 et 14 h 52, à cause d'un pool de connexions saturé après le déploiement 4.12. Résolu par retour arrière ; aucune perte de transaction. »
- Mauvais : « Plusieurs anomalies ont été détectées sur différents composants et nécessitent une analyse approfondie. »

### `resume.pointsCles`
De 3 à 5 puces, chacune autonome et chiffrée si possible. Elles sont reprises dans la carte Teams.

### `severite`
| Valeur | Quand l'utiliser |
|---|---|
| `critique` | Service essentiel indisponible, perte ou corruption de données, impact client massif, enjeu de conformité |
| `elevee` | Dégradation importante visible par les clients ou objectif de service non respecté |
| `moyenne` | Dégradation partielle, contournement possible, ou risque probable à court terme |
| `faible` | Anomalie sans impact client mesurable |
| `info` | Observation ou bilan de santé sans problème |

### `confiance`
| Valeur | Critère |
|---|---|
| `elevee` | Plusieurs sources indépendantes concordent (ex. métriques, journaux et changement corrélé dans le temps), aucune explication alternative plausible |
| `moyenne` | Corrélation claire, mais une seule source, une projection, ou une alternative non exclue |
| `faible` | Indices partiels ; il faut une vérification humaine avant d'agir |

### `conceptsCles`
- Six au plus, idéalement deux à quatre.
- `definition` : une ou deux phrases sans jargon, comme à un gestionnaire qui ne connaît pas la technologie.
- `pertinence` : le lien avec ce cas précis (« Quand toutes les connexions sont occupées, les nouveaux paiements attendent… »).
- Ne pas expliquer ce que le lecteur sait déjà (ex. « serveur », « base de données »).

### `impact`
- `affaires` : en langage non technique (clients, transactions, opérations, conformité). Pas de nom de pod ni de classe Java.
- `indicateurs` : de 2 à 4 indicateurs avec leur `reference` (valeur normale ou cible). Une valeur sans référence ne dit rien.
- `slo` : seulement si des objectifs de service sont définis. Ne pas inventer de cible.

### `chronologie`
Ordre chronologique. Inclure le **dernier changement** avant l'événement (déploiement, configuration, infrastructure), même s'il semble sans lien : c'est la première chose qu'un gestionnaire demande.

### `constats`
- De 2 à 6 constats, du plus important au moins important.
- Titre = le fait observé, pas l'outil (« Saturation du pool de connexions JDBC », pas « Analyse Dynatrace »).
- Preuves :
  - `requete` : la requête exacte avec `langageRequete` et `source`, et `lien` si possible.
  - `graphique` : préférer les données (`graphique.series`) à une capture d'écran. Le script dessine le graphique, surligne la période d'incident (`surlignage`), trace un `seuil` et des `reperes`. Réduire à 200 points ou moins (agrégation par minute ou par 5 minutes).
  - `tableau` : un petit tableau de valeurs (les 10 points d'entrée les plus lents, les nœuds les plus chargés…).
  - `extrait-journal` : 30 lignes au plus, **masquées**, en gardant l'horodatage et le niveau.
  - `mesure` : une valeur ponctuelle (`valeur`) avec son contexte dans `libelle`.
  - `image` : seulement si aucune donnée brute n'est disponible.

### `causeRacine`
- `hypothese` : une phrase.
- `raisonnement` : la chaîne causale qui relie les constats (C1 → C2 → C3).
- `alternatives` : au moins une hypothèse écartée, avec la raison. C'est ce qui montre que l'analyse a été faite.
- Si aucune cause ne peut être établie, le dire avec `confiance: "faible"` plutôt que d'omettre la section.

### `recommandations`
Actions concrètes et vérifiables, qui commencent par un verbe. `immediate` = dans les 24 heures, `court-terme` = ce sprint ou le prochain, `long-terme` = amélioration structurelle. Ne pas indiquer de `responsable` si on ne le connaît pas.

### `limites`
Exemples : rétention des journaux dépassée, accès refusé à un index, échantillonnage des traces, horloges non synchronisées, absence de données avant telle heure, corrélation sans preuve de causalité, hypothèse d'une projection.

## Données sensibles

Avant le rendu, retirer ou masquer :
- renseignements personnels : noms de clients, courriels, téléphones, adresses, numéros d'assurance sociale, dates de naissance ;
- données financières : numéros de carte, de compte, de transit ;
- secrets : jetons, mots de passe, clés d'API, chaînes de connexion, en-têtes `Authorization`, témoins de session ;
- identifiants internes non nécessaires à la compréhension.

Remplacer par un jeton explicite : `[COURRIEL]`, `[CARTE]`, `[JETON]`, `client-***42`. Le script `valider_rapport.py` détecte les cas les plus courants, mais **ne remplace pas une relecture**.

## Ton et langue

- Rapport en français par défaut ; `rapport.langue: "en"` produit les libellés du PDF en anglais (le contenu rédigé suit alors la langue du lecteur).
- Phrases courtes, voix active.
- Heures au format local (ex. 14 h 05).
- Clés et valeurs énumérées du JSON sans accents, exactement comme dans le schéma.
