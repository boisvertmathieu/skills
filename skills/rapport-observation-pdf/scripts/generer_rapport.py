#!/usr/bin/env python3
"""Génère le PDF (et au besoin une carte Teams) d'un rapport d'observation.

Usage :
  python3 generer_rapport.py <rapport.json> -o <rapport.pdf>
          [--moteur auto|weasyprint|chrome|wkhtmltopdf] [--format-page Letter|A4]
          [--html <rapport.html>] [--html-seulement]
          [--carte-teams <carte.json>] [--url-rapport <URL du PDF partagé>]
          [--sans-validation]

Étapes :
  1. valide la source avec valider_rapport.py (refuse de générer s'il y a une erreur) ;
  2. construit un HTML autonome selon le plan du rapport (CSS et images intégrés,
     graphiques dessinés en SVG) ;
  3. convertit en PDF avec le premier moteur disponible :
       WeasyPrint (pip install weasyprint) → Chrome/Chromium/Edge sans interface → wkhtmltopdf ;
  4. au besoin, écrit une carte adaptative Teams (message prêt à envoyer à un
     webhook de flux de travail Teams ou à Power Automate).

Seule la conversion en PDF requiert un outil externe ; le reste utilise la bibliothèque standard.
"""
from __future__ import annotations

import argparse
import base64
import html
import json
import math
import mimetypes
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

ICI = Path(__file__).resolve().parent
DOSSIER_SKILL = ICI.parent
sys.dont_write_bytecode = True  # ne pas créer de __pycache__ dans le dossier du skill
sys.path.insert(0, str(ICI))
import valider_rapport  # noqa: E402

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None

# --------------------------------------------------------------------------- #
# Libellés du PDF (français par défaut, anglais si rapport.langue = « en »)    #
# --------------------------------------------------------------------------- #
LIBELLES = {
    "fr": {
        "surtitre": "Rapport d'observation",
        "type": {"incident": "Incident", "investigation": "Investigation", "bilan-sante": "Bilan de santé",
                 "performance": "Performance", "capacite": "Capacité", "validation-changement": "Validation de changement"},
        "statut": {"brouillon": "Brouillon", "final": "Final"},
        "filigrane": "BROUILLON",
        "severite": {"critique": "Critique", "elevee": "Élevée", "moyenne": "Moyenne", "faible": "Faible", "info": "Info"},
        "pre_severite": "Sévérité",
        "etat": {"en-cours": "En cours", "attenue": "Atténué", "resolu": "Résolu", "sous-surveillance": "Sous surveillance",
                 "aucun-probleme": "Aucun problème", "inconnu": "Inconnu"},
        "confiance": {"elevee": "élevée", "moyenne": "moyenne", "faible": "faible"},
        "pre_confiance": "Confiance",
        "classification": {"public": "Public", "interne": "Interne", "confidentiel": "Confidentiel", "restreint": "Restreint"},
        "genere": "Généré le",
        "par": "par",
        "demande": "Demandé par",
        "valide": "Validé par",
        "non_valide": "Non validé par un humain",
        "titres": {"impact": "Impact", "conceptsCles": "Concepts clés", "portee": "Portée de l'analyse",
                   "chronologie": "Chronologie", "constats": "Constats", "causeRacine": "Cause racine probable",
                   "recommandations": "Recommandations", "limites": "Limites de l'analyse",
                   "questionsOuvertes": "Questions ouvertes"},
        "duree": "Durée",
        "reference": "Normal",
        "slo": "Objectifs de niveau de service (SLO)",
        "col_slo": ["SLO", "Cible", "Mesuré", "État"],
        "non_respecte": "Non respecté",
        "respecte": "Respecté",
        "question": "Question",
        "services": "Services",
        "environnements": "Environnements",
        "fenetre": "Fenêtre analysée",
        "sources": "Sources",
        "billets": "Billets liés",
        "col_chrono": ["Heure", "Type", "Événement"],
        "type_evt": {"changement": "Changement", "detection": "Détection", "symptome": "Symptôme",
                     "observation": "Observation", "action": "Action", "resolution": "Résolution"},
        "ouvrir_dans": "Ouvrir dans",
        "ouvrir": "Ouvrir la source",
        "pic": "Pic",
        "a": "à",
        "appui": "Constats à l'appui",
        "alternatives": "Hypothèses écartées",
        "col_alt": ["Hypothèse", "Évaluation"],
        "col_reco": ["#", "Action", "Priorité", "Responsable"],
        "priorite": {"immediate": "Immédiate", "court-terme": "Court terme", "long-terme": "Long terme"},
        "pertinence": "Dans ce cas",
        "note_ia": ("Ce rapport a été produit automatiquement par l'agent {agent} à partir des sources listées. "
                    "Les constats s'appuient sur les preuves fournies.{hypothese} "
                    "Valider avec l'équipe responsable avant toute décision."),
        "note_hypothese": " La cause racine est une hypothèse.",
        "page": "Page",
        "pied_ia": "Produit par {agent}",
        "carte_ouvrir": "Ouvrir le rapport",
        "carte_cause": "Cause probable",
        "carte_fenetre": "Fenêtre",
        "deux_points": " :",
        "mois": ["janv.", "févr.", "mars", "avr.", "mai", "juin", "juil.", "août", "sept.", "oct.", "nov.", "déc."],
    },
    "en": {
        "surtitre": "Observation report",
        "type": {"incident": "Incident", "investigation": "Investigation", "bilan-sante": "Health check",
                 "performance": "Performance", "capacite": "Capacity", "validation-changement": "Change validation"},
        "statut": {"brouillon": "Draft", "final": "Final"},
        "filigrane": "DRAFT",
        "severite": {"critique": "Critical", "elevee": "High", "moyenne": "Medium", "faible": "Low", "info": "Info"},
        "pre_severite": "Severity",
        "etat": {"en-cours": "Ongoing", "attenue": "Mitigated", "resolu": "Resolved", "sous-surveillance": "Monitoring",
                 "aucun-probleme": "No issue", "inconnu": "Unknown"},
        "confiance": {"elevee": "high", "moyenne": "medium", "faible": "low"},
        "pre_confiance": "Confidence",
        "classification": {"public": "Public", "interne": "Internal", "confidentiel": "Confidential", "restreint": "Restricted"},
        "genere": "Generated",
        "par": "by",
        "demande": "Requested by",
        "valide": "Reviewed by",
        "non_valide": "Not reviewed by a human",
        "titres": {"impact": "Impact", "conceptsCles": "Key concepts", "portee": "Scope", "chronologie": "Timeline",
                   "constats": "Findings", "causeRacine": "Probable root cause", "recommandations": "Recommendations",
                   "limites": "Limitations", "questionsOuvertes": "Open questions"},
        "duree": "Duration",
        "reference": "Normal",
        "slo": "Service level objectives (SLO)",
        "col_slo": ["SLO", "Target", "Actual", "Status"],
        "non_respecte": "Breached",
        "respecte": "Met",
        "question": "Question",
        "services": "Services",
        "environnements": "Environments",
        "fenetre": "Time window",
        "sources": "Sources",
        "billets": "Related tickets",
        "col_chrono": ["Time", "Type", "Event"],
        "type_evt": {"changement": "Change", "detection": "Detection", "symptome": "Symptom",
                     "observation": "Observation", "action": "Action", "resolution": "Resolution"},
        "ouvrir_dans": "Open in",
        "ouvrir": "Open source",
        "pic": "Peak",
        "a": "at",
        "appui": "Supporting findings",
        "alternatives": "Ruled-out hypotheses",
        "col_alt": ["Hypothesis", "Assessment"],
        "col_reco": ["#", "Action", "Priority", "Owner"],
        "priorite": {"immediate": "Immediate", "court-terme": "Short term", "long-terme": "Long term"},
        "pertinence": "Here",
        "note_ia": ("This report was generated automatically by the {agent} agent from the listed sources. "
                    "Findings rely on the evidence provided.{hypothese} "
                    "Validate with the owning team before making decisions."),
        "note_hypothese": " The root cause is a hypothesis.",
        "page": "Page",
        "pied_ia": "Generated by {agent}",
        "carte_ouvrir": "Open report",
        "carte_cause": "Probable cause",
        "carte_fenetre": "Window",
        "deux_points": ":",
        "mois": ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"],
    },
}

