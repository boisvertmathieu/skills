# Intégration à un agent d’investigation

## Installation et exécution

Le générateur utilise Node.js 20+ et les modules du [moteur Archify 3.3.5](https://github.com/tt-a1i/archify/tree/694919b8b402137380e97b4f65f0f9ae244cf622/archify). Depuis le dossier du skill, exécuter une fois `node scripts/archify.mjs installer`. Git récupère uniquement le dossier du moteur et les fichiers racine à cette révision. La commande affiche le chemin installé. Elle est réutilisable et ne lit aucune enquête.

- Le cache par défaut se trouve dans `~/.cache/rapport-incident-visuel/<révision>`. Définir `ARCHIFY_CACHE` pour en changer la racine lors de l’installation et de l’exécution.
- Sur un poste sans réseau, copier le dossier `archify` installé avec ses notices et définir `ARCHIFY_HOME` vers le dossier contenant `bin/archify.mjs`. Cette variable désigne une installation de confiance fournie par l’opérateur et prévaut sur le cache. Sa version est contrôlée. Le rendu se fait localement, sans npm ni navigateur.
- Les diagrammes natifs lancent des sous-processus Node et utilisent un dossier temporaire local. Si l’environnement Windows refuse les liens physiques ou si le volume ne les gère pas, utiliser un répertoire temporaire accessible avec prise en charge des liens physiques.

Exemple de consigne à ajouter à l’agent existant.

> À la fin de l’investigation, utilise le skill rapport-incident-visuel. Réutilise nos observations JSON et produis rapport.html. Si les données le permettent, ajoute une chronologie, le taux de 5xx avec le trafic de référence et une ventilation par version et région. Attribue chaque résultat à sa source. Explique les lacunes, conserve le brouillon et retourne le chemin du fichier.

```sh
node scripts/generer.mjs examples/incident.json --verifier
node scripts/generer.mjs examples/incident.json -o rapport.html --style editorial
node scripts/generer.mjs observations.json --visuels visuels.json -o rapport.html
```

L’argument `-` à la place du fichier lit un unique JSON UTF-8 sur l’entrée standard. Avec `--verifier`, le générateur construit et contrôle le rapport en mémoire. Avec `-o`, il écrit aussi le HTML. Succès sur stdout avec code 0 et reçu JSON contenant `ok`, `sortie`, `statut`, `archify`, `panneaux`, `graphiques`, `diagrammes`, `sources`, `octets`. Échec sur stderr avec code non nul. Attendre le succès avant de joindre le fichier à une réponse.

Exemple Python pour un agent qui détient déjà un dictionnaire `observations`.

```python
import json
import subprocess
from pathlib import Path

def produire(skill, observations, sortie):
    cmd = ["node", str(Path(skill) / "scripts" / "generer.mjs"), "-", "-o", str(sortie)]
    resultat = subprocess.run(cmd, input=json.dumps(observations), encoding="utf-8",
                              capture_output=True, check=True)
    return json.loads(resultat.stdout)["sortie"]
```

## Données communes

Le [schéma JSON](schema-rapport.json) étend la version 1.0 de `rapport-observation-pdf`. Les sections obligatoires sont `versionSchema`, `rapport`, `portee`, `resume`, `constats` et `limites`. Chaque constat doit avoir au moins une preuve sourcée. Utiliser des identifiants distincts par collection. Référencer les sources par leur champ `id`. La numérotation des renvois suit l’ordre de lecture.

- Horodatages ISO 8601 avec `Z` ou décalage explicite. Le fuseau IANA de `portee.fenetre.fuseau` sert à l’affichage, par défaut UTC. Un événement hors fenêtre est signalé. Les mesures doivent tenir dans la fenêtre.
- `chronologie` est ordonnée automatiquement. Chaque entrée accepte `heure`, `type`, `evenement`, `source` et un `titre` facultatif de 40 caractères maximum. Le titre court est une extension visuelle. Omettre ce champ dans un fichier destiné aussi au skill PDF.
- Le rapport comprend les rubriques renseignées. Un `plan` explicite fixe leur ordre et leur présence. Inclure `constats` et `limites`. La rubrique `visuels` est placée avant les constats si elle n’est pas citée. Utiliser `titresSections` pour renommer une rubrique et `sections` pour ajouter des tableaux ou des explications.
- Les images référencées par le format PDF restent des pièces jointes externes, signalées dans le rapport. Aucun fichier d’image n’est chargé par le convertisseur. Les annotations `surlignage` et `reperes` sont détaillées sous les courbes. Les libellés du rapport sont français et les commandes natives d’Archify sont en anglais.
- `illustration: true` identifie un exercice fictif. Le paramètre `style` accepte `clean`, `editorial`, `product` et `swiss`. L’option CLI `--style` a priorité.

## Ajouter des vues sans changer l’agent

Utiliser la liste `visuels` dans les observations, ou fournir la liste seule avec `--visuels` pour laisser intacte la source du PDF. Les deux listes sont concaténées. Voir [l’exemple intégral](../examples/incident.json). Chaque vue a un `titre`, une `source` et éventuellement une `note` de lecture.

| Type | Données et interprétation |
|---|---|
| `taux` | `points` contient des triplets [début, erreurs, requêtes] pour des tranches disjointes de `intervalleSecondes`. `seuil` facultatif en pourcentage. Fournir des écarts par tranche pour des compteurs cumulatifs. |
| `repartition` | `critere`, `unite`, `mode` et `lignes`. Chaque ligne a `element` et `valeur`. Le mode `nombre` classe les volumes. Le mode `taux` exige aussi le `total` de chaque ligne. Le mode `part` affiche jusqu’à douze catégories exclusives. |
| `serie` | `graphique` au format commun du PDF. Une à quatre séries de paires [date, valeur] sur le même pas régulier avec une unité commune. Ne pas interpoler des trous. Séparer les périodes continues et expliquer les lacunes. |
| `diagramme` | `spec` contient un diagramme JSON natif validé par Archify. Utiliser le schéma du type choisi et documenter les liens observés. |
| `archify` | `mermaid` contient un graphique numérique pris en charge par Archify, sans clôtures Markdown. Voir [les modes natifs](archify.md). |

Le taux pondéré vaut 100 × somme des erreurs / somme des requêtes. Le pic est calculé avant arrondi. Un volume nul rend le taux indéfini. Les tranches vides ou absentes entre deux points interrompent le tracé. Une mesure isolée reste lisible en texte. Le calcul porte sur les tranches fournies. Indiquer dans la note tout décalage de couverture avec la période de l’incident.

Pour croiser deux critères, utiliser des groupes nommés, par exemple « Est / 7.4 » et « Est / 7.3 », avec le dénominateur propre à chaque groupe. Pour deux ventilations indépendantes, utiliser deux vues. Ne pas additionner les deux totaux.

## Extension du générateur

Pour un nouveau calcul métier, ajouter une variante à `$defs.visuel.oneOf` et sa définition dans le schéma. Chaque variante porte un `type.const` distinct. Ajouter sa conversion dans `visuel()` de `scripts/rapport.mjs`, les calculs dans `scripts/graphiques.mjs` et les invariants dans `tests`. Garder le moteur intact. Si de nouveaux mots-clés JSON Schema sont utilisés, compléter aussi `structure()` dans `scripts/validation.mjs`. Exécuter `node --test tests/rapport.test.mjs` après l’installation.
