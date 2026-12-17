# Modes natifs d’Archify

Le script `scripts/archify.mjs` fournit `installer` et `chemin`, puis transmet les autres commandes à la CLI officielle. Le chemin affiché par `node scripts/archify.mjs chemin` contient les schémas, exemples, références, licences et attributions de la révision installée. Les indications qui suivent concernent ce dossier. Les entrées et sorties de la CLI sont relatives au répertoire courant.

## Sélectionner le bon diagramme

| Question | Type natif |
|---|---|
| Quand les changements et alertes ont-ils eu lieu ? | `timeline` |
| Quels appels ont consommé le temps d’une requête ? | `waterfall` |
| Quel composant a répondu en erreur ? | `sequence` |
| Quels services et dépendances partagent le même risque ? | `architecture` |
| Comment une donnée erronée s’est-elle propagée ? | `dataflow` |
| Quelle branche du processus a échoué ? | `workflow` |
| Quel état ou quelle transition bloque le traitement ? | `lifecycle` |
| Quelles ressources sont rattachées à chaque grappe ? | `tree` |
| Quelles entités et clés relient les enregistrements ? | `erd` |
| Quelles classes et interfaces interviennent dans le défaut ? | `class` |

Consulter `schemas/<type>.schema.json` et l’exemple correspondant dans `examples/`. Le guide `references/authoring-contract.md` décrit les contraintes de disposition. Pour un rapport, placer le JSON natif complet dans `visuels[].spec` avec `type: "diagramme"`. Les deux niveaux de validation vérifient la structure et la composition. Le titre, la source et la note de la vue explicitent ce que démontre le diagramme. Garder les dépendances supposées distinctes des chemins observés. Marquer les données simulées par `meta.evidence` quand le schéma le permet.

Pour une livraison distincte, écrire le fichier de spécification puis utiliser par exemple les commandes suivantes.

```sh
node scripts/archify.mjs validate timeline frise.json --json
node scripts/archify.mjs finalize timeline frise.json frise.html --quality standard --json --no-update-notice
node scripts/archify.mjs export-svg timeline frise.json frise.svg --theme light --json
```

Lire le reçu, corriger les erreurs et examiner le rendu. Les commandes et formats disponibles dépendent du type de diagramme. Voir `references/viewer-runtime.md` pour le lecteur et les exports et `references/story-authoring.md` pour la lecture guidée. Utiliser `node scripts/archify.mjs --help` pour les autres fonctions de la CLI.

## Graphiques et pages libres

Les graphiques numériques du bloc `archify` utilisent la syntaxe prise en charge par le moteur, dont `xychart-beta`, `pie`, `quadrantChart`, `sankey-beta`, `radar-beta` et `venn-beta`. Le moteur les transforme en SVG statiques dans la page. Les diagrammes natifs ont en plus un lecteur interactif.

Exemple fictif de vue complémentaire dans le tableau passé à `--visuels`.

```json
[
  {
    "type": "archify",
    "titre": "Latence avant et après le changement",
    "source": "S1",
    "mermaid": "xychart-beta\n  x-axis [\"p50\", \"p95\", \"p99\"]\n  y-axis \"ms\" 0 --> 800\n  bar \"Avant\" [82, 210, 300]\n  bar \"Après\" [89, 430, 710]",
    "note": "Deux périodes de 15 minutes sur les mêmes routes."
  }
]
```

Pour une demande de mise en page sur mesure, suivre `references/explainer-authoring.md` dans le dossier du moteur. On peut notamment charger des séries CSV ou JSON locales avec `@chart`, relier des étapes à des nœuds avec `@steps`, ou inclure des images via `@image`. Vérifier les fichiers et retirer les informations sensibles avant l’incorporation. La commande suivante prend un brouillon Markdown Archify et produit une page autonome.

```sh
node scripts/archify.mjs finalize explainer page.archify.md page.html --json --no-update-notice
```

## Provenance

Le générateur utilise [Archify 3.3.5](https://github.com/tt-a1i/archify/tree/694919b8b402137380e97b4f65f0f9ae244cf622/archify) sans modifier ses gabarits. Le projet est distribué sous licence Apache-2.0 avec les exceptions documentées dans `LICENSE`, `LICENSE-MIT`, `NOTICE` et `THIRD_PARTY_NOTICES.md` de l’installation. Conserver les avis intégrés dans les livrables. Ce skill est une intégration indépendante.