# Palette catégorielle (ordre fixe, validée pour le daltonisme sur fond clair).
COULEURS_SERIES = ["#257de0", "#f47230", "#00b894", "#f2a600"]


def esc(valeur) -> str:
    return html.escape(str(valeur), quote=True)


def href_sur(url: str) -> str | None:
    return url if isinstance(url, str) and url.lower().startswith(("https://", "http://")) else None


def lien(url: str, texte: str | None = None) -> str:
    h = href_sur(url)
    return f'<a href="{esc(h)}">{esc(texte or url)}</a>' if h else esc(texte or url)


def paragraphes(texte: str) -> str:
    return "".join(f"<p>{esc(p.strip())}</p>" for p in str(texte).split("\n\n") if p.strip())


def chaine_css(texte: str) -> str:
    return '"' + str(texte).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ") + '"'


def langue_de(donnees: dict) -> str:
    return "en" if str(donnees["rapport"].get("langue", "fr")).lower().startswith("en") else "fr"


# --------------------------------------------------------------------------- #
# Dates                                                                       #
# --------------------------------------------------------------------------- #
class Horloge:
    def __init__(self, langue: str, fuseau: str | None):
        self.L = LIBELLES[langue]
        self.langue = langue
        self.tz = None
        if fuseau and ZoneInfo:
            try:
                self.tz = ZoneInfo(fuseau)
            except Exception:  # fuseau inconnu ou base tz absente (Windows sans tzdata)
                self.tz = None

    def lire(self, valeur: str) -> datetime | None:
        dt = valider_rapport.lire_date(valeur)
        if dt is None or dt.tzinfo is None:
            return dt
        return dt.astimezone(self.tz) if self.tz else dt

    def heure(self, dt: datetime) -> str:
        if self.langue == "fr":
            return f"{dt.hour} h {dt.minute:02d}"
        h = dt.hour % 12 or 12
        return f"{h}:{dt.minute:02d} {'AM' if dt.hour < 12 else 'PM'}"

    def date(self, dt: datetime) -> str:
        m = self.L["mois"][dt.month - 1]
        return f"{dt.day} {m} {dt.year}" if self.langue == "fr" else f"{m} {dt.day}, {dt.year}"

    def complet(self, valeur: str) -> str:
        dt = self.lire(valeur)
        if not dt:
            return esc(valeur)
        if len(valeur) <= 10:  # date seule
            return self.date(dt)
        return f"{self.date(dt)}, {self.heure(dt)}"

    def fenetre(self, debut: str, fin: str) -> str:
        a, b = self.lire(debut), self.lire(fin)
        if not (a and b):
            return f"{esc(debut)} → {esc(fin)}"
        tz = f" ({a.tzname()})" if a.tzinfo and a.tzname() else ""
        if a.date() == b.date():
            return f"{self.date(a)}, {self.heure(a)} → {self.heure(b)}{tz}"
        return f"{self.date(a)}, {self.heure(a)} → {self.date(b)}, {self.heure(b)}{tz}"

    def court(self, valeur: str, jour_ref=None) -> str:
        dt = self.lire(valeur)
        if not dt:
            return esc(valeur)
        if jour_ref and dt.date() == jour_ref:
            return self.heure(dt)
        m = self.L["mois"][dt.month - 1]
        jour = f"{dt.day} {m}" if self.langue == "fr" else f"{m} {dt.day}"
        return f"{jour}, {self.heure(dt)}"


