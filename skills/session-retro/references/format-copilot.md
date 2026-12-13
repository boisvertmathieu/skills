# Format des sessions Copilot CLI : ce qui est lu, et ce qui reste à valider

Le format sur disque de Copilot CLI n'est pas documenté. `scripts/copilot_format.py` est le **seul** module qui le lit. Il le traduit en faits normalisés (`scripts/modele.py`), que le reste du code utilise. Si le format change, seul ce module est à modifier.

## Sources de l'observation

Copilot CLI **1.0.124**, paquet npm `@github/copilot` :
- `copilot help sessions` : disposition de `~/.copilot/session-state/<id>/` (`events.jsonl`, `workspace.yaml`, `plan.md`, `session.db`, `checkpoints/`, `files/`) et rôle de `session-store.db` (index de recherche) ;
- `copilot-sdk/generated/session-events.d.ts` : types des événements (enveloppe et champs `data`) ;
- définition SQL de `session-store.db` contenue dans le runtime : table `sessions(id, cwd, repository, host_type, branch, summary, created_at, updated_at)`, plus `turns`, `checkpoints`, `session_files`, `session_refs`… ;
- `copilot --help` et `copilot help permissions` : options de `copilot -p` et règles de permission.

Aucun échantillon réel n'a été observé : tout ce qui suit est **À VALIDER**.

## Ce qui est lu

| Source | Lecture |
|---|---|
| `session-state/<id>/events.jsonl` | ligne par ligne ; les lignes illisibles sont comptées et ignorées ; les événements `ephemeral` ou `checkpoint` sont ignorés |
| `session-store.db` | en lecture seule (`mode=ro`) : `sessions.id`, `created_at` et `updated_at` seulement, jamais les colonnes de texte |
| `mcp-config.json` | noms des serveurs MCP, pour les désactiver pendant l'analyse |
| `agents/<nom>.agent.md`, `<cwd>/…/.github/agents/<nom>.agent.md` (ou `.claude/agents/`) | vérification d'existence en remontant jusqu'à `.git` pour estimer l'origine, sans lecture du contenu |

Fichiers non lus : `workspace.yaml`, `plan.md`, `session.db`, `checkpoints/`, `files/`, et les colonnes de texte de `session-store.db`.

## Enveloppe d'un événement (supposée)

```json
{"type": "skill.invoked", "data": {}, "id": "<uuid>", "timestamp": "2026-11-02T09:14:16.000Z",
 "parentId": "<uuid>|null", "agentId": "<instance de sous-agent, absent pour l'agent principal>",
 "ephemeral": false, "checkpoint": false}
```

## Correspondance événements → faits

| Événement | Champs lus | Fait normalisé |
|---|---|---|
| `session.start` | `startTime`, `selectedModel`, `context.cwd` | `debut` |
| `session.shutdown` | `shutdownType` (`routine` / `error`) | `fin` |
| `user.message` | `content` (chaîne ou blocs texte) si extraits activés, `isAutopilotContinuation` | `message_utilisateur` |
| `assistant.message` | `content` (chaîne ou blocs texte, et `toolRequests` pour filtrer les tours sans texte) ; texte conservé uniquement si extraits activés | `message_assistant` |
| `skill.invoked` | `name` (ou `skillName`), `source`, `trigger`, `pluginName` ; `path` sert uniquement à la comparaison et `content` à calculer une empreinte temporaire de la version chargée | `skill` |
| `subagent.started` | `agentName` (ou `agentType`, `name`), `toolCallId` (ou `agentId`/`subagentRunId`), `agentId`/`subagentRunId` d'instance | `agent_debut` |
| `subagent.completed` / `subagent.failed` | `agentName` (ou `agentType`, `name`), `toolCallId` (ou `agentId`/`subagentRunId`), `durationMs`, `totalTokens` (ou `usage` / `promptTokens`+`completionTokens` / `prompt_tokens`+`completion_tokens`), `totalToolCalls`, `cancelled`, `error` (chaîne ou objet `{message, code}`) | `agent_fin` |
| `subagent.selected` / `subagent.deselected` | `agentName` (ou `agentType`, `name`) | `agent_selection` / `agent_deselection` |
| `tool.execution_start` | `toolCallId`, `toolName`, `agentId`/`subagentRunId` ou `parentToolCallId` | `outil` à l'instant du lancement ; résultat indéterminé jusqu'à la fin |
| `tool.execution_complete` / `tool.execution_end` | `toolCallId`, `toolName`, `success` (ou `isError` / `result.isError` / `status`, ou `false` si `error` non vide, sinon indéterminé), `error` (`message`/`code` ou chaîne ; sinon `result.content` / `result.detailedContent` uniquement si `success` vaut `false`), `agentId`/`subagentRunId` ou `parentToolCallId` | complète l'appel en place, y compris l'agent et le nom si absents ; crée un `outil` si le lancement manque |
| `permission.completed` | `result.kind` / `result.decision` / `result` chaîne / `kind` / `decision` (`approved*`/`allow*` vs `denied*`/`deny*`/`reject*`) | `permission` |
| `abort` | `reason` | `interruption` ; seule la valeur `user_initiated` produit le signal `interruptions_utilisateur` (à confirmer) |
| `session.error` | `message` (ou `error`, repli `errorType`) | `erreur` |
| `assistant.usage` | `inputTokens`/`outputTokens`, `input_tokens`/`output_tokens`, `promptTokens`/`completionTokens`, `prompt_tokens`/`completion_tokens`, `totalTokens`/`total_tokens`, ou objet `usage` imbriqué | `usage` |
| `session.compaction_complete` | — | `compaction` |

