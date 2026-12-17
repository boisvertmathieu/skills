import { exiger, instant, valider } from './validation.mjs';
import { repartition, serie, taux } from './graphiques.mjs';

const libelles = {
  elevee: 'élevée', resolu: 'résolu', attenue: 'atténué', 'en-cours': 'en cours',
  'sous-surveillance': 'sous surveillance', 'aucun-probleme': 'aucun problème',
  immediate: 'immédiate', 'court-terme': 'court terme', 'long-terme': 'long terme',
};
const label = s => libelles[s] || s;
const joindre = (...items) => items.filter(Boolean).join(' · ');
// Les données d'investigation restent littérales dans le mini-langage Archify.
const texte = s => String(s).replace(/[\\\x60*[\]<>~]/g, '\\$&');

function composants(portee) {
  let compteur = 0;
  const id = () => 'ir-' + (++compteur);
  const sources = portee.sources.map((s, i) => ({
    id: 'src-' + (i + 1), title: joindre(s.id, s.plateforme, s.description), ...(s.lien && { url: s.lien }),
  }));
  const citation = key => key ? '[](source:' + sources[portee.sources.findIndex(s => s.id === key)].id + ')' : '';
  const bloc = (type, props) => ({ type, id: id(), ...props });
  function table(entetes, lignes) {
    exiger(entetes?.length && lignes?.length && lignes.every(l => l.length === entetes.length), 'Tableau incomplet');
    if (entetes.length === 1) return bloc('list', { items: lignes.map(([x]) => texte(x)) });
    return bloc('comparison', {
      labelColumn: texte(entetes[0]), columns: entetes.slice(1).map(texte),
      rows: lignes.map(([label, ...cells]) => ({
        id: id(), label: texte(label), cells: cells.map(s => ({ text: texte(s) })),
      })),
    });
  }
  return {
    sources, id, citation, bloc, table,
    prose: (s, source) => bloc('prose', { text: texte(s) + citation(source) }),
    facts: entries => bloc('facts', { entries: entries.map(([k, v]) => ({ key: texte(k), value: texte(v) })) }),
    list: (items, ordered = false) => bloc('list', { items: items.map(texte), ordered }),
    callout: (level, title, s) => bloc('callout', { level, title: texte(title), text: texte(s) }),
    chart: (text, title) => bloc('chart', { text, title: texte(title) }),
    diagram: spec => bloc('diagram', { diagramType: spec.diagram_type, spec }),
  };
}

const evenements = {
  changement: ['Livraison', 'change', 'Changement'],
  detection: ['Surveillance', 'alert', 'Détection'],
  symptome: ['Surveillance', 'alert', 'Symptôme'],
  observation: ['Surveillance', 'default', 'Observation'],
  action: ['Intervention', 'action', 'Action'],
  resolution: ['Surveillance', 'recovery', 'Rétablissement'],
};

function frise(r, b, plage) {
  const lanes = new Map();
  const rows = [...r.chronologie].sort((a, b) => instant(a.heure) - instant(b.heure));
  const events = rows.map((e, i) => {
    const [lane, kind, titre] = evenements[e.type];
    if (!lanes.has(lane)) lanes.set(lane, 'l' + (lanes.size + 1));
    const court = e.evenement.split(/[.;]\s/)[0];
    return { id: 'ev' + (i + 1), at: e.heure, kind, lane: lanes.get(lane),
      title: e.titre || (court && court.length <= 32 ? court : titre + ' ' + (i + 1)),
      detail: joindre(e.evenement, e.source) };
  });
  const diagramme = b.diagram({
    schema_version: 1, diagram_type: 'timeline',
    meta: { title: r.rapport.id, evidence: r.illustration ? 'illustrative' : 'observed',
      timezone: plage.fuseau, locale: 'en', feedback_links: false },
    lanes: Array.from(lanes, ([label, id]) => ({ id, label })), events,
  });
  const items = rows.map((e, i) => {
    const t = instant(e.heure);
    const hors = t < plage.start || t > plage.end;
    return { id: b.id(), text: texte(joindre(plage.horloge(t), events[i].title)),
      detail: texte(joindre((hors || plage.jour(plage.start) !== plage.jour(plage.end)) && plage.jour(t),
        hors && 'Hors fenêtre', e.evenement, !e.source && 'Source non précisée')) + b.citation(e.source),
      target: { diagram: diagramme.id, node: events[i].id } };
  });
  return [b.bloc('steps', { items }), diagramme];
}