# --------------------------------------------------------------------------- #
# Graphique SVG (série temporelle)                                            #
# --------------------------------------------------------------------------- #
def pas_rond(etendue: float, graduations: int = 4) -> float:
    if etendue <= 0:
        return 1.0
    brut = etendue / graduations
    mag = 10 ** math.floor(math.log10(brut))
    for m in (1, 2, 2.5, 5, 10):
        if brut <= m * mag:
            return m * mag
    return 10 * mag


def fmt_nombre(v: float, langue: str = "fr") -> str:
    if abs(v) >= 1000:
        s = f"{v:,.0f}"
    elif v == int(v):
        s = f"{int(v)}"
    else:
        s = f"{v:.1f}" if abs(v) >= 10 else f"{v:.2f}".rstrip("0").rstrip(".")
    if langue == "fr":
        return s.replace(",", "\u202f").replace(".", ",")
    return s


def graphique_svg(g: dict, horloge: Horloge, L: dict) -> str:
    W, H = 680, 230
    multi = len(g["series"]) > 1
    mg, md, mh, mb = 48, 14, (34 if multi else 18), 28
    lp, hp = W - mg - md, H - mh - mb

    series = []
    for s in g["series"]:
        pts = [(horloge.lire(str(t)), float(v)) for t, v in s["points"]
               if isinstance(v, (int, float)) and horloge.lire(str(t)) is not None]
        pts.sort(key=lambda p: p[0])
        if len(pts) >= 2:
            series.append((s["nom"], pts))
    if not series:
        return ""

    t0 = min(p[0] for _, pts in series for p in pts)
    t1 = max(p[0] for _, pts in series for p in pts)
    duree = (t1 - t0).total_seconds() or 1.0
    valeurs = [p[1] for _, pts in series for p in pts]
    seuil = g.get("seuil")
    if seuil:
        valeurs.append(float(seuil["valeur"]))
    vmin, vmax = min(0.0, min(valeurs)), max(valeurs)
    if vmax == vmin:
        vmax = vmin + 1
    pas = pas_rond((vmax - vmin) * 1.05)
    y0 = math.floor(vmin / pas) * pas
    y1 = math.ceil(vmax * 1.05 / pas) * pas

    def X(dt):
        return mg + (dt - t0).total_seconds() / duree * lp

    def Y(v):
        return mh + hp - (v - y0) / (y1 - y0) * hp

    out = [f'<svg viewBox="0 0 {W} {H}" xmlns="http://www.w3.org/2000/svg" role="img" '
           f'font-family="Helvetica, Arial, sans-serif">']

    sl = g.get("surlignage")
    if sl:
        a, b = horloge.lire(sl["debut"]), horloge.lire(sl["fin"])
        if a and b:
            xa, xb = max(mg, X(a)), min(mg + lp, X(b))
            if xb > xa:
                out.append(f'<rect x="{xa:.1f}" y="{mh}" width="{xb - xa:.1f}" height="{hp}" fill="#eceef1"/>')
                if sl.get("libelle"):
                    out.append(f'<text x="{xa + 4:.1f}" y="{mh + 11}" font-size="9" fill="#555">{esc(sl["libelle"])}</text>')

    v = y0
    while v <= y1 + pas / 2:
        y = Y(v)
        trait = "#c8c8c8" if abs(v) < 1e-9 else "#e6e6e6"
        out.append(f'<line x1="{mg}" x2="{mg + lp}" y1="{y:.1f}" y2="{y:.1f}" stroke="{trait}" stroke-width="1"/>')
        out.append(f'<text x="{mg - 6}" y="{y + 3:.1f}" font-size="9" fill="#666" text-anchor="end">{fmt_nombre(v, horloge.langue)}</text>')
        v += pas
    # Unité : en haut à gauche, ou à droite quand la légende occupe la gauche.
    ux, uancre = (W - md, "end") if multi else (mg, "start")
    out.append(f'<text x="{ux}" y="{mh - 6}" font-size="9" fill="#666" text-anchor="{uancre}">{esc(g["unite"])}</text>')

    plusieurs_jours = duree > 36 * 3600
    for i in range(5):
        dt = t0 + timedelta(seconds=duree * i / 4)
        x = X(dt)
        etiquette = f"{dt.day:02d}/{dt.month:02d}" if plusieurs_jours else horloge.heure(dt)
        ancre = "start" if i == 0 else "end" if i == 4 else "middle"
        out.append(f'<line x1="{x:.1f}" x2="{x:.1f}" y1="{mh + hp}" y2="{mh + hp + 4}" stroke="#c8c8c8"/>')
        out.append(f'<text x="{x:.1f}" y="{mh + hp + 15}" font-size="9" fill="#666" text-anchor="{ancre}">{esc(etiquette)}</text>')

    if seuil:
        y = Y(float(seuil["valeur"]))
        out.append(f'<line x1="{mg}" x2="{mg + lp}" y1="{y:.1f}" y2="{y:.1f}" stroke="#555" stroke-width="1" stroke-dasharray="4 3"/>')
        lib = seuil.get("libelle") or fmt_nombre(float(seuil["valeur"]), horloge.langue)
        out.append(f'<text x="{mg + lp - 2}" y="{y - 4:.1f}" font-size="9" fill="#555" text-anchor="end">{esc(lib)}</text>')

    for r in g.get("reperes", []) or []:
        dt = horloge.lire(r["heure"])
        if dt and t0 <= dt <= t1:
            x = X(dt)
            out.append(f'<line x1="{x:.1f}" x2="{x:.1f}" y1="{mh}" y2="{mh + hp}" stroke="#555" stroke-width="1" stroke-dasharray="1 2"/>')
            ancre = "end" if x > mg + lp * 0.8 else "start"
            dx = -3 if ancre == "end" else 3
            out.append(f'<text x="{x + dx:.1f}" y="{mh + 24}" font-size="9" fill="#333" text-anchor="{ancre}">'
                       f'{esc(r["libelle"])}</text>')

    for i, (nom, pts) in enumerate(series):
        couleur = COULEURS_SERIES[i % len(COULEURS_SERIES)]
        d = " ".join(f"{'M' if j == 0 else 'L'}{X(t):.1f},{Y(v):.1f}" for j, (t, v) in enumerate(pts))
        out.append(f'<path d="{d}" fill="none" stroke="{couleur}" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>')

    if multi:
        x = mg
        for i, (nom, _) in enumerate(series):
            couleur = COULEURS_SERIES[i % len(COULEURS_SERIES)]
            out.append(f'<rect x="{x}" y="8" width="14" height="3" rx="1.5" fill="{couleur}"/>')
            out.append(f'<text x="{x + 19}" y="13" font-size="9.5" fill="#333">{esc(nom)}</text>')
            x += 19 + 6.2 * len(nom) + 18

    out.append("</svg>")

    # Légende textuelle : pic de chaque série (lisible sans la couleur).
    legendes = []
    for nom, pts in series:
        t, v = max(pts, key=lambda p: p[1])
        prefixe = f"{esc(nom)} — " if multi else ""
        legendes.append(f"{prefixe}{L['pic']}{L['deux_points']} {fmt_nombre(v, horloge.langue)} {esc(g['unite'])} {L['a']} {horloge.court(t.isoformat()) if plusieurs_jours else horloge.heure(t)}")
    return f'<div class="chart">{"".join(out)}<div class="caption">{" · ".join(legendes)}</div></div>'


