import { readFileSync } from 'node:fs';

const schema = JSON.parse(readFileSync(new URL('../references/schema-rapport.json', import.meta.url), 'utf8'));

export function exiger(test, message) {
  if (!test) throw new Error(message);
}

// Sous-ensemble utilisé par le schéma local. Les spécifications de diagrammes
// passent ensuite par les validateurs de la version installée d'Archify.
function structure(value, rule, path = '$') {
  const check = (ok, message) => exiger(ok, path + ' — ' + message);
  if (rule.$ref) return structure(value, schema.$defs[rule.$ref.split('/').at(-1)], path);
  if (rule.oneOf) {
    const choice = rule.oneOf.map(r => schema.$defs[r.$ref.split('/').at(-1)])
      .find(r => r.properties.type.const === value?.type);
    check(choice, 'type de visuel inconnu');
    return structure(value, choice, path);
  }
  if (rule.const !== undefined) check(value === rule.const, 'valeur attendue ' + rule.const);
  if (rule.enum) check(rule.enum.includes(value), 'choisir parmi ' + rule.enum.join(', '));
  if (!rule.type) return;
  const type = Array.isArray(value) ? 'array' : typeof value;
  check(value != null && (rule.type === 'integer' ? Number.isSafeInteger(value) : rule.type === type),
    'type attendu ' + rule.type);
  if (type === 'object') {
    for (const key of rule.required || []) check(Object.hasOwn(value, key), 'champ manquant ' + key);
    for (const [key, child] of Object.entries(value)) {
      const known = Object.hasOwn(rule.properties || {}, key);
      check(known || rule.additionalProperties !== false, 'champ inconnu ' + key);
      if (known) structure(child, rule.properties[key], path + '.' + key);
    }
  } else if (type === 'array') {
    check(value.length >= (rule.minItems ?? 0) && value.length <= (rule.maxItems ?? Infinity),
      'nombre d’éléments hors limites');
    value.forEach((item, i) => structure(item, rule.prefixItems?.[i] || rule.items, path + '[' + i + ']'));
  } else if (type === 'number') {
    check(Number.isFinite(value) && value >= (rule.minimum ?? -Infinity) && value <= (rule.maximum ?? Infinity),
      'nombre hors limites');
  } else if (type === 'string') {
    check(value.trim() && [...value].length <= (rule.maxLength ?? Infinity), 'texte vide ou trop long');
    if (rule.pattern) check(new RegExp(rule.pattern).test(value), 'format invalide');
  }
}

export function instant(s) {
  const d = /^(\d{4}-\d\d-\d\d)T(?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d(?:\.\d{1,3})?)?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)$/.exec(s);
  const ms = Date.parse(s);
  exiger(d && Number.isFinite(ms) && new Date(d[1]).toISOString().startsWith(d[1]),
    'Horodatage ISO 8601 invalide ou sans fuseau — ' + s);
  return ms;
}

export function uniques(items, key) {
  const ids = new Set(items.map(x => x[key]));
  exiger(ids.size === items.length, 'Doublon dans ' + key);
  return ids;
}

function inspecter(value, path = '$') {
  if (value && typeof value === 'object') {
    for (const [key, child] of Object.entries(value)) {
      if (key === 'lien') {
        let url;
        try { url = new URL(child); } catch {}
        exiger(url && /^https?:$/.test(url.protocol) && !url.username && !url.password && !/\s/.test(child),
          path + ' — lien HTTP(S) sans identifiants requis');
      }
      inspecter(child, path + '.' + key);
    }
  } else if (typeof value === 'string') {
    const secret = /\bBearer\s+\S+|-----BEGIN [A-Z ]*PRIVATE KEY-----|\beyJ[\w-]+\.[\w-]+\.[\w-]+|(?:password|passwd|api[_-]?key|secret|token|signature|access_token)["']?\s*[:=]\s*["']?[^*\s"']|https?:\/\/[^/\s?#]+@|[\w.+-]+@[\w.-]+\.[a-z]{2,}/i;
    exiger(!secret.test(value), path + ' — secret ou courriel possible, masquer à la source');
  }
}

export function valider(r) {
  inspecter(r);
  structure(r, schema);
  const { rapport, portee, constats, chronologie = [], recommandations = [], sections = [] } = r;
  const { debut, fin, fuseau = 'UTC' } = portee.fenetre;
  const start = instant(debut), end = instant(fin);
  exiger(start < end, 'Fenêtre d’analyse inversée ou vide');
  instant(rapport.genereLe);
  exiger(rapport.statut !== 'final' || rapport.valideePar, 'Un rapport final exige une validation humaine');
  if (rapport.valideePar) instant(rapport.valideePar.date);
  const sources = uniques(portee.sources, 'id');
  const ids = uniques(constats, 'id');
  uniques(recommandations, 'id');
  uniques(sections, 'id');
  for (const id of [...(r.causeRacine?.constatsAppui || []), ...recommandations.flatMap(x => x.constatsLies || [])]) {
    exiger(ids.has(id), 'Constat inconnu — ' + id);
  }
  for (const c of constats) exiger(c.preuves.some(p => p.source), c.id + ' — preuve avec source requise');
  for (const x of [...chronologie, ...constats.flatMap(c => c.preuves), ...sections.flatMap(s => s.blocs), ...(r.visuels || [])]) {
    if (x.source) exiger(sources.has(x.source), 'Source inconnue — ' + x.source);
    if (x.heure) instant(x.heure);
  }
  const format = options => new Intl.DateTimeFormat('fr-CA', { timeZone: fuseau, ...options });
  const date = format({ year: 'numeric', month: '2-digit', day: '2-digit' });
  const heure = format({ hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23', timeZoneName: 'shortOffset' });
  function horloge(ms) {
    const parts = Object.fromEntries(heure.formatToParts(ms).map(p => [p.type, p.value]));
    return [parts.hour, parts.minute, parts.second].join(':') + ' ' + parts.timeZoneName;
  }
  return { start, end, fuseau, jour: ms => date.format(ms), horloge,
    dateHeure: ms => date.format(ms) + ' ' + horloge(ms) };
}