function indicateurs(valeurs, b) {
  return b.facts(valeurs.map(x => [x.libelle, joindre(x.valeur, x.reference && 'référence ' + x.reference)]));
}

function preuve(x, b, plage) {
  const titre = x.libelle || x.titre;
  const blocs = [];
  const besoin = (valeur, champ) => exiger(valeur, x.type + ' — champ requis ' + champ);
  if (titre || x.source) blocs.push(b.prose(titre || 'Source', x.source));
  switch (x.type) {
    case 'graphique':
      besoin(x.graphique, 'graphique');
      blocs.push(...serie(x.graphique, b, plage));
      break;
    case 'tableau': blocs.push(b.table(x.colonnes, x.lignes)); break;
    case 'indicateurs':
      besoin(x.indicateurs?.length, 'indicateurs');
      blocs.push(indicateurs(x.indicateurs, b));
      break;
    case 'texte':
      besoin(x.texte, 'texte');
      blocs.push(b.prose(x.texte));
      break;
    case 'liste':
      besoin(x.elements, 'elements');
      blocs.push(b.list(x.elements, x.ordonnee));
      break;
    case 'encadre':
      besoin(x.texte, 'texte');
      blocs.push(b.callout(x.ton === 'info' ? 'note' : 'warning', 'À retenir', x.texte));
      break;
    case 'requete':
    case 'extrait':
    case 'extrait-journal':
      besoin(x.requete || x.extrait, 'requete ou extrait');
      blocs.push(b.bloc('snippet', { language: x.langageRequete || 'text', text: x.requete || x.extrait }));
      break;
    case 'image':
      blocs.push(b.callout('note', 'Pièce jointe', 'Image externe non intégrée. Consulter la pièce source.'));
      break;
    case 'mesure':
    case 'trace':
    case 'lien':
      besoin(x.valeur || x.extrait || x.lien, 'valeur, extrait ou lien');
      if (x.valeur || x.extrait) blocs.push(b.prose(x.valeur || x.extrait));
      break;
    default: throw new Error('Type de preuve inconnu');
  }
  if (x.lien) blocs.push(b.bloc('prose', { text: '[Ouvrir la preuve](' + x.lien.replaceAll('(', '%28').replaceAll(')', '%29') + ')' }));
  return blocs;
}

function visuel(v, b, plage) {
  const rendu = {
    taux: () => taux(v, b, plage),
    repartition: () => repartition(v, b),
    serie: () => serie(v.graphique, b, plage),
    diagramme: () => [b.diagram(v.spec)],
    archify: () => [b.chart(v.mermaid, v.titre)],
  };
  return [...rendu[v.type](), b.prose(v.note || 'Source', v.source)];
}