# --------------------------------------------------------------------------- #
# Construction du HTML                                                        #
# --------------------------------------------------------------------------- #
def image_en_ligne(chemin: Path) -> str | None:
    if not chemin.is_file():
        return None
    mime = mimetypes.guess_type(chemin.name)[0] or "application/octet-stream"
    return f"data:{mime};base64,{base64.b64encode(chemin.read_bytes()).decode()}"


class Rendu:
    def __init__(self, donnees: dict, dossier: Path):
        self.d = donnees
        self.dossier = dossier
        self.langue = langue_de(donnees)
        self.L = LIBELLES[self.langue]
        self.dp = self.L["deux_points"]
        portee = donnees["portee"]
        self.horloge = Horloge(self.langue, portee["fenetre"].get("fuseau"))
        self.sources = {s["id"]: s for s in portee["sources"]}
        debut = self.horloge.lire(portee["fenetre"]["debut"])
        self.jour_ref = debut.date() if debut else None
        aut = donnees["rapport"]["auteur"]
        self.agent = aut["agent"] + (f" {aut['versionAgent']}" if aut.get("versionAgent") else "")
        self.h: list[str] = []

    # -- utilitaires ---------------------------------------------------------
    def a(self, *morceaux: str) -> None:
        self.h.extend(morceaux)

    def badge_sev(self, sev: str, prefixe: bool = False) -> str:
        texte = self.L["severite"].get(sev, sev)
        if prefixe:
            texte = f"{self.L['pre_severite']}{self.dp} {texte}"
        return f'<span class="badge sev-{esc(sev)}">{esc(texte)}</span>'

    def titre_section(self, cle: str) -> str:
        return (self.d.get("titresSections") or {}).get(cle) or self.L["titres"][cle]

    def etiquette_source(self, sid: str | None) -> str:
        src = self.sources.get(sid or "")
        return f' <span class="src">— {esc(sid)} · {esc(src["plateforme"])}</span>' if src else ""

    def tableau(self, colonnes: list, lignes: list) -> str:
        t = ["<table><thead><tr>", "".join(f"<th>{esc(c)}</th>" for c in colonnes), "</tr></thead>"]
        for ligne in lignes:
            t.append("<tr>" + "".join(f"<td>{esc(c)}</td>" for c in ligne) + "</tr>")
        t.append("</table>")
        return "".join(t)

    def tuiles(self, indicateurs: list) -> str:
        t = ['<div class="tiles">']
        for m in indicateurs[:5]:
            tend = m.get("tendance", "")
            cls = "trend-bad" if tend.endswith("-negative") else "trend-good" if tend.endswith("-positive") else ""
            fleche = "▲ " if tend.startswith("hausse") else "▼ " if tend.startswith("baisse") else ""
            t.append(f'<div class="tile"><div class="label">{esc(m["libelle"])}</div>'
                     f'<div class="value {cls}">{fleche}{esc(m["valeur"])}</div>')
            if m.get("reference"):
                t.append(f'<div class="baseline">{self.L["reference"]}{self.dp} {esc(m["reference"])}</div>')
            t.append("</div>")
        t.append("</div>")
        return "".join(t)

    def lien_source(self, url: str, sid: str | None) -> str:
        src = self.sources.get(sid or "")
        libelle = f"{self.L['ouvrir_dans']} {src['plateforme']}" if src else self.L["ouvrir"]
        return f'<div class="ev-link">↗ {lien(url, libelle)}</div>'

    # -- en-tête et résumé -----------------------------------------------------
    def entete(self) -> None:
        rap, L = self.d["rapport"], self.L
        meta = [f"<span>{esc(rap['id'])}</span>", f"<span>{esc(L['type'][rap['type']])}</span>",
                f"<span>{L['genere']} {self.horloge.complet(rap['genereLe'])} {L['par']} {esc(self.agent)}</span>"]
        if rap["auteur"].get("demandePar"):
            meta.append(f"<span>{L['demande']} {esc(rap['auteur']['demandePar'])}</span>")
        if rap.get("valideePar"):
            meta.append(f"<span>{L['valide']} {esc(rap['valideePar']['nom'])}, "
                        f"{self.horloge.complet(rap['valideePar']['date'])}</span>")
        else:
            meta.append(f"<span>{L['non_valide']}</span>")
        self.a('<div class="header">',
               f'<div class="kicker">{esc(L["surtitre"])} · {esc(L["classification"][rap["classification"]])}</div>',
               f"<h1>{esc(rap['titre'])}</h1>", f'<div class="meta">{"".join(meta)}</div></div>')

    def resume(self) -> None:
        r, L, rap = self.d["resume"], self.L, self.d["rapport"]
        self.a('<div class="summary"><div class="badges">', self.badge_sev(r["severite"], prefixe=True),
               f'<span class="badge outline">{esc(L["etat"][r["etat"]])}</span>',
               f'<span class="badge outline">{esc(L["pre_confiance"])}{self.dp} {esc(L["confiance"][r["confiance"]])}</span>',
               f'<span class="badge outline">{esc(L["statut"][rap["statut"]])}</span></div>',
               f'<div class="headline">{esc(r["essentiel"])}</div><ul>')
        self.a(*(f"<li>{esc(p)}</li>" for p in r["pointsCles"]))
        self.a("</ul></div>")

    # -- sections standard -----------------------------------------------------
    def s_impact(self) -> None:
        imp, L = self.d["impact"], self.L
        tuiles = list(imp.get("indicateurs", []))
        if imp.get("duree"):
            tuiles.insert(0, {"libelle": L["duree"], "valeur": imp["duree"]})
        if tuiles:
            self.a(self.tuiles(tuiles))
        if imp.get("affaires"):
            self.a(paragraphes(imp["affaires"]))
        if imp.get("slo"):
            self.a(f"<h3>{L['slo']}</h3><table><thead><tr>{''.join(f'<th>{c}</th>' for c in L['col_slo'])}</tr></thead>")
            for s in imp["slo"]:
                etat = (f'<span class="badge outline">{L["respecte"]}</span>' if s["respecte"]
                        else f'<span class="badge sev-critique">{L["non_respecte"]}</span>')
                self.a(f"<tr><td>{esc(s['nom'])}</td><td>{esc(s['cible'])}</td><td>{esc(s['mesure'])}</td><td>{etat}</td></tr>")
            self.a("</table>")

    def s_conceptsCles(self) -> None:
        self.a('<div class="concepts">')
        for c in self.d["conceptsCles"]:
            self.a(f'<div class="concept"><div class="term">{esc(c["terme"])}</div><div>{esc(c["definition"])}</div>')
            if c.get("pertinence"):
                self.a(f'<div class="why"><b>{self.L["pertinence"]}{self.dp}</b> {esc(c["pertinence"])}</div>')
            self.a("</div>")
        self.a("</div>")

    def s_portee(self) -> None:
        p, L, rap = self.d["portee"], self.L, self.d["rapport"]
        self.a("<table class='kv'>", f"<tr><th>{L['question']}</th><td>{esc(p['question'])}</td></tr>",
               f"<tr><th>{L['services']}</th><td>{esc(', '.join(p['services']))}</td></tr>")
        if p.get("environnements"):
            self.a(f"<tr><th>{L['environnements']}</th><td>{esc(', '.join(p['environnements']))}</td></tr>")
        self.a(f"<tr><th>{L['fenetre']}</th><td>{self.horloge.fenetre(p['fenetre']['debut'], p['fenetre']['fin'])}</td></tr>")
        lignes = []
        for s in p["sources"]:
            txt = f"<b>{esc(s['id'])}</b> — {esc(s['plateforme'])}"
            if s.get("nature"):
                txt += f" ({esc(s['nature'])})"
            txt += f"{self.dp} {esc(s['description'])}"
            if href_sur(s.get("lien", "")):
                txt += f" — {lien(s['lien'], L['ouvrir'])}"
            lignes.append(txt)
        self.a(f"<tr><th>{L['sources']}</th><td>{'<br>'.join(lignes)}</td></tr>")
        if rap.get("billetsLies"):
            self.a(f"<tr><th>{L['billets']}</th><td>{esc(', '.join(rap['billetsLies']))}</td></tr>")
        self.a("</table>")

    def s_chronologie(self) -> None:
        L = self.L
        self.a("<table><thead><tr>", f"<th class='nowrap'>{L['col_chrono'][0]}</th><th>{L['col_chrono'][1]}</th>"
               f"<th>{L['col_chrono'][2]}</th></tr></thead>")
        for ev in self.d["chronologie"]:
            src = f' <span class="muted small">[{esc(ev["source"])}]</span>' if ev.get("source") else ""
            self.a(f"<tr class='tl-{esc(ev['type'])}'><td class='nowrap'>{self.horloge.court(ev['heure'], self.jour_ref)}</td>"
                   f"<td class='nowrap'><span class='tl-type'>{esc(L['type_evt'][ev['type']])}</span></td>"
                   f"<td>{esc(ev['evenement'])}{src}</td></tr>")
        self.a("</table>")

    def preuve(self, pr: dict) -> None:
        lang = f' <span class="src">({esc(pr["langageRequete"])})</span>' if pr.get("langageRequete") else ""
        self.a(f'<div class="evidence"><div class="ev-label">{esc(pr["libelle"])}{lang}{self.etiquette_source(pr.get("source"))}</div>')
        t = pr["type"]
        if t == "graphique" and pr.get("graphique"):
            self.a(graphique_svg(pr["graphique"], self.horloge, self.L))
        if t == "mesure" and pr.get("valeur"):
            self.a(f'<div class="metric-ev">{esc(pr["valeur"])}</div>')
        if t == "tableau" and pr.get("lignes"):
            self.a(self.tableau(pr.get("colonnes", []), pr["lignes"]))
        if pr.get("requete"):
            self.a(f"<pre>{esc(pr['requete'])}</pre>")
        if pr.get("extrait"):
            self.a(f"<pre>{esc(pr['extrait'])}</pre>")
        if pr.get("image"):
            uri = image_en_ligne((self.dossier / pr["image"]).resolve())
            if uri:
                self.a(f'<img src="{uri}" alt="{esc(pr["libelle"])}">')
        if pr.get("lien"):
            self.a(self.lien_source(pr["lien"], pr.get("source")))
        self.a("</div>")

    def s_constats(self) -> None:
        for c in self.d["constats"]:
            self.a('<div class="finding"><div class="finding-head">',
                   f'<span class="fid">{esc(c["id"])}</span><h3>{esc(c["titre"])}</h3>{self.badge_sev(c["severite"])}</div>',
                   paragraphes(c["description"]))
            for pr in c["preuves"]:
                self.preuve(pr)
            self.a("</div>")

    def s_causeRacine(self) -> None:
        cr, L = self.d["causeRacine"], self.L
        self.a("<div class='rootcause'>",
               f'<div class="badges" style="margin-bottom:5pt"><span class="badge outline">{esc(L["pre_confiance"])}{self.dp} '
               f'{esc(L["confiance"][cr["confiance"]])}</span></div>',
               f'<div class="hypothesis">{esc(cr["hypothese"])}</div>', paragraphes(cr["raisonnement"]))
        if cr.get("constatsAppui"):
            self.a(f'<p class="small muted">{L["appui"]}{self.dp} {esc(", ".join(cr["constatsAppui"]))}</p>')
        self.a("</div>")
        if cr.get("alternatives"):
            self.a(f"<h3 style='margin-top:8pt'>{L['alternatives']}</h3>",
                   self.tableau(L["col_alt"], [[x["hypothese"], x["evaluation"]] for x in cr["alternatives"]]))

    def s_recommandations(self) -> None:
        L = self.L
        self.a("<table><thead><tr>" + "".join(f"<th>{c}</th>" for c in L["col_reco"]) + "</tr></thead>")
        for r in self.d["recommandations"]:
            detail = f"<b>{esc(r['action'])}</b>"
            if r.get("justification"):
                detail += f"<br><span class='muted'>{esc(r['justification'])}</span>"
            if r.get("constatsLies"):
                detail += f" <span class='muted small'>[{esc(', '.join(r['constatsLies']))}]</span>"
            self.a(f"<tr><td class='nowrap'><b>{esc(r['id'])}</b></td><td>{detail}</td>"
                   f"<td class='nowrap'>{esc(L['priorite'][r['priorite']])}</td><td>{esc(r.get('responsable', '—'))}</td></tr>")
        self.a("</table>")

    def s_limites(self) -> None:
        self.a("<ul>", *(f"<li>{esc(x)}</li>" for x in self.d["limites"]), "</ul>")

    def s_questionsOuvertes(self) -> None:
        self.a("<ul>", *(f"<li>{esc(x)}</li>" for x in self.d["questionsOuvertes"]), "</ul>")

    # -- sections personnalisées -------------------------------------------------
    def bloc(self, b: dict) -> None:
        t = b["type"]
        if b.get("titre") and t != "encadre":
            self.a(f"<h3 class='block-title'>{esc(b['titre'])}</h3>")
        if b.get("libelle") or b.get("source"):
            lang = f' <span class="src">({esc(b["langageRequete"])})</span>' if b.get("langageRequete") else ""
            self.a(f'<div class="ev-label">{esc(b.get("libelle", ""))}{lang}{self.etiquette_source(b.get("source"))}</div>')
        if t == "texte":
            self.a(paragraphes(b["texte"]))
        elif t == "liste":
            balise = "ol" if b.get("ordonnee") else "ul"
            self.a(f"<{balise}>", *(f"<li>{esc(x)}</li>" for x in b["elements"]), f"</{balise}>")
        elif t == "tableau":
            self.a(self.tableau(b["colonnes"], b["lignes"]))
        elif t == "indicateurs":
            self.a(self.tuiles(b["indicateurs"]))
        elif t == "graphique":
            self.a(graphique_svg(b["graphique"], self.horloge, self.L))
        elif t == "requete":
            self.a(f"<pre>{esc(b['requete'])}</pre>")
        elif t == "extrait":
            self.a(f"<pre>{esc(b['extrait'])}</pre>")
        elif t == "encadre":
            ton = b.get("ton", "info")
            titre = f'<div class="callout-title">{esc(b["titre"])}</div>' if b.get("titre") else ""
            self.a(f'<div class="callout callout-{esc(ton)}">{titre}{paragraphes(b["texte"])}</div>')
        elif t == "image":
            uri = image_en_ligne((self.dossier / b["image"]).resolve())
            if uri:
                self.a(f'<img src="{uri}" alt="{esc(b.get("libelle", ""))}">')
        if b.get("lien") and t != "image":
            self.a(self.lien_source(b["lien"], b.get("source")))

    def section_perso(self, s: dict) -> None:
        self.a(f"<h2>{esc(s['titre'])}</h2>")
        for b in s["blocs"]:
            self.a('<div class="block">')
            self.bloc(b)
            self.a("</div>")

    # -- assemblage ----------------------------------------------------------------
    def construire(self, format_page: str) -> str:
        rap, L = self.d["rapport"], self.L
        css = (DOSSIER_SKILL / "assets" / "rapport.css").read_text(encoding="utf-8")
        pied = f"{rap['id']} · {L['pied_ia'].format(agent=self.agent)}"
        if rap.get("valideePar"):
            pied += f" · {L['valide']} {rap['valideePar']['nom']}"
        css_page = f"""
@page {{
  size: {format_page};
  margin: 18mm 16mm 20mm 16mm;
  @top-right {{ content: {chaine_css(L['classification'][rap['classification']])}; font: 600 7.5pt sans-serif; color: #8a8a8a; letter-spacing: .08em; text-transform: uppercase; }}
  @bottom-left {{ content: {chaine_css(pied)}; font: 7.5pt sans-serif; color: #8a8a8a; }}
  @bottom-right {{ content: {chaine_css(L['page'])} " " counter(page) " / " counter(pages); font: 7.5pt sans-serif; color: #8a8a8a; }}
}}"""
        self.a(f'<!DOCTYPE html><html lang="{self.langue}"><head><meta charset="utf-8">',
               f"<title>{esc(rap['titre'])}</title>", f"<style>{css}\n{css_page}</style></head><body>")
        if rap["statut"] == "brouillon":
            self.a(f'<div class="watermark">{esc(L["filigrane"])}</div>')
        self.entete()
        self.resume()

        persos = {s["id"]: s for s in self.d.get("sections", []) or []}
        for cle in valider_rapport.plan_effectif(self.d):
            if cle in persos:
                self.section_perso(persos[cle])
            else:
                self.a(f"<h2>{esc(self.titre_section(cle))}</h2>")
                getattr(self, f"s_{cle}")()

        hyp = L["note_hypothese"] if "causeRacine" in valider_rapport.plan_effectif(self.d) else ""
        self.a(f'<div class="ai-note">{esc(L["note_ia"].format(agent=self.agent, hypothese=hyp))}</div></body></html>')
        return "".join(self.h)


