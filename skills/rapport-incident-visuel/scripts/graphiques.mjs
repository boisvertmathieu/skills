import { exiger, instant, uniques } from './validation.mjs';

const fmt = new Intl.NumberFormat('fr-CA', { maximumSignificantDigits: 16 });
const n = x => fmt.format(x);
const pct = (a, b) => {
  if (!b) return 'Sans trafic';
  const taux = 100 * a / b;
  if (taux > 0 && taux < 0.01) return '< 0,01 %';
  if (a < b && taux > 99.99) return '> 99,99 %';
  return n(Number(taux.toFixed(2))) + ' %';
};
const q = s => JSON.stringify(s);
const liste = arr => '[' + arr.join(', ') + ']';
const nombre = x => {
  exiger(Number.isFinite(x), 'Valeur non finie');
  return x.toLocaleString('en-US', { useGrouping: false, maximumSignificantDigits: 15 });
};

function plafond(valeur) {
  if (!valeur) return 1;
  const e = 10 ** Math.floor(Math.log10(valeur));
  return Math.ceil(valeur * 1.08 / e * 2) * e / 2;
}

function verifierComptes(a, b) {
  exiger(a <= b, 'Le nombre touché dépasse le total');
}

export function repartition(v, b) {
  uniques(v.lignes, 'element');
  const taux = v.mode === 'taux';
  const part = v.mode === 'part';
  const somme = v.lignes.reduce((acc, l) => acc + l.valeur, 0);
  exiger(Number.isSafeInteger(somme), 'Somme hors précision');
  const lignes = v.lignes.map(l => {
    exiger(taux === (l.total !== undefined), 'total requis uniquement en mode taux');
    if (taux) verifierComptes(l.valeur, l.total);
    return { ...l, y: taux ? (l.total ? 100 * l.valeur / l.total : null) : l.valeur };
  }).sort((a, b) => (b.y ?? -1) - (a.y ?? -1));
  const blocs = [];
  if (part) {
    exiger(somme > 0 && lignes.length <= 12, 'Une part exige un total positif et au plus 12 catégories');
    blocs.push(b.chart(['pie', ...lignes.map(l => '  ' + q(l.element) + ' : ' + l.valeur)].join('\n'),
      n(somme) + ' ' + v.unite + ' · ' + v.critere));
  } else {
    const connus = lignes.filter(l => l.y !== null);
    const max = plafond(connus[0]?.y);
    for (let i = 0; i < connus.length; i += 8) {
      const groupe = connus.slice(i, i + 8);
      const labels = groupe.map((l, j) => l.element.length > 20 ? '#' + (i + j + 1) : l.element);
      const text = ['xychart-beta horizontal', '  x-axis ' + liste(labels.map(q)),
        '  y-axis ' + q(taux ? '%' : v.unite) + ' 0 --> ' + nombre(max),
        '  bar ' + liste(groupe.map(l => nombre(+l.y.toPrecision(4))))].join('\n');
      blocs.push(b.chart(text, v.critere + (connus.length > 8 ? ' · rangs ' + (i + 1) + ' à ' + (i + groupe.length) : '')));
    }
  }
  blocs.push(b.table([v.critere, v.unite, ...(taux ? ['Total', 'Taux'] : part ? ['Part'] : [])],
    lignes.map((l, i) => [(l.element.length > 20 && !part ? '#' + (i + 1) + ' · ' : '') + l.element,
      n(l.valeur), ...(taux ? [n(l.total), pct(l.valeur, l.total)] : part ? [pct(l.valeur, somme)] : [])])));
  return blocs;
}

// Archify utilise un axe catégoriel. Ne jamais y juxtaposer des durées
// inégales ni relier deux mesures à travers une interruption.
function courbe(temps, series, unite, seuil, b, plage, maximumCommun = 0) {
  const heures = temps.map(plage.horloge);
  const jours = temps.map(plage.jour);
  const memeJour = jours[0] === jours.at(-1);
  const changement = heures[0].split(' ')[1] !== heures.at(-1).split(' ')[1];
  const secondes = heures.some(h => h.slice(6, 8) !== '00');
  const labels = heures.map((h, i) => {
    const heure = changement ? h : h.slice(0, secondes ? 8 : 5);
    return memeJour ? heure : jours[i].slice(5) + ' ' + heure;
  });
  const x = labels.map(q);
  const traces = [...series];
  if (seuil) traces.push({ nom: 'Seuil', valeurs: temps.map(() => seuil.valeur) });
  const valeurs = traces.flatMap(s => s.valeurs);
  const min = Math.min(0, ...valeurs);
  const max = plafond(Math.max(maximumCommun, ...valeurs));
  const text = ['xychart-beta', '  x-axis ' + liste(x),
    '  y-axis ' + q(unite) + ' ' + nombre(min) + ' --> ' + nombre(max),
    ...traces.map(s => '  line ' + q(s.nom) + ' ' + liste(s.valeurs.map(nombre)))].join('\n');
  const periode = (memeJour ? jours[0] : jours[0] + ' au ' + jours.at(-1)) + ' · ' + plage.fuseau;
  const cible = seuil && n(seuil.valeur) + ' ' + unite;
  const annotation = seuil?.libelle?.includes(cible) ? seuil.libelle : (seuil?.libelle || 'Seuil') + ' (' + cible + ')';
  return b.chart(text, periode + (seuil ? ' · ' + annotation : ''));
}

