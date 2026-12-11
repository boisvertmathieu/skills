"""Rejet des sorties malformées du modèle et validation stricte des constats."""

import copy
import json
import re
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import aides
from aides import copier_fixtures
from generer_fixtures import S1, S2
from retro import config as conf
from retro import copilot_format as fmt
from retro import findings as fnd
from retro.extracteur import extraire
from retro.validation import ErreurValidation, charger_json_strict, valider, valider_def

CFG = conf._fusion(conf.DEFAUTS, {"equipe": "equipe-test", "equipes": ["equipe-test"],
                                  "catalogue": {"skills": ["qa-test-cases"], "agents": [], "agents_integres": []}})


def extraction(sid):
    tmp = tempfile.TemporaryDirectory()
    home = copier_fixtures(Path(tmp.name))
    ref = next(r for r in fmt.lister_sessions(home) if r.id == sid)
    ex = extraire(fmt.lire_session(ref), home, catalogue=conf.noms_permis(CFG), agents_integres=set())
    tmp.cleanup()
    return ex


EX1 = extraction(S1)   # c1 = skill qui bute (négatif), c2 = principal (négatif)
EX2 = extraction(S2)   # c1 = principal (négatif), c2 = sous-agent réussi (positif), c3 = skill (positif)
VALIDE = {"version": "1.0", "findings": [
    {"cible_id": "c1", "type": "erreur", "categorie": "outils", "suggestions": ["VERIFIER_PREREQUIS"],
     "severite": "moyenne", "confiance": 0.8}]}


def avec(**champs):
    r = copy.deepcopy(VALIDE)
    r["findings"][0].update(champs)
    return json.dumps(r)


class TestReponsesMalformees(unittest.TestCase):
    def accepter(self, texte, ex=EX1):
        return fnd.controler(fnd.lire_reponse(texte), ex.dossier)

    def rejeter(self, texte, ex=EX1):
        with self.assertRaises(ErreurValidation):
            self.accepter(texte, ex)

    def test_reponse_valide(self):
        self.assertEqual(len(self.accepter(json.dumps(VALIDE))), 1)

    def test_bloc_de_code_accepte(self):
        self.assertEqual(len(self.accepter("```json\n" + json.dumps(VALIDE) + "\n```")), 1)

    def test_formes_rejetees(self):
        cas = {
            "vide": "",
            "pas du json": "Je ne sais pas.",
            "tronqué": json.dumps(VALIDE)[:-3],
            "texte avant": "Voici : " + json.dumps(VALIDE),
            "texte après": json.dumps(VALIDE) + "\nVoilà.",
            "deux objets": json.dumps(VALIDE) + json.dumps(VALIDE),
            "tableau": json.dumps(VALIDE["findings"]),
            "clé racine en trop": json.dumps({**VALIDE, "commentaire": "x"}),
            "version": json.dumps({**VALIDE, "version": "2.0"}),
            "version nombre": json.dumps({**VALIDE, "version": 1.0}),
            "findings absent": json.dumps({"version": "1.0"}),
            "clé en double": '{"version": "1.0", "version": "1.0", "findings": []}',
            "NaN": avec(confiance=float("nan")).replace("NaN", "NaN"),
            "champ en trop": avec(explication="pytest a échoué dans /home/dev"),
            "type inconnu": avec(type="incident"),
            "catégorie inconnue": avec(categorie="securite"),
            "texte libre en suggestion": avec(suggestions=["Ajouter un exemple au skill"]),
            "code shell en suggestion": avec(suggestions=["rm -rf /"]),
            "suggestions vides": avec(suggestions=[]),
            "trop de suggestions": avec(suggestions=["AJOUTER_EXEMPLE", "LIMITER_ITERATIONS", "REDUIRE_CONTEXTE",
                                                      "VERIFIER_PREREQUIS"]),
            "suggestion en double": avec(suggestions=["AJOUTER_EXEMPLE", "AJOUTER_EXEMPLE"]),
            "sévérité inconnue": avec(severite="haute"),
            "confiance > 1": avec(confiance=1.5),
            "confiance négative": avec(confiance=-0.1),
            "confiance en texte": avec(confiance="0.8"),
            "confiance booléenne": avec(confiance=True),
            "cible inconnue": avec(cible_id="c9"),
            "cible_id avec saut de ligne": avec(cible_id="c1\n"),
            "cible_id libre": avec(cible_id="qa-test-cases"),
            "constat non objet": json.dumps({"version": "1.0", "findings": ["erreur"]}),
            "info sur une erreur": avec(severite="info"),
            "code de bon coup sur une erreur": avec(suggestions=["CONSERVER_PRATIQUE"]),
        }
        for nom, texte in cas.items():
            with self.subTest(nom):
                self.rejeter(texte)

    def test_trop_de_constats(self):
        f = VALIDE["findings"][0]
        combos = [(t, c) for t in ("erreur", "amelioration") for c in ("outils", "instructions", "contexte",
                                                                       "validation", "performance", "interaction",
                                                                       "permissions")]
        trop = {"version": "1.0", "findings": [{**f, "type": t, "categorie": c} for t, c in combos[:13]]}
        self.rejeter(json.dumps(trop))

    def test_regles_semantiques(self):
        d = VALIDE["findings"][0]
        doublon = {"version": "1.0", "findings": [d, d]}
        self.rejeter(json.dumps(doublon))
        quatre = {"version": "1.0", "findings": [{**d, "categorie": c} for c in ("outils", "instructions", "contexte", "validation")]}
        self.rejeter(json.dumps(quatre))
        bon_coup_sans_indice = {"version": "1.0", "findings": [{**d, "type": "bon_coup", "severite": "info",
                                                                 "suggestions": ["CONSERVER_PRATIQUE"]}]}
        self.rejeter(json.dumps(bon_coup_sans_indice))  # c1 de la session 1 n'a aucun indice positif
        bon_coup_ok = {"version": "1.0", "findings": [{**d, "cible_id": "c2", "type": "bon_coup", "severite": "info",
                                                        "suggestions": ["PARTAGER_PRATIQUE"]}]}
        self.assertEqual(len(self.accepter(json.dumps(bon_coup_ok), EX2)), 1)
        bon_coup_moyen = copy.deepcopy(bon_coup_ok)
        bon_coup_moyen["findings"][0]["severite"] = "moyenne"
        self.rejeter(json.dumps(bon_coup_moyen), EX2)
        bon_coup_correctif = copy.deepcopy(bon_coup_ok)
        bon_coup_correctif["findings"][0]["suggestions"] = ["AJOUTER_EXEMPLE"]
        self.rejeter(json.dumps(bon_coup_correctif), EX2)
        erreur_sans_signal = {"version": "1.0", "findings": [{**d, "cible_id": "c2"}]}
        self.rejeter(json.dumps(erreur_sans_signal), EX2)

    def test_confiance_basse_filtree(self):
        self.assertEqual(self.accepter(avec(confiance=0.3)), [])

    def test_reponse_vide_acceptee(self):
        self.assertEqual(self.accepter('{"version": "1.0", "findings": []}'), [])