def construire_html(donnees: dict, dossier: Path, format_page: str) -> str:
    return Rendu(donnees, dossier).construire(format_page)


# --------------------------------------------------------------------------- #
# Conversion en PDF                                                           #
# --------------------------------------------------------------------------- #
NAVIGATEURS = [
    "google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome", "msedge", "microsoft-edge",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]


def trouver_navigateur() -> str | None:
    for c in NAVIGATEURS:
        p = shutil.which(c) or (c if os.path.isfile(c) else None)
        if p:
            return p
    return None


def pdf_weasyprint(texte_html: str, sortie: Path) -> None:
    from weasyprint import HTML  # type: ignore
    HTML(string=texte_html).write_pdf(str(sortie))


def pdf_chrome(chemin_html: Path, sortie: Path) -> None:
    exe = trouver_navigateur()
    if not exe:
        raise RuntimeError("Chrome, Chromium ou Edge introuvable")
    with tempfile.TemporaryDirectory() as profil:
        cmd = [exe, "--headless=new", "--disable-gpu", "--no-sandbox", f"--user-data-dir={profil}",
               "--no-pdf-header-footer", f"--print-to-pdf={sortie}", chemin_html.resolve().as_uri()]
        subprocess.run(cmd, check=True, capture_output=True, timeout=120)
    if not sortie.is_file() or sortie.stat().st_size == 0:
        raise RuntimeError("le navigateur n'a pas produit de PDF")