function ordonner(points, plage) {
  const rows = points.map(([t, ...values]) => [instant(t), ...values]).sort((a, b) => a[0] - b[0]);
  for (const [i, [t]] of rows.entries()) {
    exiger(t >= plage.start && t <= plage.end, 'Point hors de la fenêtre d’analyse');
    exiger(i === 0 || rows[i - 1][0] < t, 'Horodatage en double');
  }
  return rows;
}

export function serie(g, b, plage) {
  uniques(g.series, 'nom');
  const series = g.series.map(s => ({ nom: s.nom, rows: ordonner(s.points, plage) }));
  const temps = series[0].rows.map(row => row[0]);
  const pas = temps[1] - temps[0];
  exiger(temps.every((t, i) => t === temps[0] + i * pas),
    'Série irrégulière. Utiliser des tranches régulières ou des séries distinctes par période continue.');
  const traces = series.map(s => {
    exiger(s.rows.length === temps.length && s.rows.every(([t], i) => t === temps[i]),
      'Aligner les horodatages ou utiliser des graphiques distincts');
    return { nom: s.nom, valeurs: s.rows.map(p => p[1]) };
  });
  const blocs = [courbe(temps, traces, g.unite, g.seuil, b, plage)];
  const notes = [];
  if (g.surlignage) {
    const { debut, fin, libelle } = g.surlignage;
    exiger(instant(debut) < instant(fin), 'Période annotée invalide');
    notes.push([libelle || 'Période', plage.dateHeure(instant(debut)) + ' → ' + plage.dateHeure(instant(fin))]);
  }
  for (const r of g.reperes || []) notes.push([r.libelle, plage.dateHeure(instant(r.heure))]);
  if (notes.length) blocs.push(b.facts(notes));
  return blocs;
}

export function taux(v, b, plage) {
  const rows = ordonner(v.points, plage);
  const pas = v.intervalleSecondes * 1000;
  const segments = [], absences = [];
  let erreurs = 0, total = 0, pic = null, precedent, segment;
  for (const [t, a, volume] of rows) {
    exiger(t + pas <= plage.end, 'Tranche débordant de la fenêtre d’analyse');
    verifierComptes(a, volume);
    if (precedent !== undefined) {
      exiger((t - precedent) % pas === 0, 'Tranches non alignées sur intervalleSecondes');
      if (t - precedent > pas) {
        absences.push((t - precedent) / pas - 1 + ' tranche(s) manquante(s) dès ' + plage.dateHeure(precedent + pas));
        segment = null;
      }
    }
    precedent = t;
    if (!volume) {
      absences.push('Sans trafic à ' + plage.dateHeure(t));
      segment = null;
      continue;
    }
    erreurs += a;
    total += volume;
    if (!segment) {
      segment = [];
      segments.push(segment);
    }
    const point = { t, a, volume, valeur: 100 * a / volume };
    segment.push(point);
    if (!pic || point.valeur > pic.valeur) pic = point;
  }
  exiger(Number.isSafeInteger(total), 'Volume cumulé hors précision');
  const blocs = [];
  const seuil = v.seuil === undefined ? null : { valeur: v.seuil };
  for (const s of segments) {
    if (s.length === 1) {
      blocs.push(b.prose(plage.dateHeure(s[0].t) + ' · ' + pct(s[0].a, s[0].volume) + ' (mesure isolée)'));
    } else {
      blocs.push(courbe(s.map(p => p.t), [{ nom: 'Erreurs', valeurs: s.map(p => p.valeur) }], '%', seuil, b, plage, pic.valeur));
    }
  }
  if (pic) blocs.push(b.facts([
    ['Taux pondéré', pct(erreurs, total) + ' · ' + n(erreurs) + ' erreurs sur ' + n(total) + ' requêtes'],
    ['Pic', pct(pic.a, pic.volume) + ' · ' + n(pic.a) + ' sur ' + n(pic.volume) + ' à ' + plage.dateHeure(pic.t)],
    ['Intervalle', (pas % 60000 === 0 ? pas / 60000 + ' min' : pas / 1000 + ' s') + ' · début de tranche'],
  ]));
  if (absences.length) blocs.push(b.callout('warning', 'Couverture des données', absences.join(' · ')));
  return blocs;
}