class TestExemplesDuSkill(unittest.TestCase):
    def test_exemples_conformes(self):
        texte = (aides.RACINE / "SKILL.md").read_text(encoding="utf-8")
        blocs = re.findall(r"Dossier :\n\n```json\n(.*?)\n```\n\nRéponse :\n\n```json\n(.*?)\n```", texte, re.S)
        self.assertEqual(len(blocs), 3)
        for dossier_txt, reponse_txt in blocs:
            dossier = json.loads(dossier_txt)
            valider_def(dossier, "dossier.schema.json")
            fnd.controler(fnd.lire_reponse(reponse_txt), dossier)


class TestJsonEtSchema(unittest.TestCase):
    def test_json_strict(self):
        for texte in ('{"a": NaN}', '{"a": Infinity}', '{"a": 1, "a": 2}', "x" * 300_000):
            with self.assertRaises(ErreurValidation):
                charger_json_strict(texte)

    def test_mot_cle_non_pris_en_charge(self):
        from retro.validation import _verifier_mots_cles

        with self.assertRaises(ValueError):
            _verifier_mots_cles({"type": "string", "format": "email"}, "#")

    def test_motif_ancre_refuse_saut_de_ligne(self):
        with self.assertRaises(ErreurValidation):
            valider("c1\n", {"type": "string", "pattern": "^c[0-9]$"})

    def test_entier_booleen_refuse(self):
        with self.assertRaises(ErreurValidation):
            valider(True, {"type": "integer"})


class TestConstat(unittest.TestCase):
    def constat(self):
        jugements = fnd.controler(json.loads(json.dumps(VALIDE)), EX1.dossier)
        return fnd.assembler(jugements, EX1, cle=b"k" * 32, id_session=S1, dev="0" * 32, cfg=CFG, version_skill="0.1.0",
                             quand=datetime(2026, 12, 11, tzinfo=timezone.utc),
                             repli=datetime(2026, 12, 1, tzinfo=timezone.utc))[0]

    def test_constat_assemble_conforme(self):
        c = self.constat()
        self.assertEqual(c["cible"]["nom"], "qa-test-cases")
        self.assertRegex(c["session"], r"^[0-9a-f]{32}$")
        self.assertNotEqual(c["session"], S1)
        self.assertEqual(c["fin_session"], "2026-12-01T14:00:59Z")  # updated_at de workspace.yaml
        self.assertEqual(c["compteurs"]["echecs_outils"], 3)

    def test_constats_alteres_rejetes(self):
        alterations = {
            "équipe hors liste": lambda c: c.update(equipe="inconnue"),
            "nom hors catalogue": lambda c: c["cible"].update(nom="outil-interne"),
            "propriété en trop": lambda c: c.update(note="texte"),
            "sha en majuscules": lambda c: c["cible"].update(sha256="A" * 64),
            "date sans Z": lambda c: c.update(debut_session="2026-12-01T14:00:00+00:00"),
            "pseudonyme brut": lambda c: c.update(session=S1),
            "compteur négatif": lambda c: c["compteurs"].update(tokens=-1),
            "compteur en trop": lambda c: c["compteurs"].update(lignes_modifiees=3),
            "indice inconnu": lambda c: c.update(indices=["CHEMIN_HOME_DEV"]),
        }
        for nom, alterer in alterations.items():
            with self.subTest(nom):
                c = self.constat()
                alterer(c)
                with self.assertRaises(ErreurValidation):
                    fnd.valider_constat(c, CFG)


if __name__ == "__main__":
    unittest.main()