def pdf_wkhtmltopdf(chemin_html: Path, sortie: Path, format_page: str) -> None:
    exe = shutil.which("wkhtmltopdf")
    if not exe:
        raise RuntimeError("wkhtmltopdf introuvable")
    subprocess.run([exe, "--quiet", "--enable-local-file-access", "-s", format_page, str(chemin_html), str(sortie)],
                   check=True, capture_output=True, timeout=120)


def convertir(texte_html: str, chemin_html: Path, sortie: Path, moteur: str, format_page: str) -> str:
    moteurs = ["weasyprint", "chrome", "wkhtmltopdf"] if moteur == "auto" else [moteur]
    echecs = []
    for m in moteurs:
        try:
            if m == "weasyprint":
                pdf_weasyprint(texte_html, sortie)
            elif m == "chrome":
                pdf_chrome(chemin_html, sortie)
            else:
                pdf_wkhtmltopdf(chemin_html, sortie, format_page)
            return m
        except Exception as exc:  # essaie le moteur suivant
            echecs.append(f"{m} : {type(exc).__name__}: {exc}".splitlines()[0])
    raise RuntimeError("aucun moteur PDF n'a fonctionné :\n  " + "\n  ".join(echecs) +
                       "\nInstaller WeasyPrint (pip install weasyprint) ou Chrome/Edge, ou utiliser --html-seulement.")


