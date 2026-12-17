#!/usr/bin/env node
import { readFileSync, mkdirSync, renameSync, writeFileSync, unlinkSync } from 'node:fs';
import { randomUUID } from 'node:crypto';
import { dirname, join, resolve, extname } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { parseArgs } from 'node:util';
import { moteur, version } from './archify.mjs';
import { composer } from './rapport.mjs';
import { exiger } from './validation.mjs';

export async function generer(rapport) {
  const document = composer(rapport);
  const racine = moteur();
  const charger = nom => import(pathToFileURL(join(racine, 'explainer', nom + '.mjs')).href);
  const { prepareExplainer } = await charger('prepare');
  const { renderExplainer } = await charger('render');
  const { checkExplainerHtml } = await charger('check');
  // Aucune pièce locale n'est résolue depuis le répertoire de l'enquête.
  const bundle = await prepareExplainer(JSON.stringify(document), {
    inputPath: join(racine, 'rapport.explainer.json'), writingMode: 'off', quality: 'standard',
  });
  const html = renderExplainer(bundle.document, { ...bundle, preparedBundle: bundle });
  const controle = checkExplainerHtml(html, { completeNative: true });
  if (!controle.ok) throw Object.assign(new Error('Contrôle du HTML en échec'), { diagnostics: controle.diagnostics });
  return { html, document };
}

function publier(path, texte) {
  mkdirSync(dirname(path), { recursive: true });
  const tmp = join(dirname(path), '.rapport-' + randomUUID());
  try {
    writeFileSync(tmp, texte, { flag: 'wx', mode: 0o600 });
    renameSync(tmp, path);
  } finally {
    try { unlinkSync(tmp); } catch (e) { if (e.code !== 'ENOENT') throw e; }
  }
}

function json(path) {
  const contenu = readFileSync(path === '-' ? 0 : path, 'utf8').replace(/^\uFEFF/, '');
  try { return JSON.parse(contenu); }
  catch { throw new Error('JSON invalide — ' + path); }
}

async function main() {
  const { values, positionals } = parseArgs({
    options: {
      sortie: { type: 'string', short: 'o' }, verifier: { type: 'boolean' },
      visuels: { type: 'string' }, style: { type: 'string' },
    }, allowPositionals: true,
  });
  exiger(positionals.length === 1 && Boolean(values.sortie) !== Boolean(values.verifier),
    'node scripts/generer.mjs <rapport.json|-> [-o rapport.html | --verifier] [--visuels tableaux.json] [--style clean|product|editorial|swiss]');
  const rapport = json(positionals[0]);
  if (values.visuels) {
    const extras = json(values.visuels);
    exiger(Array.isArray(extras), '--visuels attend un tableau JSON');
    rapport.visuels = [...(rapport.visuels || []), ...extras];
  }
  if (values.style) rapport.style = values.style;
  const sortie = values.sortie && resolve(values.sortie);
  if (sortie) {
    exiger(extname(sortie).toLowerCase() === '.html', 'Sortie .html attendue');
    for (const input of [positionals[0], values.visuels].filter(Boolean)) {
      exiger(resolve(input).toLowerCase() !== sortie.toLowerCase(), 'La sortie écraserait une entrée');
    }
  }
  const { html, document } = await generer(rapport);
  if (sortie) publier(sortie, html);
  const blocs = document.panels.flatMap(p => p.blocks);
  const compter = type => blocs.filter(x => x.type === type).length;
  console.log(JSON.stringify({ ok: true, archify: version, sortie: sortie || null, statut: rapport.rapport.statut,
    panneaux: document.panels.length, graphiques: compter('chart'), diagrammes: compter('diagram'),
    sources: document.sources.length, octets: Buffer.byteLength(html) }));
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  main().catch(e => {
    const diagnostics = e.archifyDiagnostics || e.diagnostics;
    console.error(JSON.stringify({ ok: false, erreur: e.message,
      details: diagnostics?.slice(0, 5).map(d => ({ code: d.code, raison: d.message, champ: d.subject?.path })) }));
    process.exitCode = 1;
  });
}