export function composer(r) {
  const plage = valider(r);
  const { rapport: entete, portee, resume, impact, causeRacine: cause, sections = [], visuels = [] } = r;
  const b = composants(portee);
  const panels = [];
  const panel = (titre, blocks, span) => {
    if (blocks.length) panels.push({ id: b.id(), title: texte(titre), blocks, ...(span && { span }) });
  };
  const titres = r.titresSections || {};
  const custom = new Map(sections.map(s => [s.id, s]));
  const rubriques = {
    impact() {
      const blocs = [];
      if (impact?.affaires) blocs.push(b.prose(impact.affaires));
      if (impact?.indicateurs?.length) blocs.push(indicateurs(impact.indicateurs, b));
      if (impact?.slo?.length) blocs.push(b.table(['Objectif', 'Cible', 'Mesure', 'Respecté'],
        impact.slo.map(s => [s.nom, s.cible, s.mesure, s.respecte ? 'Oui' : 'Non'])));
      if (impact?.duree) blocs.push(b.facts([['Durée', impact.duree]]));
      panel(titres.impact || 'Impact mesuré', blocs, 6);
    },
    chronologie() {
      if (r.chronologie?.length) panel(titres.chronologie || 'Chronologie de l’incident', frise(r, b, plage), 12);
    },
    visuels() {
      for (const v of visuels) panel(v.titre, visuel(v, b, plage), v.type === 'diagramme' ? 12 : 6);
    },
    constats() {
      for (const c of r.constats) {
        const titre = joindre(titres.constats, c.id, c.titre, 'sévérité ' + label(c.severite));
        panel(titre, [b.prose(c.description), ...c.preuves.flatMap(p => preuve(p, b, plage))]);
      }
    },
    causeRacine() {
      if (!cause) return;
      const blocs = [b.callout('note', 'Confiance ' + label(cause.confiance), cause.hypothese),
        b.prose(joindre(cause.raisonnement, cause.constatsAppui?.join(', ')))];
      if (cause.alternatives?.length) blocs.push(b.table(['Autre hypothèse', 'Évaluation'],
        cause.alternatives.map(a => [a.hypothese, a.evaluation])));
      panel(titres.causeRacine || 'Hypothèse de cause', blocs);
    },
    recommandations() {
      if (r.recommandations?.length) panel(titres.recommandations || 'Actions recommandées', [
        b.bloc('steps', { items: r.recommandations.map(a => ({ id: b.id(), text: texte(a.action),
          detail: texte(joindre(a.id, label(a.priorite), a.responsable, a.justification, a.constatsLies?.join(', '))) })) }),
      ]);
    },
    conceptsCles() {
      if (r.conceptsCles?.length) panel(titres.conceptsCles || 'Concepts clés',
        [b.facts(r.conceptsCles.map(c => [c.terme, joindre(c.definition, c.pertinence)]))]);
    },
    portee() {
      const faits = [
        ['Services', portee.services.join(', ')],
        ['Fenêtre', plage.dateHeure(plage.start) + ' → ' + plage.dateHeure(plage.end)],
        ['Fuseau', plage.fuseau], ['Confiance', label(resume.confiance)],
        ['Production du rapport', joindre(entete.auteur.agent, entete.genereLe)],
      ];
      if (portee.environnements?.length) faits.push(['Environnements', portee.environnements.join(', ')]);
      if (entete.billetsLies?.length) faits.push(['Billets', entete.billetsLies.join(', ')]);
      if (entete.valideePar) faits.push(['Validation', joindre(entete.valideePar.nom, entete.valideePar.date)]);
      panel(titres.portee || 'Périmètre de l’analyse', [b.prose(portee.question), b.facts(faits)]);
    },
    limites() { panel(titres.limites || 'Limites de l’investigation', [b.list(r.limites)]); },
    questionsOuvertes() {
      if (r.questionsOuvertes?.length) panel(titres.questionsOuvertes || 'Questions ouvertes', [b.list(r.questionsOuvertes)]);
    },
  };
  const plan = r.plan ? [...r.plan] : ['impact', 'chronologie', 'visuels', 'constats', ...custom.keys(),
    'causeRacine', 'recommandations', 'limites', 'questionsOuvertes', 'conceptsCles', 'portee'];
  if (visuels.length && !plan.includes('visuels')) plan.splice(plan.indexOf('constats'), 0, 'visuels');
  exiger(plan.includes('constats') && plan.includes('limites'), 'Le plan doit inclure constats et limites');
  exiger(new Set(plan).size === plan.length, 'Rubrique en double dans le plan');
  for (const id of custom.keys()) exiger(!Object.hasOwn(rubriques, id), 'Rubrique réservée — ' + id);
  for (const cle of plan) {
    const avant = panels.length;
    if (Object.hasOwn(rubriques, cle)) rubriques[cle]();
    else if (custom.has(cle)) {
      const s = custom.get(cle);
      panel(s.titre, s.blocs.flatMap(x => preuve(x, b, plage)));
    } else throw new Error('Rubrique inconnue — ' + cle);
    if (r.plan) exiger(panels.length > avant, 'Rubrique vide — ' + cle);
  }
  const reasons = resume.pointsCles.slice(0, 4).map(texte);
  if (resume.pointsCles.length > 4) reasons[3] += ' ' + texte(resume.pointsCles[4]);
  return {
    schema_version: 1, diagram_type: 'explainer',
    meta: { id: 'rapport-' + entete.id.replace(/[^a-zA-Z0-9_-]/g, '-').slice(0, 80),
      title: texte(entete.titre), locale: entete.langue, style: r.style || 'clean', feedback_links: false },
    answer: { summary: texte(resume.essentiel), reasons,
      span: plan[0] === 'impact' && impact ? 6 : 12,
      scope: texte(joindre(r.illustration && 'Exemple fictif', entete.id, entete.statut, entete.classification,
        'sévérité ' + label(resume.severite), label(resume.etat))) },
    panels, sources: b.sources,
  };
}