# --------------------------------------------------------------------------- #
# Carte adaptative Teams                                                      #
# --------------------------------------------------------------------------- #
COULEUR_CARTE = {"critique": "Attention", "elevee": "Attention", "moyenne": "Warning", "faible": "Accent", "info": "Default"}


def construire_carte_teams(donnees: dict, url_rapport: str | None) -> dict:
    rap, portee, r = donnees["rapport"], donnees["portee"], donnees["resume"]
    L = LIBELLES[langue_de(donnees)]
    dp = L["deux_points"]
    horloge = Horloge(langue_de(donnees), portee["fenetre"].get("fuseau"))

    faits = [{"title": L["services"], "value": ", ".join(portee["services"])},
             {"title": L["carte_fenetre"], "value": horloge.fenetre(portee["fenetre"]["debut"], portee["fenetre"]["fin"])},
             {"title": L["pre_confiance"], "value": L["confiance"][r["confiance"]]}]
    imp = donnees.get("impact") or {}
    if imp.get("duree"):
        faits.insert(1, {"title": L["duree"], "value": imp["duree"]})
    if donnees.get("causeRacine"):
        faits.append({"title": L["carte_cause"], "value": donnees["causeRacine"]["hypothese"]})

    corps = [
        {"type": "TextBlock", "text": f"{L['surtitre']} · {rap['id']}", "size": "Small", "isSubtle": True, "wrap": True},
        {"type": "TextBlock", "text": rap["titre"], "size": "Large", "weight": "Bolder", "wrap": True},
        {"type": "TextBlock",
         "text": f"**{L['pre_severite']}{dp} {L['severite'][r['severite']]}** · {L['etat'][r['etat']]}"
                 f" · {L['statut'][rap['statut']]}",
         "color": COULEUR_CARTE.get(r["severite"], "Default"), "wrap": True, "spacing": "Small"},
        {"type": "TextBlock", "text": r["essentiel"], "wrap": True},
        {"type": "TextBlock", "text": "\n".join(f"- {p}" for p in r["pointsCles"]), "wrap": True},
        {"type": "FactSet", "facts": faits},
        {"type": "TextBlock", "text": L["pied_ia"].format(agent=rap["auteur"]["agent"]) +
         (f" · {L['valide']} {rap['valideePar']['nom']}" if rap.get("valideePar") else f" · {L['non_valide']}"),
         "size": "Small", "isSubtle": True, "wrap": True},
    ]
    actions = []
    if url_rapport and href_sur(url_rapport):
        actions.append({"type": "Action.OpenUrl", "title": L["carte_ouvrir"], "url": url_rapport})
    for s in portee["sources"]:
        if href_sur(s.get("lien", "")) and len(actions) < 4:
            actions.append({"type": "Action.OpenUrl", "title": s["plateforme"], "url": s["lien"]})

    carte = {"$schema": "http://adaptivecards.io/schemas/adaptive-card.json", "type": "AdaptiveCard",
             "version": "1.5", "msteams": {"width": "Full"}, "body": corps}
    if actions:
        carte["actions"] = actions
    return {"type": "message",
            "attachments": [{"contentType": "application/vnd.microsoft.card.adaptive", "content": carte}]}


