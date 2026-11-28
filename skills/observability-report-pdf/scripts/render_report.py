#!/usr/bin/env python3
"""Génère le PDF (et optionnellement une carte Teams) d'un rapport d'observation.

Usage :
  python3 render_report.py <rapport.json> -o <rapport.pdf>
          [--engine auto|weasyprint|chrome|wkhtmltopdf] [--page-size Letter|A4]
          [--html <rapport.html>] [--html-only]
          [--teams-card <carte.json>] [--report-url <URL du PDF partagé>]
          [--skip-validation]

Étapes :
  1. valide la source avec validate_report.py (refuse de générer si erreur) ;
  2. construit un HTML autonome (CSS et images intégrés, graphes dessinés en SVG) ;
  3. convertit en PDF avec le premier moteur disponible :
       WeasyPrint (pip install weasyprint) → Chrome/Chromium/Edge sans interface → wkhtmltopdf ;
  4. optionnellement, écrit une carte adaptative Teams (message prêt à envoyer à un
     webhook de flux de travail Teams / Power Automate).

Seule la conversion PDF requiert un outil externe ; le reste utilise la bibliothèque standard.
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
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKILL_DIR = HERE.parent
sys.dont_write_bytecode = True  # ne pas créer de __pycache__ dans le dossier du skill
sys.path.insert(0, str(HERE))
import validate_report  # noqa: E402

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None

# --------------------------------------------------------------------------- #
# Libellés                                                                    #
# --------------------------------------------------------------------------- #
LABELS = {
    "fr": {
        "kicker": "Rapport d'observation",
        "type": {"incident": "Incident", "investigation": "Investigation", "health-check": "Bilan de santé",
                 "performance": "Performance", "capacity": "Capacité", "change-validation": "Validation de changement"},
        "status_report": {"draft": "Brouillon", "final": "Final"},
        "watermark": "BROUILLON",
        "severity": {"critical": "Critique", "high": "Élevée", "medium": "Moyenne", "low": "Faible", "info": "Info"},
        "sev_prefix": "Sévérité",
        "status": {"ongoing": "En cours", "mitigated": "Atténué", "resolved": "Résolu", "monitoring": "Sous surveillance",
                   "no-issue": "Aucun problème", "unknown": "Inconnu"},
        "confidence": {"high": "élevée", "medium": "moyenne", "low": "faible"},
        "conf_prefix": "Confiance",
        "classification": {"public": "Public", "internal": "Interne", "confidential": "Confidentiel",
                           "restricted": "Restreint"},
        "generated": "Généré le",
        "by": "par",
        "requested": "Demandé par",
        "reviewed": "Validé par",
        "not_reviewed": "Non validé par un humain",
        "summary": "Résumé",
        "impact": "Impact",
        "duration": "Durée",
        "baseline": "Normal",
        "slo": "Objectifs de niveau de service (SLO)",
        "slo_cols": ["SLO", "Cible", "Mesuré", "État"],
        "breached": "Non respecté",
        "met": "Respecté",
        "scope": "Portée de l'analyse",
        "question": "Question",
        "services": "Services",
        "environments": "Environnements",
        "window": "Fenêtre analysée",
        "sources": "Sources",
        "tickets": "Billets liés",
        "timeline": "Chronologie",
        "tl_cols": ["Heure", "Type", "Événement"],
        "tl_type": {"change": "Changement", "detection": "Détection", "symptom": "Symptôme",
                    "observation": "Observation", "action": "Action", "resolution": "Résolution"},
        "findings": "Constats",
        "open_link": "Ouvrir dans",
        "open_generic": "Ouvrir la source",
        "peak": "Pic",
        "at": "à",
        "rootcause": "Cause racine probable",
        "supporting": "Constats à l'appui",
        "alternatives": "Hypothèses écartées",
        "alt_cols": ["Hypothèse", "Évaluation"],
        "recommendations": "Recommandations",
        "rec_cols": ["#", "Action", "Priorité", "Responsable"],
        "priority": {"immediate": "Immédiate", "short-term": "Court terme", "long-term": "Long terme"},
        "limitations": "Limites de l'analyse",
        "open_questions": "Questions ouvertes",
        "glossary": "Glossaire",
        "ai_note": ("Ce rapport a été produit automatiquement par l'agent {agent} à partir des sources listées. "
                    "Les constats s'appuient sur les preuves fournies ; la cause racine est une hypothèse. "
                    "Valider avec l'équipe responsable avant toute décision."),
        "page": "Page",
        "footer_ai": "Produit par {agent}",
        "card_open": "Ouvrir le rapport",
        "card_impact": "Impact",
        "card_cause": "Cause probable",
        "card_window": "Fenêtre",
        "card_services": "Services",
        "months": ["janv.", "févr.", "mars", "avr.", "mai", "juin", "juil.", "août", "sept.", "oct.", "nov.", "déc."],
    },
    "en": {
        "kicker": "Observation report",
        "type": {"incident": "Incident", "investigation": "Investigation", "health-check": "Health check",
                 "performance": "Performance", "capacity": "Capacity", "change-validation": "Change validation"},
        "status_report": {"draft": "Draft", "final": "Final"},
        "watermark": "DRAFT",
        "severity": {"critical": "Critical", "high": "High", "medium": "Medium", "low": "Low", "info": "Info"},
        "sev_prefix": "Severity",
        "status": {"ongoing": "Ongoing", "mitigated": "Mitigated", "resolved": "Resolved", "monitoring": "Monitoring",
                   "no-issue": "No issue", "unknown": "Unknown"},
        "confidence": {"high": "high", "medium": "medium", "low": "low"},
        "conf_prefix": "Confidence",
        "classification": {"public": "Public", "internal": "Internal", "confidential": "Confidential",
                           "restricted": "Restricted"},
        "generated": "Generated",
        "by": "by",
        "requested": "Requested by",
        "reviewed": "Reviewed by",
        "not_reviewed": "Not reviewed by a human",
        "summary": "Summary",
        "impact": "Impact",
        "duration": "Duration",
        "baseline": "Normal",
        "slo": "Service level objectives (SLO)",
        "slo_cols": ["SLO", "Target", "Actual", "Status"],
        "breached": "Breached",
        "met": "Met",
        "scope": "Scope",
        "question": "Question",
        "services": "Services",
        "environments": "Environments",
        "window": "Time window",
        "sources": "Sources",
        "tickets": "Related tickets",
        "timeline": "Timeline",
        "tl_cols": ["Time", "Type", "Event"],
        "tl_type": {"change": "Change", "detection": "Detection", "symptom": "Symptom",
                    "observation": "Observation", "action": "Action", "resolution": "Resolution"},
        "findings": "Findings",
        "open_link": "Open in",
        "open_generic": "Open source",
        "peak": "Peak",
        "at": "at",
        "rootcause": "Probable root cause",
        "supporting": "Supporting findings",
        "alternatives": "Ruled-out hypotheses",
        "alt_cols": ["Hypothesis", "Assessment"],
        "recommendations": "Recommendations",
        "rec_cols": ["#", "Action", "Priority", "Owner"],
        "priority": {"immediate": "Immediate", "short-term": "Short term", "long-term": "Long term"},
        "limitations": "Limitations",
        "open_questions": "Open questions",
        "glossary": "Glossary",
        "ai_note": ("This report was generated automatically by the {agent} agent from the listed sources. "
                    "Findings rely on the evidence provided; the root cause is a hypothesis. "
                    "Validate with the owning team before making decisions."),
        "page": "Page",
        "footer_ai": "Generated by {agent}",
        "card_open": "Open report",
        "card_impact": "Impact",
        "card_cause": "Probable cause",
        "card_window": "Window",
        "card_services": "Services",
        "months": ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"],
    },
}

# Palette catégorielle (ordre fixe, validée pour le daltonisme sur fond clair).
SERIES_COLORS = ["#257de0", "#f47230", "#00b894", "#f2a600"]


def esc(value) -> str:
    return html.escape(str(value), quote=True)


def safe_href(url: str) -> str | None:
    return url if isinstance(url, str) and url.lower().startswith(("https://", "http://")) else None


def link(url: str, text: str | None = None) -> str:
    href = safe_href(url)
    if not href:
        return esc(text or url)
    return f'<a href="{esc(href)}">{esc(text or url)}</a>'


def paragraphs(text: str) -> str:
    return "".join(f"<p>{esc(p.strip())}</p>" for p in str(text).split("\n\n") if p.strip())


def css_string(text: str) -> str:
    return '"' + str(text).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ") + '"'


# --------------------------------------------------------------------------- #
# Dates                                                                       #
# --------------------------------------------------------------------------- #
class Clock:
    def __init__(self, lang: str, tz_name: str | None):
        self.L = LABELS[lang]
        self.lang = lang
        self.tz = None
        if tz_name and ZoneInfo:
            try:
                self.tz = ZoneInfo(tz_name)
            except Exception:  # fuseau inconnu ou base tz absente (Windows sans tzdata)
                self.tz = None

    def parse(self, value: str) -> datetime | None:
        dt = validate_report.parse_dt(value)
        if dt is None:
            return None
        if dt.tzinfo is None:
            return dt
        return dt.astimezone(self.tz) if self.tz else dt

    def time(self, dt: datetime) -> str:
        if self.lang == "fr":
            return f"{dt.hour} h {dt.minute:02d}"
        h = dt.hour % 12 or 12
        return f"{h}:{dt.minute:02d} {'AM' if dt.hour < 12 else 'PM'}"

    def date(self, dt: datetime) -> str:
        m = self.L["months"][dt.month - 1]
        return f"{dt.day} {m} {dt.year}" if self.lang == "fr" else f"{m} {dt.day}, {dt.year}"

    def full(self, value: str) -> str:
        dt = self.parse(value)
        if not dt:
            return esc(value)
        return f"{self.date(dt)}, {self.time(dt)}"

    def window(self, start: str, end: str) -> str:
        a, b = self.parse(start), self.parse(end)
        if not (a and b):
            return f"{esc(start)} → {esc(end)}"
        tz = f" ({a.tzname()})" if a.tzinfo and a.tzname() else ""
        if a.date() == b.date():
            return f"{self.date(a)}, {self.time(a)} → {self.time(b)}{tz}"
        return f"{self.date(a)}, {self.time(a)} → {self.date(b)}, {self.time(b)}{tz}"

    def short(self, value: str, ref_day=None) -> str:
        dt = self.parse(value)
        if not dt:
            return esc(value)
        if ref_day and dt.date() == ref_day:
            return self.time(dt)
        m = self.L["months"][dt.month - 1]
        day = f"{dt.day} {m}" if self.lang == "fr" else f"{m} {dt.day}"
        return f"{day}, {self.time(dt)}"


# --------------------------------------------------------------------------- #
# Graphe SVG (série temporelle)                                               #
# --------------------------------------------------------------------------- #
def nice_step(span: float, target_ticks: int = 4) -> float:
    if span <= 0:
        return 1.0
    raw = span / target_ticks
    mag = 10 ** math.floor(math.log10(raw))
    for m in (1, 2, 2.5, 5, 10):
        if raw <= m * mag:
            return m * mag
    return 10 * mag


def fmt_num(v: float) -> str:
    if abs(v) >= 1000:
        s = f"{v:,.0f}"
    elif v == int(v):
        s = f"{int(v)}"
    else:
        s = f"{v:.1f}" if abs(v) >= 10 else f"{v:.2f}".rstrip("0").rstrip(".")
    return s.replace(",", "\u202f")


def render_chart(chart: dict, clock: Clock, L: dict) -> str:
    W, H = 680, 230
    multi = len(chart["series"]) > 1
    ml, mr, mt, mb = 48, 14, (34 if multi else 18), 28
    pw, ph = W - ml - mr, H - mt - mb

    series = []
    for s in chart["series"]:
        pts = []
        for t, v in s["points"]:
            dt = clock.parse(str(t))
            if dt is not None and isinstance(v, (int, float)):
                pts.append((dt, float(v)))
        pts.sort(key=lambda p: p[0])
        if len(pts) >= 2:
            series.append((s["name"], pts))
    if not series:
        return ""

    t0 = min(p[0] for _, pts in series for p in pts)
    t1 = max(p[0] for _, pts in series for p in pts)
    span_t = (t1 - t0).total_seconds() or 1.0
    vals = [p[1] for _, pts in series for p in pts]
    thr = chart.get("threshold")
    if thr:
        vals.append(float(thr["value"]))
    vmin, vmax = min(0.0, min(vals)), max(vals)
    if vmax == vmin:
        vmax = vmin + 1
    step = nice_step((vmax - vmin) * 1.05)
    y0 = math.floor(vmin / step) * step
    y1 = math.ceil(vmax * 1.05 / step) * step

    def X(dt):
        return ml + (dt - t0).total_seconds() / span_t * pw

    def Y(v):
        return mt + ph - (v - y0) / (y1 - y0) * ph

    font = 'font-family="Helvetica, Arial, sans-serif"'
    out = [f'<svg viewBox="0 0 {W} {H}" xmlns="http://www.w3.org/2000/svg" role="img" {font}>']

    # Fenêtre surlignée (sous tout le reste)
    hl = chart.get("highlight")
    if hl:
        a, b = clock.parse(hl["start"]), clock.parse(hl["end"])
        if a and b:
            xa, xb = max(ml, X(a)), min(ml + pw, X(b))
            if xb > xa:
                out.append(f'<rect x="{xa:.1f}" y="{mt}" width="{xb - xa:.1f}" height="{ph}" fill="#eceef1"/>')
                if hl.get("label"):
                    out.append(f'<text x="{xa + 4:.1f}" y="{mt + 11}" font-size="9" fill="#555">{esc(hl["label"])}</text>')

    # Grille et axe Y
    v = y0
    while v <= y1 + step / 2:
        y = Y(v)
        stroke = "#c8c8c8" if abs(v) < 1e-9 else "#e6e6e6"
        out.append(f'<line x1="{ml}" x2="{ml + pw}" y1="{y:.1f}" y2="{y:.1f}" stroke="{stroke}" stroke-width="1"/>')
        out.append(f'<text x="{ml - 6}" y="{y + 3:.1f}" font-size="9" fill="#666" text-anchor="end">{fmt_num(v)}</text>')
        v += step
    # Unité : en haut à gauche, ou à droite quand la légende occupe la gauche.
    ux, uanchor = (W - mr, "end") if multi else (ml, "start")
    out.append(f'<text x="{ux}" y="{mt - 6}" font-size="9" fill="#666" text-anchor="{uanchor}">{esc(chart["unit"])}</text>')

    # Axe X : 5 graduations
    multi_day = span_t > 36 * 3600
    for i in range(5):
        dt = t0 + timedelta(seconds=span_t * i / 4)
        x = X(dt)
        label = (f"{dt.day:02d}/{dt.month:02d}" if multi_day else clock.time(dt))
        anchor = "start" if i == 0 else "end" if i == 4 else "middle"
        out.append(f'<line x1="{x:.1f}" x2="{x:.1f}" y1="{mt + ph}" y2="{mt + ph + 4}" stroke="#c8c8c8"/>')
        out.append(f'<text x="{x:.1f}" y="{mt + ph + 15}" font-size="9" fill="#666" text-anchor="{anchor}">{esc(label)}</text>')

    # Seuil
    if thr:
        y = Y(float(thr["value"]))
        out.append(f'<line x1="{ml}" x2="{ml + pw}" y1="{y:.1f}" y2="{y:.1f}" stroke="#555" stroke-width="1" stroke-dasharray="4 3"/>')
        lab = thr.get("label") or fmt_num(float(thr["value"]))
        out.append(f'<text x="{ml + pw - 2}" y="{y - 4:.1f}" font-size="9" fill="#555" text-anchor="end">{esc(lab)}</text>')

    # Marqueurs d'événements
    for mk in chart.get("markers", []) or []:
        dt = clock.parse(mk["time"])
        if dt and t0 <= dt <= t1:
            x = X(dt)
            out.append(f'<line x1="{x:.1f}" x2="{x:.1f}" y1="{mt}" y2="{mt + ph}" stroke="#555" stroke-width="1" stroke-dasharray="1 2"/>')
            anchor = "end" if x > ml + pw * 0.8 else "start"
            dx = -3 if anchor == "end" else 3
            out.append(f'<text x="{x + dx:.1f}" y="{mt + 24}" font-size="9" fill="#333" text-anchor="{anchor}">'
                       f'{esc(mk["label"])}</text>')

    # Séries (traits de 2 px)
    for i, (name, pts) in enumerate(series):
        color = SERIES_COLORS[i % len(SERIES_COLORS)]
        d = " ".join(f"{'M' if j == 0 else 'L'}{X(t):.1f},{Y(v):.1f}" for j, (t, v) in enumerate(pts))
        out.append(f'<path d="{d}" fill="none" stroke="{color}" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>')

    # Légende (≥ 2 séries)
    if multi:
        x = ml
        for i, (name, _) in enumerate(series):
            color = SERIES_COLORS[i % len(SERIES_COLORS)]
            out.append(f'<rect x="{x}" y="8" width="14" height="3" rx="1.5" fill="{color}"/>')
            out.append(f'<text x="{x + 19}" y="13" font-size="9.5" fill="#333">{esc(name)}</text>')
            x += 19 + 6.2 * len(name) + 18

    out.append("</svg>")

    # Légende textuelle : pic de chaque série (lisible sans la couleur)
    caps = []
    for name, pts in series:
        t, v = max(pts, key=lambda p: p[1])
        prefix = f"{esc(name)} — " if multi else ""
        caps.append(f"{prefix}{L['peak']} : {fmt_num(v)} {esc(chart['unit'])} {L['at']} {clock.time(t)}")
    return f'<div class="chart">{"".join(out)}<div class="caption">{" · ".join(caps)}</div></div>'


# --------------------------------------------------------------------------- #
# HTML                                                                        #
# --------------------------------------------------------------------------- #
def image_data_uri(path: Path) -> str | None:
    if not path.is_file():
        return None
    mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    return f"data:{mime};base64,{base64.b64encode(path.read_bytes()).decode()}"


def sev_badge(sev: str, L: dict, prefix: bool = False) -> str:
    text = L["severity"].get(sev, sev)
    if prefix:
        text = f"{L['sev_prefix']} : {text}" if L is LABELS["fr"] else f"{L['sev_prefix']}: {text}"
    return f'<span class="badge sev-{esc(sev)}">{esc(text)}</span>'


def build_html(data: dict, base_dir: Path, page_size: str) -> str:
    rep, scope, summ = data["report"], data["scope"], data["summary"]
    lang = "en" if str(rep.get("language", "fr")).lower().startswith("en") else "fr"
    L = LABELS[lang]
    clock = Clock(lang, scope.get("timeWindow", {}).get("timezone"))
    colon = " :" if lang == "fr" else ":"
    sources = {s["id"]: s for s in scope.get("sources", [])}
    ref_start = clock.parse(scope["timeWindow"]["start"])
    ref_day = ref_start.date() if ref_start else None
    agent = rep["author"]["agent"] + (f" {rep['author']['agentVersion']}" if rep["author"].get("agentVersion") else "")

    css = (SKILL_DIR / "assets" / "report.css").read_text(encoding="utf-8")
    footer_left = f"{rep['id']} · {L['footer_ai'].format(agent=agent)}"
    if rep.get("reviewedBy"):
        footer_left += f" · {L['reviewed']} {rep['reviewedBy']['name']}"
    page_css = f"""
