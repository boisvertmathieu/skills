#!/usr/bin/env node
// La seule opération réseau du générateur est l'installation explicite du moteur.
import { execFileSync, spawnSync } from 'node:child_process';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, renameSync, rmSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const revision = '694919b8b402137380e97b4f65f0f9ae244cf622';
const depot = 'https://github.com/tt-a1i/archify.git';
const cache = resolve(process.env.ARCHIFY_CACHE || join(homedir(), '.cache', 'rapport-incident-visuel'), revision);
const dossier = resolve(process.env.ARCHIFY_HOME || join(cache, 'archify'));
export const version = '3.3.5';

export function moteur(racine = dossier) {
  if (!existsSync(join(racine, 'bin/archify.mjs'))) {
    throw new Error('Moteur absent. Exécuter node scripts/archify.mjs installer ou définir ARCHIFY_HOME.');
  }
  const paquet = JSON.parse(readFileSync(join(racine, 'package.json'), 'utf8'));
  if (paquet.name !== 'archify' || paquet.version !== version) {
    throw new Error('Version d’Archify attendue ' + version);
  }
  return racine;
}

function installer() {
  if (process.env.ARCHIFY_HOME || existsSync(cache)) return moteur();
  mkdirSync(dirname(cache), { recursive: true });
  const tmp = mkdtempSync(cache + '-');
  try {
    const git = (...args) => execFileSync('git', args, {
      cwd: tmp, encoding: 'utf8', windowsHide: true, stdio: ['ignore', 'pipe', 'inherit'],
    }).trim();
    git('init', '--quiet');
    git('remote', 'add', 'origin', depot);
    git('sparse-checkout', 'set', '--cone', 'archify');
    git('fetch', '--quiet', '--depth=1', '--filter=blob:none', 'origin', revision);
    if (git('rev-parse', 'FETCH_HEAD') !== revision) throw new Error('Révision Archify inattendue.');
    git('checkout', '--quiet', '--detach', revision);
    moteur(join(tmp, 'archify'));
    renameSync(tmp, cache);
    return moteur();
  } finally {
    rmSync(tmp, { recursive: true, force: true });
  }
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  try {
    const args = process.argv.slice(2);
    if (args[0] === 'installer' || args[0] === 'chemin') {
      console.log(args[0] === 'installer' ? installer() : moteur());
    } else {
      const result = spawnSync(process.execPath, [join(moteur(), 'bin/archify.mjs'), ...args],
        { stdio: 'inherit', windowsHide: true });
      if (result.error) throw result.error;
      process.exitCode = result.status ?? 1;
    }
  } catch (e) {
    console.error(e.message);
    process.exitCode = 1;
  }
}