# --------------------------------------------------------------------------- #
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("rapport", type=Path, help="source JSON du rapport")
    ap.add_argument("-o", "--sortie", type=Path, help="PDF à produire (défaut : même nom que le JSON)")
    ap.add_argument("--moteur", choices=["auto", "weasyprint", "chrome", "wkhtmltopdf"], default="auto")
    ap.add_argument("--format-page", default="Letter", help="Letter (défaut) ou A4")
    ap.add_argument("--html", type=Path, help="conserve aussi le HTML intermédiaire à ce chemin")
    ap.add_argument("--html-seulement", action="store_true", help="produit seulement le HTML (pas de PDF)")
    ap.add_argument("--carte-teams", type=Path, help="écrit une carte adaptative Teams (message JSON)")
    ap.add_argument("--url-rapport", help="URL du PDF une fois déposé (SharePoint, Teams), pour le bouton de la carte")
    ap.add_argument("--sans-validation", action="store_true", help="déconseillé : ne valide pas la source")
    args = ap.parse_args(argv)

    donnees = json.loads(args.rapport.read_text(encoding="utf-8"))
    dossier = args.rapport.resolve().parent

    if not args.sans_validation:
        schema = json.loads(valider_rapport.SCHEMA_DEFAUT.read_text(encoding="utf-8"))
        erreurs, avert = valider_rapport.valider(donnees, schema, dossier)
        for a in avert:
            print(f"AVERT.  {a}")
        if erreurs:
            for e in erreurs:
                print(f"ERREUR  {e}")
            print("Génération annulée : corriger les erreurs (ou masquer avec valider_rapport.py --masquer).")
            return 1

    texte_html = construire_html(donnees, dossier, args.format_page)
    sortie = args.sortie or args.rapport.with_suffix(".pdf")
    chemin_html = args.html or (args.rapport.with_suffix(".html") if args.html_seulement else None)

    temp = None
    if chemin_html is None:
        temp = tempfile.TemporaryDirectory()
        chemin_html = Path(temp.name) / "rapport.html"
    chemin_html.write_text(texte_html, encoding="utf-8")

    try:
        if args.html_seulement:
            print(f"HTML écrit : {chemin_html}")
        else:
            sortie.parent.mkdir(parents=True, exist_ok=True)
            moteur = convertir(texte_html, chemin_html, sortie, args.moteur, args.format_page)
            print(f"PDF écrit : {sortie} (moteur : {moteur})")
            if args.html:
                print(f"HTML écrit : {chemin_html}")
    except RuntimeError as exc:
        print(f"ERREUR  {exc}")
        return 1
    finally:
        if temp:
            temp.cleanup()

    if args.carte_teams:
        carte = construire_carte_teams(donnees, args.url_rapport)
        args.carte_teams.write_text(json.dumps(carte, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"Carte Teams écrite : {args.carte_teams}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