Correspondances d'énumérations :
- `skill.invoked.source` : `project` et `inherited` donnent `projet` ; `personal-copilot`, `personal-agents` et `custom` donnent `personnel` ; `plugin` donne `plugin` ; `builtin` et `sdk` donnent `integre` ; `remote` donne `distant`.
- `skill.invoked.trigger` : `user-invoked` donne `utilisateur`, `agent-invoked` donne `agent`, `context-load` donne `contexte`.

## Heuristiques à confirmer

- **Instance de sous-agent.** L'égalité `agentId` / `toolCallId` est prioritaire. Sinon, le script ne déduit une association que s'il reste un seul appel ouvert sans instance connue. Les faits ambigus sont comptés dans `faits_sans_agent_identifie`, pas imputés à un agent arbitraire. Erreurs et interruptions restent dans le contexte qui les a produites. Une fin manquante, une annulation et un échec explicite sont distingués.
- **Fenêtre d'un skill.** Avec extraits, la demande humaine précédente fournit le contexte du déclenchement sans être comptée comme réaction. De `skill.invoked` au premier des événements suivants : skill suivant dans le même contexte, changement ou fin de cet agent, prochain message humain (inclus), fin du journal. L'agent et son skill peuvent partager des événements : ne pas sommer leurs compteurs pour reconstituer la session. Une réaction après plusieurs fins de sous-agents n'est pas affectée à chacun.
- **Indices.** Les alias `o1`, `o2`… indiquent le même nom d'outil, pas forcément la même commande. Une reprise réussie désigne un succès après un échec du même outil, dans la même invocation et sans autre appel intermédiaire. Les rangs de lancement et de fin dans le journal évitent de compter comme reprise un appel lancé avant que l'échec soit connu. Les indices de cause sont des correspondances lexicales sur les erreurs ; leur absence n'exclut pas la cause. Aucun de ces indices n'est exporté en OTLP.
- **Session terminée.** Le dernier événement durable doit être un `session.shutdown`, ou la session doit être inactive depuis `SESSION_RETRO_IDLE_HOURS`. Une nouvelle activité, même non traduite en fait, invalide la fermeture précédente. La fermeture clôt les fenêtres d'attribution. Une session reprise après analyse n'est pas réanalysée automatiquement.
- **Tokens d'analyse.** Ils sont lus dans le fichier `--usage-output-file` : totaux de premier niveau s'ils existent, sinon la plus grande somme parmi les ventilations (par modèle, par agent). À défaut, le budget repose sur une estimation (3,5 caractères par token).
- **Noms intégrés.** Agents `explore`, `task`, `general-purpose`, `code-review` et `rubber-duck` ; skills `customize-cloud-agent`, `discover-resources`, `github-pr-media` et `pr-stack`.

## Options de l'appel d'analyse

`copilot -p <prompt> --silent --no-color --stream off --session-id <uuid> -C <dossier vide> --no-custom-instructions --no-ask-user --disable-builtin-mcps --disallow-temp-dir --sync-session=off --usage-output-file <fichier> --model fusion --fusion-tier high --disable-mcp-server <nom>… --excluded-tools=<outil>… --deny-tool=shell --deny-tool=write --deny-tool=read --deny-tool=url --deny-tool=memory`

À confirmer : `--fusion-tier` (présente dans le code, absente de l'aide ; `llm.py` bascule automatiquement sur `--effort` si `--fusion-tier` est refusé au parsing CLI), la forme répétée `--excluded-tools=<outil>`, l'absence d'outil effective en mode `-p`, et la lecture du prompt passé en argument (limite de 128 Kio par argument sous Linux ; le script refuse au-delà de 120 000 octets).

## Valider sur un poste

1. Créez une session jetable dans un dossier vide. Appelez-y un skill, utilisez un agent personnalisé, faites échouer une commande, puis quittez.
2. Comparez son `events.jsonl` au tableau ci-dessus.
3. Lancez `python3 scripts/session_retro.py --digest <id>` : les cibles et les compteurs doivent correspondre à ce qui s'est passé.
4. Le script suivant résume la **forme** de vos sessions réelles (types d'événements, chemins de clés, types de valeurs), sans aucune valeur :

```bash
python3 - <<'EOF'
import json, collections, pathlib
def forme(v, p=''):
    if isinstance(v, dict):
        for k, x in v.items(): yield from forme(x, f'{p}.{k}')
    elif isinstance(v, list):
        for x in v[:3]: yield from forme(x, p + '[]')
    else:
        yield f'{p}:{type(v).__name__}'
types, cles = collections.Counter(), collections.defaultdict(set)
for f in pathlib.Path.home().glob('.copilot/session-state/*/events.jsonl'):
    for ligne in f.open(encoding='utf-8', errors='replace'):
        try: e = json.loads(ligne)
        except ValueError: types['<illisible>'] += 1; continue
        types[e.get('type', '?')] += 1
        cles[e.get('type', '?')].update(forme(e))
for t, n in types.most_common():
    print(f'{n:7d} {t}')
    for k in sorted(cles[t]): print('          ', k)
EOF
```

5. `sqlite3 ~/.copilot/session-store.db .schema` : vérifiez la table `sessions`.
6. `SESSION_RETRO_EXCERPTS=0 python3 scripts/session_retro.py --dry-run --max-sessions 1` : vérifiez que l'appel au modèle réussit et que la charge affichée est plausible. Cette simulation appelle Copilot mais n'envoie pas de logs OTLP.
