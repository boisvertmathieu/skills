import test from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { composer } from '../scripts/rapport.mjs';
import { generer } from '../scripts/generer.mjs';

const exemple = new URL('../examples/incident.json', import.meta.url);
const lire = (path = exemple) => JSON.parse(readFileSync(path, 'utf8'));
const blocs = r => composer(r).panels.flatMap(p => p.blocks);
const graphiques = doc => doc.panels.flatMap(p => p.blocks).filter(b => b.type === 'chart');

test('les volumes déterminent le taux, les lacunes interrompent le tracé', () => {
  const r = lire();
  const v = r.visuels[0];
  r.visuels = [v];
  v.points = [[1, 200], [6, 100], [0, 0], [12, 150], [1, 200], [0, 50]]
    .map(([a, b], i) => [v.points[i][0], a, b]).reverse();
  const doc = composer(r);
  assert.equal(graphiques(doc).length, 2);
  assert.equal(new Set(graphiques(doc).map(g => g.text.split('\n')[2])).size, 1);
  const faits = doc.panels.flatMap(p => p.blocks).flatMap(b => b.entries || []);
  assert.match(faits.find(e => e.key === 'Taux pondéré').value, /^2,86 % .*20 erreurs sur 700/);
  assert.match(faits.find(e => e.key === 'Pic').value, /^8 % .*09:15/);
  assert.ok(blocs(r).some(b => b.level === 'warning' && b.text.includes('Sans trafic')));
  v.points.splice(3, 1);
  assert.equal(graphiques(composer(r)).length, 2);
  assert.ok(blocs(r).some(b => b.level === 'warning' && b.text.includes('manquante')));
  v.points = [[v.points[0][0], 0, 0]];
  assert.equal(graphiques(composer(r)).length, 0);
  assert.ok(!JSON.stringify(composer(r)).includes('NaN'));
});

test('chronologie triée par instant, liens de navigation valides et sources conservées', () => {
  const r = lire();
  r.chronologie.reverse();
  r.chronologie[0].heure = '2026-11-27T14:45:00Z';
  const panel = composer(r).panels.find(p => p.blocks.some(b => b.diagramType === 'timeline'));
  const [steps, diagram] = panel.blocks;
  assert.equal(diagram.spec.meta.evidence, 'illustrative');
  assert.equal(diagram.spec.events[0].kind, 'change');
  assert.equal(diagram.spec.events.at(-1).kind, 'recovery');
  assert.deepEqual(steps.items.map(s => s.target.node), diagram.spec.events.map(e => e.id));
  assert.ok(steps.items.every(s => s.target.diagram === diagram.id && s.detail.includes('source:src-')));
});

test('le classement par taux garde le volume et distingue les groupes sans trafic', () => {
  const r = lire();
  const v = r.visuels[1];
  r.visuels = [v];
  v.lignes.push({ element: 'Inactif', valeur: 0, total: 0 });
  const tab = blocs(r).find(b => b.labelColumn === 'Canal');
  assert.deepEqual(tab.rows.map(l => l.label), ['Mobile', 'Partenaires', 'Web', 'Inactif']);
  assert.deepEqual(tab.rows.map(l => l.cells.at(-1).text), ['6,5 %', '2,5 %', '0,75 %', 'Sans trafic']);
  assert.ok(!graphiques(composer(r))[0].text.includes('Inactif'));
});

test('les données invalides ne deviennent pas des observations', () => {
  const cas = [
    [r => { r.visuels[0].points[0][1] = 1001; }, /dépasse/],
    [r => { r.visuels[0].points[0][2] = -1; }, /hors limites/],
    [r => { r.visuels[0].points[0][0] = '2026-11-27T14:05:00Z'; }, /double/],
    [r => { r.visuels[0].points[0][0] = '2026-11-27T14:01:00Z'; }, /alignées/],
    [r => { r.visuels[0].points[0][0] = '2026-11-27T14:00:00'; }, /ISO/],
    [r => { r.visuels[0].points[0][0] = '2026-02-30T14:00:00Z'; }, /ISO/],
    [r => { r.visuels[0].points[0][0] = '2026-11-27T12:00:00Z'; }, /hors de la fenêtre/],
    [r => { r.visuels[1].lignes[0].valeur = 8000; }, /dépasse/],
    [r => { r.visuels[1].lignes[1].element = 'Mobile'; }, /Doublon/],
    [r => { r.rapport.statut = 'final'; }, /humaine/],
    [r => { r.visuels[0].source = 'S40'; }, /Source inconnue/],
    [r => { r.causeRacine.constatsAppui.push('C40'); }, /Constat inconnu/],
    [r => { r.portee.sources[0].lien = 'javascript:alert(1)'; }, /HTTP/],
    [r => { r.constats[0].preuves[0].valeur = 'Bearer faux-secret'; }, /masquer/],
    [r => { r.plan = ['constats']; }, /limites/],
    [r => { r.visuels[0].intervale = 10; }, /champ inconnu/],
  ];
  for (const [modifier, diagnostic] of cas) {
    const r = lire();
    modifier(r);
    assert.throws(() => composer(r), diagnostic);
  }
});

