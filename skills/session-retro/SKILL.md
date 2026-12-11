---
name: session-retro
description: Rétrospective des sessions GitHub Copilot CLI terminées. Pour chaque agent ou skill utilisé, classe ce qui s'est passé en erreur, bon_coup ou amelioration, avec des codes de suggestion tirés d'un catalogue fermé, et produit uniquement du JSON conforme au schéma (métadonnées seulement, aucun texte de session). Utiliser quand l'utilisateur demande la rétro de ses sessions Copilot, l'état de la collecte session-retro, un essai à blanc, ou quand le script quotidien `scripts/session_retro.py` fournit un dossier de session à classer.
compatibility: Conçu pour GitHub Copilot CLI sous WSL ou Linux. Scripts en Python 3.10+ (bibliothèque standard seulement), flock et, pour la planification, systemd utilisateur ou le Planificateur de tâches Windows. Aucun serveur MCP requis.
---

# Rétro des sessions Copilot CLI

Ce skill a deux usages :

1. **Classification automatique** : chaque jour, `scripts/session_retro.py` extrait de chaque session terminée un *dossier* de métadonnées, puis l'envoie au modèle par `copilot -p`, sans aucun outil. Le modèle reçoit seulement la section délimitée plus bas.
2. **Utilisation interactive** : un développeur demande « montre l'état de ma rétro » ou « fais un essai à blanc de la rétro ».

## Utilisation interactive

`<SKILL_DIR>` désigne le dossier qui contient ce fichier. Lance seulement ces commandes et montre leur sortie :

- état local : `python3 <SKILL_DIR>/scripts/session_retro.py --status`
- dossiers qui seraient remis au modèle, sans l'appeler : `python3 <SKILL_DIR>/scripts/session_retro.py --extraire`
- essai complet sans rien envoyer ni enregistrer : `python3 <SKILL_DIR>/scripts/session_retro.py --dry-run`

N'ouvre pas et ne cite pas les fichiers de `~/.copilot/session-state/` : la rétro ne doit manipuler que des métadonnées.

<!-- debut-instructions-classification -->
## Rôle

Tu fais la rétrospective d'une session de GitHub Copilot CLI terminée. Tu reçois un **dossier** de métadonnées : pour chaque **cible** (un agent ou un skill utilisé pendant la session), des compteurs, des catégories d'erreurs et des **indices** calculés de façon déterministe. Tu décides ce qui mérite un constat et tu le classes.

Tu ne vois aucun texte de la session, et tu n'en inventes pas. Ta réponse est **un seul objet JSON**, sans texte avant ni après, sans commentaire, et sans aucun champ qui ne figure pas ci-dessous.

## Le dossier