@page {{
  size: {page_size};
  margin: 18mm 16mm 20mm 16mm;
  @top-right {{ content: {css_string(L['classification'][rep['classification']])}; font: 600 7.5pt sans-serif; color: #8a8a8a; letter-spacing: .08em; text-transform: uppercase; }}
  @bottom-left {{ content: {css_string(footer_left)}; font: 7.5pt sans-serif; color: #8a8a8a; }}
  @bottom-right {{ content: {css_string(L['page'])} " " counter(page) " / " counter(pages); font: 7.5pt sans-serif; color: #8a8a8a; }}
}}"""

    h = []
    a = h.append
    a(f'<!DOCTYPE html><html lang="{lang}"><head><meta charset="utf-8">')
    a(f"<title>{esc(rep['title'])}</title>")
    a(f"<style>{css}\n{page_css}</style></head><body>")
    if rep["status"] == "draft":
        a(f'<div class="watermark">{esc(L["watermark"])}</div>')

    # En-tête
    meta = [f"<span>{esc(rep['id'])}</span>",
            f"<span>{esc(L['type'][rep['type']])}</span>",
            f"<span>{L['generated']} {clock.full(rep['generatedAt'])} {L['by']} {esc(agent)}</span>"]
    if rep["author"].get("requestedBy"):
        meta.append(f"<span>{L['requested']} {esc(rep['author']['requestedBy'])}</span>")
    meta.append(f"<span>{L['reviewed']} {esc(rep['reviewedBy']['name'])}, {clock.full(rep['reviewedBy']['date'])}</span>"
                if rep.get("reviewedBy") else f"<span>{L['not_reviewed']}</span>")
    a('<div class="header">')
    a(f'<div class="kicker">{esc(L["kicker"])} · {esc(L["classification"][rep["classification"]])}</div>')
    a(f"<h1>{esc(rep['title'])}</h1>")
    a(f'<div class="meta">{"".join(meta)}</div></div>')

    # Résumé
    a('<div class="summary"><div class="badges">')
    a(sev_badge(summ["severity"], L, prefix=True))
    a(f'<span class="badge outline">{esc(L["status"][summ["status"]])}</span>')
    a(f'<span class="badge outline">{esc(L["conf_prefix"])}{colon} {esc(L["confidence"][summ["confidence"]])}</span>')
    a(f'<span class="badge outline">{esc(L["status_report"][rep["status"]])}</span>')
    a("</div>")
    a(f'<div class="headline">{esc(summ["headline"])}</div><ul>')
    for kp in summ["keyPoints"]:
        a(f"<li>{esc(kp)}</li>")
    a("</ul></div>")

    # Impact
    imp = data.get("impact")
    if imp:
        a(f"<h2>{L['impact']}</h2>")
        tiles = list(imp.get("metrics", []))
        if imp.get("duration"):
            tiles.insert(0, {"label": L["duration"], "value": imp["duration"]})
        if tiles:
            a('<div class="tiles">')
            for m in tiles[:5]:
                trend = m.get("trend", "")
                cls = "trend-bad" if trend.endswith("-bad") else "trend-good" if trend.endswith("-good") else ""
                arrow = "▲ " if trend.startswith("up") else "▼ " if trend.startswith("down") else ""
                a(f'<div class="tile"><div class="label">{esc(m["label"])}</div>'
                  f'<div class="value {cls}">{arrow}{esc(m["value"])}</div>')
                if m.get("baseline"):
                    a(f'<div class="baseline">{L["baseline"]}{colon} {esc(m["baseline"])}</div>')
                a("</div>")
            a("</div>")
        if imp.get("business"):
            a(paragraphs(imp["business"]))
        if imp.get("slos"):
            a(f"<h3>{L['slo']}</h3><table><tr>{''.join(f'<th>{c}</th>' for c in L['slo_cols'])}</tr>")
            for s in imp["slos"]:
                state = (f'<span class="badge sev-critical">{L["breached"]}</span>' if s["breached"]
                         else f'<span class="badge outline">{L["met"]}</span>')
                a(f"<tr><td>{esc(s['name'])}</td><td>{esc(s['target'])}</td><td>{esc(s['actual'])}</td><td>{state}</td></tr>")
            a("</table>")

    # Portée
    a(f"<h2>{L['scope']}</h2><table class='kv'>")
    a(f"<tr><th>{L['question']}</th><td>{esc(scope['question'])}</td></tr>")
    a(f"<tr><th>{L['services']}</th><td>{esc(', '.join(scope['services']))}</td></tr>")
    if scope.get("environments"):
        a(f"<tr><th>{L['environments']}</th><td>{esc(', '.join(scope['environments']))}</td></tr>")
    a(f"<tr><th>{L['window']}</th><td>{clock.window(scope['timeWindow']['start'], scope['timeWindow']['end'])}</td></tr>")
    src_rows = []
    for s in scope["sources"]:
        txt = f"<b>{esc(s['id'])}</b> — {esc(s['platform'])}"
        if s.get("kind"):
            txt += f" ({esc(s['kind'])})"
        txt += f" : {esc(s['description'])}" if lang == "fr" else f": {esc(s['description'])}"
        if s.get("link") and safe_href(s["link"]):
            txt += f" — {link(s['link'], L['open_generic'])}"
        src_rows.append(txt)
    a(f"<tr><th>{L['sources']}</th><td>{'<br>'.join(src_rows)}</td></tr>")
    if rep.get("relatedTickets"):
        a(f"<tr><th>{L['tickets']}</th><td>{esc(', '.join(rep['relatedTickets']))}</td></tr>")
    a("</table>")

    # Chronologie
    if data.get("timeline"):
        a(f"<h2>{L['timeline']}</h2><table>")
        a(f"<tr><th class='nowrap'>{L['tl_cols'][0]}</th><th>{L['tl_cols'][1]}</th><th>{L['tl_cols'][2]}</th></tr>")
        for ev in data["timeline"]:
            src = f' <span class="muted small">[{esc(ev["sourceId"])}]</span>' if ev.get("sourceId") else ""
            a(f"<tr class='tl-{esc(ev['type'])}'><td class='nowrap'>{clock.short(ev['time'], ref_day)}</td>"
              f"<td class='nowrap'><span class='tl-type'>{esc(L['tl_type'][ev['type']])}</span></td>"
              f"<td>{esc(ev['event'])}{src}</td></tr>")
        a("</table>")

    # Constats
    a(f"<h2>{L['findings']}</h2>")
    for f in data["findings"]:
        a('<div class="finding"><div class="finding-head">')
        a(f'<span class="fid">{esc(f["id"])}</span><h3>{esc(f["title"])}</h3>{sev_badge(f["severity"], L)}</div>')
        a(paragraphs(f["description"]))
        for ev in f["evidence"]:
            src = sources.get(ev.get("sourceId", ""))
            src_txt = f' <span class="src">— {esc(ev["sourceId"])} · {esc(src["platform"])}</span>' if src else ""
            lang_txt = f' <span class="src">({esc(ev["queryLanguage"])})</span>' if ev.get("queryLanguage") else ""
            a(f'<div class="evidence"><div class="ev-label">{esc(ev["label"])}{lang_txt}{src_txt}</div>')
            t = ev["type"]
            if t == "chart" and ev.get("chart"):
                a(render_chart(ev["chart"], clock, L))
            if t == "metric" and ev.get("value"):
                a(f'<div class="metric-ev">{esc(ev["value"])}</div>')
            if ev.get("query"):
                a(f"<pre>{esc(ev['query'])}</pre>")
            if ev.get("excerpt"):
                a(f"<pre>{esc(ev['excerpt'])}</pre>")
            if ev.get("image"):
                uri = image_data_uri((base_dir / ev["image"]).resolve())
                if uri:
                    a(f'<img src="{uri}" alt="{esc(ev["label"])}">')
            if ev.get("link"):
                label = f"{L['open_link']} {src['platform']}" if src else L["open_generic"]
                a(f'<div class="ev-link">↗ {link(ev["link"], label)}</div>')
            a("</div>")
        a("</div>")

    # Cause racine
    rc = data.get("rootCause")
    if rc:
        a(f"<h2>{L['rootcause']}</h2><div class='rootcause'>")
        a(f'<div class="badges" style="margin-bottom:5pt"><span class="badge outline">{esc(L["conf_prefix"])}{colon} '
          f'{esc(L["confidence"][rc["confidence"]])}</span></div>')
        a(f'<div class="hypothesis">{esc(rc["hypothesis"])}</div>')
        a(paragraphs(rc["reasoning"]))
        if rc.get("supportingFindings"):
            a(f'<p class="small muted">{L["supporting"]}{colon} {esc(", ".join(rc["supportingFindings"]))}</p>')
        a("</div>")
        if rc.get("alternatives"):
            a(f"<h3 style='margin-top:8pt'>{L['alternatives']}</h3><table>")
            a(f"<tr><th>{L['alt_cols'][0]}</th><th>{L['alt_cols'][1]}</th></tr>")
            for alt in rc["alternatives"]:
                a(f"<tr><td>{esc(alt['hypothesis'])}</td><td>{esc(alt['assessment'])}</td></tr>")
            a("</table>")

    # Recommandations
    if data.get("recommendations"):
        a(f"<h2>{L['recommendations']}</h2><table>")
        a("<tr>" + "".join(f"<th>{c}</th>" for c in L["rec_cols"]) + "</tr>")
        for r in data["recommendations"]:
            detail = f"<b>{esc(r['action'])}</b>"
            if r.get("rationale"):
                detail += f"<br><span class='muted'>{esc(r['rationale'])}</span>"
            if r.get("relatedFindings"):
                detail += f" <span class='muted small'>[{esc(', '.join(r['relatedFindings']))}]</span>"
            a(f"<tr><td class='nowrap'><b>{esc(r['id'])}</b></td><td>{detail}</td>"
              f"<td class='nowrap'>{esc(L['priority'][r['priority']])}</td><td>{esc(r.get('owner', '—'))}</td></tr>")
        a("</table>")

    # Limites et questions
    a(f"<h2>{L['limitations']}</h2><ul>")
    for lim in data["limitations"]:
        a(f"<li>{esc(lim)}</li>")
    a("</ul>")
    if data.get("openQuestions"):
        a(f"<h2>{L['open_questions']}</h2><ul>")
        for q in data["openQuestions"]:
            a(f"<li>{esc(q)}</li>")
        a("</ul>")
    if data.get("glossary"):
        a(f"<h2>{L['glossary']}</h2><table class='kv'>")
        for g in data["glossary"]:
            a(f"<tr><th>{esc(g['term'])}</th><td>{esc(g['definition'])}</td></tr>")
        a("</table>")

    a(f'<div class="ai-note">{esc(L["ai_note"].format(agent=agent))}</div>')
    a("</body></html>")
    return "".join(h)


# --------------------------------------------------------------------------- #
# Conversion PDF                                                              #
# --------------------------------------------------------------------------- #
CHROME_CANDIDATES = [
    "google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome", "msedge", "microsoft-edge",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]


def find_chrome() -> str | None:
    for c in CHROME_CANDIDATES:
        p = shutil.which(c) or (c if os.path.isfile(c) else None)
        if p:
            return p
    return None


def to_pdf_weasyprint(html_text: str, out: Path) -> None:
    from weasyprint import HTML  # type: ignore
    HTML(string=html_text).write_pdf(str(out))


def to_pdf_chrome(html_path: Path, out: Path) -> None:
    exe = find_chrome()
    if not exe:
        raise RuntimeError("Chrome/Chromium/Edge introuvable")
    with tempfile.TemporaryDirectory() as profile:
        cmd = [exe, "--headless=new", "--disable-gpu", "--no-sandbox", f"--user-data-dir={profile}",
               "--no-pdf-header-footer", f"--print-to-pdf={out}", html_path.resolve().as_uri()]
        subprocess.run(cmd, check=True, capture_output=True, timeout=120)
    if not out.is_file() or out.stat().st_size == 0:
        raise RuntimeError("Chrome n'a pas produit de PDF")


def to_pdf_wkhtmltopdf(html_path: Path, out: Path, page_size: str) -> None:
    exe = shutil.which("wkhtmltopdf")
    if not exe:
        raise RuntimeError("wkhtmltopdf introuvable")
    subprocess.run([exe, "--quiet", "--enable-local-file-access", "-s", page_size, str(html_path), str(out)],
                   check=True, capture_output=True, timeout=120)


def convert(html_text: str, html_path: Path, out: Path, engine: str, page_size: str) -> str:
    engines = ["weasyprint", "chrome", "wkhtmltopdf"] if engine == "auto" else [engine]
    failures = []
    for e in engines:
        try:
            if e == "weasyprint":
                to_pdf_weasyprint(html_text, out)
            elif e == "chrome":
                to_pdf_chrome(html_path, out)
            elif e == "wkhtmltopdf":
                to_pdf_wkhtmltopdf(html_path, out, page_size)
            return e
        except Exception as exc:  # essaie le moteur suivant
            failures.append(f"{e} : {type(exc).__name__}: {exc}".splitlines()[0])
    raise RuntimeError("aucun moteur PDF n'a fonctionné :\n  " + "\n  ".join(failures) +
                       "\nInstaller WeasyPrint (pip install weasyprint) ou Chrome/Edge, ou utiliser --html-only.")


# --------------------------------------------------------------------------- #
# Carte adaptative Teams                                                      #
# --------------------------------------------------------------------------- #
CARD_SEV_COLOR = {"critical": "Attention", "high": "Attention", "medium": "Warning", "low": "Accent", "info": "Default"}


def build_teams_card(data: dict, report_url: str | None) -> dict:
    rep, scope, summ = data["report"], data["scope"], data["summary"]
    lang = "en" if str(rep.get("language", "fr")).lower().startswith("en") else "fr"
    L = LABELS[lang]
    clock = Clock(lang, scope.get("timeWindow", {}).get("timezone"))
    colon = " :" if lang == "fr" else ":"

    facts = [{"title": L["card_services"], "value": ", ".join(scope["services"])},
             {"title": L["card_window"], "value": clock.window(scope["timeWindow"]["start"], scope["timeWindow"]["end"])},
             {"title": L["conf_prefix"], "value": L["confidence"][summ["confidence"]]}]
    imp = data.get("impact") or {}
    if imp.get("duration"):
        facts.insert(1, {"title": L["duration"], "value": imp["duration"]})
    rc = data.get("rootCause")
    if rc:
        facts.append({"title": L["card_cause"], "value": rc["hypothesis"]})

    body = [
        {"type": "TextBlock", "text": f"{L['kicker']} · {rep['id']}", "size": "Small", "isSubtle": True, "wrap": True},
        {"type": "TextBlock", "text": rep["title"], "size": "Large", "weight": "Bolder", "wrap": True},
        {"type": "TextBlock",
         "text": f"**{L['sev_prefix']}{colon} {L['severity'][summ['severity']]}** · {L['status'][summ['status']]}"
                 f" · {L['status_report'][rep['status']]}",
         "color": CARD_SEV_COLOR.get(summ["severity"], "Default"), "wrap": True, "spacing": "Small"},
        {"type": "TextBlock", "text": summ["headline"], "wrap": True},
        {"type": "TextBlock", "text": "\n".join(f"- {kp}" for kp in summ["keyPoints"]), "wrap": True},
        {"type": "FactSet", "facts": facts},
        {"type": "TextBlock", "text": L["footer_ai"].format(agent=rep["author"]["agent"]) +
         (f" · {L['reviewed']} {rep['reviewedBy']['name']}" if rep.get("reviewedBy") else f" · {L['not_reviewed']}"),
         "size": "Small", "isSubtle": True, "wrap": True},
    ]
    actions = []
    if report_url and safe_href(report_url):
        actions.append({"type": "Action.OpenUrl", "title": L["card_open"], "url": report_url})
    for s in scope["sources"]:
        if s.get("link") and safe_href(s["link"]) and len(actions) < 4:
            actions.append({"type": "Action.OpenUrl", "title": s["platform"], "url": s["link"]})

    card = {"$schema": "http://adaptivecards.io/schemas/adaptive-card.json", "type": "AdaptiveCard",
            "version": "1.5", "msteams": {"width": "Full"}, "body": body}
    if actions:
        card["actions"] = actions
    return {"type": "message",
            "attachments": [{"contentType": "application/vnd.microsoft.card.adaptive", "content": card}]}


# --------------------------------------------------------------------------- #
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("report", type=Path, help="source JSON du rapport")
    ap.add_argument("-o", "--output", type=Path, help="PDF à produire (défaut : même nom que le JSON)")
    ap.add_argument("--engine", choices=["auto", "weasyprint", "chrome", "wkhtmltopdf"], default="auto")
    ap.add_argument("--page-size", default="Letter", help="Letter (défaut) ou A4")
    ap.add_argument("--html", type=Path, help="conserve aussi le HTML intermédiaire à ce chemin")
    ap.add_argument("--html-only", action="store_true", help="produit seulement le HTML (pas de PDF)")
    ap.add_argument("--teams-card", type=Path, help="écrit une carte adaptative Teams (message JSON)")
    ap.add_argument("--report-url", help="URL du PDF une fois déposé (SharePoint/Teams), pour le bouton de la carte")
    ap.add_argument("--skip-validation", action="store_true", help="déconseillé : ne valide pas la source")
    args = ap.parse_args(argv)

    data = json.loads(args.report.read_text(encoding="utf-8"))
    base_dir = args.report.resolve().parent

    if not args.skip_validation:
        schema = json.loads(validate_report.DEFAULT_SCHEMA.read_text(encoding="utf-8"))
        errors, warnings = validate_report.validate(data, schema, base_dir)
        for w in warnings:
            print(f"AVERT.  {w}")
        if errors:
            for e in errors:
                print(f"ERREUR  {e}")
            print("Génération annulée : corriger les erreurs (ou masquer avec validate_report.py --redact).")
            return 1

    html_text = build_html(data, base_dir, args.page_size)
    out_pdf = args.output or args.report.with_suffix(".pdf")
    html_path = args.html or (args.report.with_suffix(".html") if args.html_only else None)

    tmpdir = None
    if html_path is None:
        tmpdir = tempfile.TemporaryDirectory()
        html_path = Path(tmpdir.name) / "report.html"
    html_path.write_text(html_text, encoding="utf-8")

    try:
        if args.html_only:
            print(f"HTML écrit : {html_path}")
        else:
            out_pdf.parent.mkdir(parents=True, exist_ok=True)
            engine = convert(html_text, html_path, out_pdf, args.engine, args.page_size)
            print(f"PDF écrit : {out_pdf} (moteur : {engine})")
            if args.html:
                print(f"HTML écrit : {html_path}")
    except RuntimeError as exc:
        print(f"ERREUR  {exc}")
        return 1
    finally:
        if tmpdir:
            tmpdir.cleanup()

    if args.teams_card:
        card = build_teams_card(data, args.report_url)
        args.teams_card.write_text(json.dumps(card, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"Carte Teams écrite : {args.teams_card}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