test('rendu autonome avec les deux lecteurs natifs et les deux graphiques', async () => {
  const { html, document } = await generer(lire());
  assert.equal(graphiques(document).length, 2);
  assert.equal(document.panels.flatMap(p => p.blocks).filter(b => b.type === 'diagram').length, 2);
  assert.match(html, /data-archify-artifact="explainer"/);
  assert.doesNotMatch(html, /<script\s+src=|<link\s+rel="stylesheet"\s+href="http/i);
  assert.ok(!html.includes(process.cwd()));
});

test('une courbe à plusieurs séries exige des axes temporels identiques et réguliers', () => {
  const r = lire();
  const g = { unite: 'ms', series: ['p50', 'p95'].map((nom, i) => ({
    nom, points: r.visuels[0].points.slice(0, 4).map(([t], j) => [t, (i + 1) * (j + 1)]),
  })) };
  r.visuels = [{ type: 'serie', titre: 'Latence', source: 'S1', graphique: g }];
  assert.equal(graphiques(composer(r)).length, 1);
  g.series[1].points.pop();
  assert.throws(() => composer(r), /Aligner/);
  g.series[0].points.splice(1, 1);
  assert.throws(() => composer(r), /irrégulière/);
});

test('le moteur bloque un diagramme incohérent', async () => {
  const r = lire();
  r.visuels[2].spec.messages[0].to = 'absent';
  await assert.rejects(generer(r), e => e.archifyDiagnostics?.some(d => d.subject?.path?.includes('spec')));
});

test('parts, classement, graphique libre et texte non exécutable', async () => {
  const r = lire();
  delete r.chronologie;
  const v = r.visuels[1];
  v.lignes.forEach(l => delete l.total);
  r.visuels = [{ ...v, mode: 'part' }, { ...v, mode: 'nombre' },
    { type: 'archify', titre: 'Volume', source: 'S1', mermaid: 'xychart-beta\n x-axis ["A", "B"]\n bar [2, 1]' }];
  r.constats[0].description = '<script>alert(1)</script> **texte** [lien](javascript:abc)';
  const { html, document } = await generer(r);
  assert.equal(graphiques(document).length, 3);
  assert.ok(!html.includes('<script>alert(1)</script>'));
  assert.ok(!html.includes('href="javascript:abc"'));
});

test('interface stdin, vues séparées et conservation du dernier HTML valide', () => {
  const dir = mkdtempSync(join(tmpdir(), 'rapport-test-'));
  try {
    const sortie = join(dir, 'fichier avec espaces.html');
    const vues = join(dir, 'vues.json');
    const r = lire();
    delete r.chronologie;
    writeFileSync(vues, JSON.stringify(r.visuels.slice(0, 2)));
    delete r.visuels;
    const run = () => spawnSync(process.execPath, [fileURLToPath(new URL('../scripts/generer.mjs', import.meta.url)),
      '-', '--visuels', vues, '--style', 'swiss', '-o', sortie],
    { input: JSON.stringify(r), encoding: 'utf8', cwd: dir, windowsHide: true });
    const ok = run();
    assert.equal(ok.status, 0, ok.stderr);
    assert.equal(JSON.parse(ok.stdout).graphiques, 2);
    const avant = readFileSync(sortie, 'utf8');
    assert.match(avant, /data-style="swiss"/);
    r.rapport.statut = 'final';
    const ko = run();
    assert.notEqual(ko.status, 0);
    assert.equal(JSON.parse(ko.stderr).ok, false);
    assert.equal(readFileSync(sortie, 'utf8'), avant);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

for (const nom of ['incident', 'capacite']) {
  const url = new URL('../../rapport-observation-pdf/examples/exemple-' + nom + '.json', import.meta.url);
  test('format commun du dépôt — ' + nom, { skip: !existsSync(url) }, async () => {
    const source = lire(url);
    const { document } = await generer(source);
    assert.equal(document.sources.length, source.portee.sources.length);
    assert.equal(graphiques(document).length, nom === 'incident' ? 2 : 1);
    for (const c of source.constats) assert.ok(document.panels.some(p => p.title.includes(c.titre)));
  });
}