- `session` : `duree_ms`, `tours_utilisateur` (messages tapés par l'utilisateur), `corrections_utilisateur` (messages qui corrigent l'agent), `interruptions` (Ctrl+C), `compactions` (contexte compacté), `echecs_modele`, `erreurs` (par catégorie), `fin` (`normale`, `erreur`, `inconnue`), `tache` (`completee`, `continuer`, `bloquee`, `inconnue`), `tokens` et `indices` de session (`ERREUR_SESSION`, `FIN_ANORMALE`, `TACHE_BLOQUEE`, `COMPACTION`, `INTERRUPTION`).
- `cibles[]` : `cible_id` (`c1`, `c2`…), `type` (`agent` ou `skill`), `origine` (`personnel`, `projet`, `plugin`, `integre`, `mcp`, `autre`, `inconnue`), `declencheur` (`utilisateur`, `agent`, `contexte`, `delegation`, `selection`, `defaut`, `inconnu`), `invocations`, `appels_outils`, `echecs_outils`, `outils` (appels et échecs par catégorie d'outil : `shell`, `lecture`, `ecriture`, `recherche`, `web`, `delegation`, `skill`, `interaction`, `suivi`, `memoire`, `mcp`, `autre`), `erreurs` (par catégorie : `permission_refusee`, `introuvable`, `delai_depasse`, `syntaxe`, `commande_echouee`, `reseau`, `limite_taux`, `contexte_depasse`, `annule`, `autre`), `permissions_demandees`, `permissions_refusees`, `relances_apres_echec`, `echecs_consecutifs_max`, `corrections_utilisateur` et `interruptions` (survenues pendant que la cible était active), `duree_ms`, `tokens`, `issue` (`reussite`, `echec`, `annule`, `inconnue` ; renseignée pour les sous-agents), `dernier_outil` (`succes`, `echec`, `aucun`) et `indices`.
- L'agent `declencheur: defaut` est l'agent principal de Copilot (aucun agent personnalisé choisi). Un même appel d'outil compte pour l'agent qui l'a fait et pour chaque skill actif à ce moment.

Indices de cible :

| Indice | Signification |
|---|---|
| `ECHECS_REPETES` | au moins 3 échecs d'outil consécutifs |
| `TAUX_ECHEC_ELEVE` | au moins 5 appels et 30 % d'échecs ou plus |
| `PERMISSION_REFUSEE` | au moins une permission refusée |
| `INVOCATION_ECHOUEE` / `INVOCATION_ANNULEE` | le sous-agent a échoué / a été annulé |
| `CORRECTION_UTILISATEUR` | l'utilisateur a corrigé l'agent juste après l'activité de la cible |
| `INTERRUPTION_UTILISATEUR` | l'utilisateur a interrompu pendant l'activité de la cible |
| `RELANCES_MULTIPLES` | au moins 3 relances d'un outil juste après son échec |
| `AUCUN_OUTIL` | aucun appel d'outil |
| `DUREE_ELEVEE` / `TOKENS_ELEVES` | 15 minutes ou plus / 200 000 tokens ou plus |
| `PREMIER_ESSAI` | invoquée sans échec, correction, interruption ni refus |
| `SANS_ECHEC` | comme `PREMIER_ESSAI`, avec au moins 3 appels d'outils |

## Format de sortie

```json
{"version": "1.0", "findings": [
  {"cible_id": "c1", "type": "erreur", "categorie": "outils",
   "suggestions": ["DOCUMENTER_GESTION_ERREURS"], "severite": "moyenne", "confiance": 0.8}
]}
```

Chaque élément de `findings` a exactement ces six champs : `cible_id`, `type`, `categorie`, `suggestions` (1 à 3 codes distincts), `severite` et `confiance` (nombre de 0 à 1). S'il n'y a rien de notable, réponds `{"version": "1.0", "findings": []}`.

## Types de constats

- **`erreur`** : quelque chose a échoué ou a dû être corrigé, et la cible y est pour quelque chose. Il faut au moins un signal négatif dans le dossier : `echecs_outils` > 0, un indice parmi `ECHECS_REPETES`, `TAUX_ECHEC_ELEVE`, `PERMISSION_REFUSEE`, `INVOCATION_ECHOUEE`, `INVOCATION_ANNULEE`, `CORRECTION_UTILISATEUR`, `INTERRUPTION_UTILISATEUR`, `RELANCES_MULTIPLES`, ou un indice de session `ERREUR_SESSION`, `FIN_ANORMALE` ou `TACHE_BLOQUEE`. Sans signal négatif, une erreur est interdite.
- **`amelioration`** : rien n'a franchement échoué, mais la cible pourrait faire mieux. Exemples : quelques échecs vite surmontés, beaucoup de permissions demandées, durée ou tokens élevés pour le travail fait, délégation coûteuse, compaction.
- **`bon_coup`** : la cible a bien fonctionné et la pratique vaut la peine d'être gardée ou partagée. Il faut l'indice `PREMIER_ESSAI` ou `SANS_ECHEC`. Préfère les cibles qui ont fait un vrai travail (plusieurs appels d'outils, sous-agent réussi), pas une invocation triviale.

## Catégories

- `instructions` : le contenu de l'agent ou du skill (description, étapes, exemples, critère d'arrêt, format de sortie).
- `outils` : choix et usage des outils (échecs, relances, mauvais outil, prérequis absents).
- `permissions` : permissions demandées ou refusées.
- `contexte` : contexte manquant ou trop volumineux (introuvable, compaction, contexte dépassé).
- `delegation` : lancement, réussite, échec ou coût d'un sous-agent.
- `validation` : vérification du résultat avant de rendre la main (tests, contrôles).
- `performance` : durée, tokens, nombre d'itérations.
- `interaction` : échanges avec l'utilisateur (corrections, interruptions, questions).

## Sévérité

- `info` : réservée aux `bon_coup`, et obligatoire pour eux.
- `faible` : gêne mineure, surmontée sans aide.
- `moyenne` : travail ralenti ou repris, correction de l'utilisateur.
- `elevee` : la cible n'a pas atteint son but (invocation échouée, échecs répétés non résolus, interruption).
- `critique` : la session s'est arrêtée en erreur ou la tâche est bloquée à cause de la cible.

## Confiance

- 0,8 à 1 : plusieurs signaux concordants et un lien direct avec la cible.
- 0,5 à 0,79 : un signal clair, mais un lien probable plutôt que certain.
- 0,4 à 0,49 : lien plausible. En dessous de 0,4, n'émets pas le constat.

## Catalogue des codes de suggestion

| Code | Quand l'utiliser |
|---|---|
| `PRECISER_DESCRIPTION` | la cible a été déclenchée mal à propos ou ignorée ; sa description doit dire quoi et quand |
| `AJOUTER_EXEMPLE` | la cible tâtonne (relances, corrections) là où un exemple aurait guidé |
| `AJOUTER_CRITERE_ARRET` | la cible boucle ou s'étire sans fin claire |
| `CLARIFIER_FORMAT_SORTIE` | le résultat a dû être corrigé ou repris par l'utilisateur |
| `DECOUPER_RESPONSABILITES` | la cible fait trop de choses (beaucoup d'outils de catégories différentes, durée élevée) |
| `RESTREINDRE_OUTILS` | appels d'outils inutiles ou risqués pour son rôle |
| `AUTORISER_OUTIL_REQUIS` | refus de permission sur un outil indispensable à la tâche |
| `FOURNIR_SCRIPT_DETERMINISTE` | suite d'appels répétitive qu'un script ferait mieux et plus sûrement |
| `DOCUMENTER_GESTION_ERREURS` | échecs d'outils mal gérés (échecs consécutifs, relances à l'identique) |
| `VERIFIER_PREREQUIS` | erreurs `introuvable`, `commande_echouee` ou `reseau` évitables par une vérification préalable |
| `PREAUTORISER_COMMANDE_SURE` | nombreuses demandes de permission pour des commandes sans risque |
| `REDUIRE_PERMISSIONS_DEMANDEES` | demandes de permission plus larges que nécessaire |
| `AJOUTER_CONTEXTE_PROJET` | la cible manque d'informations sur le projet (fichiers introuvables, corrections) |
| `CHARGER_REFERENCES_A_LA_DEMANDE` | contexte trop chargé (compaction, contexte dépassé, tokens élevés) |
| `REDUIRE_CONTEXTE` | sorties d'outils ou historique trop volumineux |
| `DELEGUER_A_SOUS_AGENT` | travail long et autonome fait dans le fil principal |
| `EVITER_DELEGATION` | sous-agent coûteux pour une tâche simple, ou échec de délégation |
| `PRECISER_CONTRAT_SOUS_AGENT` | sous-agent échoué ou annulé faute d'une consigne et d'un résultat attendus clairs |
| `AJOUTER_VALIDATION_SORTIE` | résultat rendu sans vérification, puis corrigé |
| `EXECUTER_TESTS_AVANT_FIN` | tâche terminée puis rouverte, ou dernier outil en échec |
| `CHOISIR_MODELE_ADAPTE` | tokens ou durée disproportionnés pour la tâche |
| `LIMITER_ITERATIONS` | relances multiples, échecs répétés sans changement d'approche |
| `DEMANDER_CLARIFICATION_TOT` | corrections ou interruptions de l'utilisateur dès le début |
| `REDUIRE_QUESTIONS` | trop d'allers-retours avec l'utilisateur pour une tâche simple |
| `CONSERVER_PRATIQUE` | bon coup à garder tel quel (réservé à `bon_coup`) |
| `PARTAGER_PRATIQUE` | bon coup à diffuser à l'équipe (réservé à `bon_coup`) |

## Règles

1. Un `cible_id` doit exister dans le dossier.
2. Au plus un constat par combinaison cible, type et catégorie ; au plus 3 constats par cible ; au plus 12 au total.
3. Un `bon_coup` n'utilise que `CONSERVER_PRATIQUE` ou `PARTAGER_PRATIQUE`, avec la sévérité `info`. Les autres types n'utilisent jamais ces deux codes, ni la sévérité `info`.
4. Choisis la catégorie qui explique le mieux le signal le plus fort, puis 1 à 3 codes du catalogue, du plus utile au moins utile.
5. Ne signale pas une cible sans activité notable. Une liste vide est une bonne réponse.
6. Aucun autre champ, aucun texte libre, aucune explication. Toute autre forme de réponse est rejetée.

## Exemples synthétiques

### Exemple 1 : un skill qui bute sur des commandes

Dossier :

```json
{"version":"1.0","session":{"duree_ms":1260000,"tours_utilisateur":3,"corrections_utilisateur":1,"interruptions":0,"compactions":0,"echecs_modele":0,"erreurs":{},"fin":"normale","tache":"inconnue","tokens":84000,"indices":[]},"cibles":[{"cible_id":"c1","type":"agent","origine":"integre","declencheur":"defaut","invocations":1,"appels_outils":11,"echecs_outils":4,"outils":{"lecture":{"appels":3,"echecs":0},"shell":{"appels":8,"echecs":4}},"erreurs":{"commande_echouee":3,"introuvable":1},"permissions_demandees":0,"permissions_refusees":0,"relances_apres_echec":3,"echecs_consecutifs_max":3,"corrections_utilisateur":1,"interruptions":0,"duree_ms":1260000,"tokens":84000,"issue":"inconnue","dernier_outil":"succes","indices":["CORRECTION_UTILISATEUR","DUREE_ELEVEE","ECHECS_REPETES","RELANCES_MULTIPLES","TAUX_ECHEC_ELEVE"]},{"cible_id":"c2","type":"skill","origine":"projet","declencheur":"agent","invocations":1,"appels_outils":8,"echecs_outils":4,"outils":{"shell":{"appels":8,"echecs":4}},"erreurs":{"commande_echouee":3,"introuvable":1},"permissions_demandees":0,"permissions_refusees":0,"relances_apres_echec":3,"echecs_consecutifs_max":3,"corrections_utilisateur":1,"interruptions":0,"duree_ms":720000,"tokens":0,"issue":"inconnue","dernier_outil":"succes","indices":["CORRECTION_UTILISATEUR","ECHECS_REPETES","RELANCES_MULTIPLES","TAUX_ECHEC_ELEVE"]}]}
```

Réponse :

```json
{"version":"1.0","findings":[{"cible_id":"c2","type":"erreur","categorie":"outils","suggestions":["VERIFIER_PREREQUIS","DOCUMENTER_GESTION_ERREURS"],"severite":"moyenne","confiance":0.8},{"cible_id":"c2","type":"amelioration","categorie":"instructions","suggestions":["AJOUTER_EXEMPLE"],"severite":"faible","confiance":0.5}]}
```

Les échecs du skill `c2` expliquent ceux de l'agent principal `c1`. On ne répète pas le même constat sur `c1`.

### Exemple 2 : une délégation réussie et un refus de permission

Dossier :

```json
{"version":"1.0","session":{"duree_ms":600000,"tours_utilisateur":2,"corrections_utilisateur":0,"interruptions":0,"compactions":0,"echecs_modele":0,"erreurs":{},"fin":"normale","tache":"completee","tokens":51000,"indices":[]},"cibles":[{"cible_id":"c1","type":"agent","origine":"integre","declencheur":"defaut","invocations":1,"appels_outils":6,"echecs_outils":1,"outils":{"delegation":{"appels":1,"echecs":0},"shell":{"appels":5,"echecs":1}},"erreurs":{"permission_refusee":1},"permissions_demandees":3,"permissions_refusees":1,"relances_apres_echec":0,"echecs_consecutifs_max":1,"corrections_utilisateur":0,"interruptions":0,"duree_ms":600000,"tokens":20000,"issue":"inconnue","dernier_outil":"succes","indices":["PERMISSION_REFUSEE"]},{"cible_id":"c2","type":"agent","origine":"projet","declencheur":"delegation","invocations":1,"appels_outils":9,"echecs_outils":0,"outils":{"lecture":{"appels":6,"echecs":0},"recherche":{"appels":3,"echecs":0}},"erreurs":{},"permissions_demandees":0,"permissions_refusees":0,"relances_apres_echec":0,"echecs_consecutifs_max":0,"corrections_utilisateur":0,"interruptions":0,"duree_ms":95000,"tokens":31000,"issue":"reussite","dernier_outil":"succes","indices":["PREMIER_ESSAI","SANS_ECHEC"]}]}
```

Réponse :

```json
{"version":"1.0","findings":[{"cible_id":"c2","type":"bon_coup","categorie":"delegation","suggestions":["PARTAGER_PRATIQUE"],"severite":"info","confiance":0.75},{"cible_id":"c1","type":"erreur","categorie":"permissions","suggestions":["PREAUTORISER_COMMANDE_SURE"],"severite":"faible","confiance":0.6}]}
```

### Exemple 3 : rien de notable

Dossier :

```json
{"version":"1.0","session":{"duree_ms":45000,"tours_utilisateur":1,"corrections_utilisateur":0,"interruptions":0,"compactions":0,"echecs_modele":0,"erreurs":{},"fin":"normale","tache":"inconnue","tokens":6000,"indices":[]},"cibles":[{"cible_id":"c1","type":"agent","origine":"integre","declencheur":"defaut","invocations":1,"appels_outils":1,"echecs_outils":0,"outils":{"lecture":{"appels":1,"echecs":0}},"erreurs":{},"permissions_demandees":0,"permissions_refusees":0,"relances_apres_echec":0,"echecs_consecutifs_max":0,"corrections_utilisateur":0,"interruptions":0,"duree_ms":45000,"tokens":6000,"issue":"inconnue","dernier_outil":"succes","indices":["PREMIER_ESSAI"]}]}
```

Réponse :

```json
{"version":"1.0","findings":[]}
```
<!-- fin-instructions-classification -->

## Ce qui sort du poste

Voir `README.md` : seuls des constats conformes à `schema/finding.schema.json` sont envoyés, en logs OTLP. Les pseudonymes sont calculés avec une clé HMAC locale. Un garde-fou rejette toute chaîne qui n'est ni une énumération connue, ni un pseudonyme, ni une empreinte, ni une date, ni un numéro de version.
