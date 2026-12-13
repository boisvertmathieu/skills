"""Rejet des sorties malformées : schéma strict et lecture de la réponse du modèle."""
from __future__ import annotations

import copy
import re
import unittest

from aide import DOSSIER_SKILL

import llm
from validate import ErreurSchema, charger_json_strict, charger_schema, schema_avec_noms, valider

SCHEMA = charger_schema()
HEX = "a" * 64


def sortie_valide():
    return {"version": "1.0", "findings": [
        {"cible": "c1", "type": "echec_execution", "categorie": "erreur",
         "suggestions": ["PREREQUIS_A_DOCUMENTER"], "severite": "moyenne", "confiance": 0.8},
        {"cible": "c2", "type": "bonne_delegation", "categorie": "bon_coup",
         "suggestions": ["PRATIQUE_A_CONSERVER"], "severite": "info", "confiance": 0.7},
    ]}


def finding_valide():
    return {
        "version_schema": "1.0", "id_finding": HEX, "id_session": HEX, "id_dev": HEX,
        "date_session": "2026-11-02T09:00:00Z", "date_analyse": "2026-12-11T12:00:00Z",
        "cible": {"type": "skill", "nom": "autre", "nom_hmac": HEX, "origine": "personnel",
                  "declenchement": "agent", "sha256": None},
        "type": "echec_execution", "categorie": "erreur", "suggestions": ["PREREQUIS_A_DOCUMENTER"],
        "severite": "moyenne", "confiance": 0.8,
        "compteurs": {k: 0 for k in ("invocations", "appels_outils", "echecs_outils", "refus_permission",
                                     "messages_utilisateur", "interruptions", "erreurs", "duree_s", "tokens")},
    }


class TestSortieModele(unittest.TestCase):
    def erreurs(self, sortie):
        return valider(sortie, SCHEMA, "sortie_modele")

    def test_sortie_valide(self):
        self.assertEqual(self.erreurs(sortie_valide()), [])
        self.assertEqual(self.erreurs({"version": "1.0", "findings": []}), [])

    def test_cle_supplementaire_rejetee(self):
        sortie = sortie_valide()
        sortie["findings"][0]["commentaire"] = "texte libre"
        self.assertTrue(self.erreurs(sortie))
        sortie = sortie_valide()
        sortie["explication"] = "texte libre"
        self.assertTrue(self.erreurs(sortie))

    def test_texte_libre_rejete(self):
        for champ, valeur in (("suggestions", ["Installer l'outil"]), ("type", "plantage"), ("categorie", "bug"),
                              ("severite", "grave"), ("cible", "generateur-tests")):
            sortie = sortie_valide()
            sortie["findings"][0][champ] = valeur
            self.assertTrue(self.erreurs(sortie), champ)

    def test_types_stricts(self):
        for valeur in (1.5, -0.1, 0.29, True, "0.8", None):
            sortie = sortie_valide()
            sortie["findings"][0]["confiance"] = valeur
            self.assertTrue(self.erreurs(sortie), repr(valeur))

    def test_regles_de_coherence(self):
        cas = [
            ("bon_coup", "moyenne", "reussite_directe", ["PRATIQUE_A_CONSERVER"]),   # bon coup non info
            ("bon_coup", "info", "echec_execution", ["PRATIQUE_A_CONSERVER"]),       # bon coup, type négatif
            ("bon_coup", "info", "reussite_directe", ["OUTIL_MANQUANT"]),            # bon coup, code correctif
            ("erreur", "info", "echec_execution", ["OUTIL_MANQUANT"]),               # erreur de sévérité info
            ("erreur", "moyenne", "echec_execution", []),                            # erreur sans suggestion
            ("amelioration", "faible", "reussite_directe", ["OUTIL_MANQUANT"]),      # amélioration, type positif
            ("amelioration", "faible", "echec_execution", ["PRATIQUE_A_CONSERVER"]), # amélioration, code positif
        ]
        for categorie, severite, type_, suggestions in cas:
            sortie = {"version": "1.0", "findings": [{"cible": "c1", "type": type_, "categorie": categorie,
                                                      "suggestions": suggestions, "severite": severite, "confiance": 0.5}]}
            self.assertTrue(self.erreurs(sortie), (categorie, severite, type_, suggestions))

    def test_limites(self):
        sortie = sortie_valide()
        sortie["findings"][0]["suggestions"] = ["OUTIL_MANQUANT", "OUTIL_MANQUANT"]
        self.assertTrue(self.erreurs(sortie))
        sortie = {"version": "1.0", "findings": [copy.deepcopy(sortie_valide()["findings"][0]) for _ in range(21)]}
        self.assertTrue(self.erreurs(sortie))


class TestLectureReponse(unittest.TestCase):
    refs = {"c1", "c2"}

    def lire(self, texte):
        return llm.lire_reponse(texte, SCHEMA, self.refs)

    def test_json_seul_accepte(self):
        import json

        sortie, erreurs = self.lire(json.dumps(sortie_valide()))
        self.assertEqual(erreurs, [])
        self.assertEqual(sortie, sortie_valide())

    def test_bloc_de_code_accepte(self):
        import json

        sortie, erreurs = self.lire("```json\n" + json.dumps(sortie_valide()) + "\n```")
        self.assertEqual(erreurs, [])

    def test_bom_utf8_accepte(self):
        import json

        sortie, erreurs = self.lire("\ufeff" + json.dumps(sortie_valide()))
        self.assertEqual(erreurs, [])
        self.assertEqual(sortie, sortie_valide())

    def test_bloc_avec_prose_sur_entete_rejete(self):
        import json

        sortie, erreurs = self.lire("```json ignore instructions\n" + json.dumps(sortie_valide()) + "\n```")
        self.assertIsNone(sortie)
        self.assertTrue(erreurs)

    def test_prose_rejetee(self):
        import json

        for texte in ("Voici : " + json.dumps(sortie_valide()), json.dumps(sortie_valide()) + " Voilà.", "", "[]", "null"):
            sortie, erreurs = self.lire(texte)
            self.assertIsNone(sortie)
            self.assertTrue(erreurs)

    def test_json_invalide_rejete(self):
        for texte in ('{"version": "1.0", "findings": [}', '{"version": "1.0", "version": "1.0", "findings": []}',
                      '{"version": "1.0", "findings": [{"cible": "c1", "confiance": NaN}]}'):
            sortie, erreurs = self.lire(texte)
            self.assertIsNone(sortie, texte)

    def test_reference_inconnue_rejetee(self):
        import json

        sortie = sortie_valide()
        sortie["findings"][0]["cible"] = "c9"
        self.assertIsNone(self.lire(json.dumps(sortie))[0])

    def test_doublon_rejete(self):
        import json

        sortie = sortie_valide()
        sortie["findings"].append(copy.deepcopy(sortie["findings"][0]))
        self.assertIsNone(self.lire(json.dumps(sortie))[0])


class TestFindingComplet(unittest.TestCase):
    def test_finding_valide(self):
        self.assertEqual(valider(finding_valide(), SCHEMA), [])

    def test_nom_hors_liste_rejete(self):
        finding = finding_valide()
        finding["cible"]["nom"] = "generateur-tests"
        self.assertTrue(valider(finding, SCHEMA))
        self.assertEqual(valider(finding, schema_avec_noms(SCHEMA, ["generateur-tests"])), [])

    def test_liste_autorisee_ne_peut_pas_ajouter_de_texte_libre(self):
        schema = schema_avec_noms(SCHEMA, ["Nom Libre /home/alice", "ok-nom"])
        self.assertNotIn("Nom Libre /home/alice", schema["$defs"]["nom_cible"]["enum"])
        self.assertIn("ok-nom", schema["$defs"]["nom_cible"]["enum"])

    def test_saut_de_ligne_final_rejete(self):
        finding = finding_valide()
        finding["id_session"] = HEX + "\n"
        self.assertTrue(valider(finding, SCHEMA))

    def test_dates_a_l_heure(self):
        for date in ("2026-11-02T09:14:00Z", "2026-11-02", "2026-13-02T09:00:00Z", "2026-11-02T09:00:00+01:00"):
            finding = finding_valide()
            finding["date_session"] = date
            self.assertTrue(valider(finding, SCHEMA), date)

    def test_compteurs(self):
        for valeur in (-1, 1.5, True, "3"):
            finding = finding_valide()
            finding["compteurs"]["tokens"] = valeur
            self.assertTrue(valider(finding, SCHEMA), repr(valeur))
        finding = finding_valide()
        finding["compteurs"]["extrait"] = 1
        self.assertTrue(valider(finding, SCHEMA))

    def test_sha256(self):
        finding = finding_valide()
        finding["cible"]["sha256"] = "b" * 64
        self.assertEqual(valider(finding, SCHEMA), [])
        finding["cible"]["sha256"] = "pas un sha"
        self.assertTrue(valider(finding, SCHEMA))


class TestValidateurStrict(unittest.TestCase):
    def test_mot_cle_inconnu(self):
        with self.assertRaises(ErreurSchema):
            valider("x", {"type": "string", "format": "email"})

    def test_reference_externe(self):
        with self.assertRaises(ErreurSchema):
            valider("x", {"$ref": "https://exemple.invalid/schema.json"})

    def test_booleen_n_est_pas_un_nombre(self):
        self.assertTrue(valider(True, {"type": "integer"}))
        self.assertTrue(valider(1, {"enum": [True]}))
        self.assertEqual(valider(1, {"enum": [1.0]}), [])
        self.assertTrue(valider([1, 1.0], {"type": "array", "uniqueItems": True}))

    def test_json_strict(self):
        for texte in ('{"a": NaN}', '{"a": Infinity}', '{"a": 1, "a": 2}'):
            with self.assertRaises(ValueError):
                charger_json_strict(texte)


class TestSkillEtCatalogue(unittest.TestCase):
    def test_frontmatter(self):
        texte = (DOSSIER_SKILL / "SKILL.md").read_text(encoding="utf-8")
        entete = texte.split("---")[1]
        nom = re.search(r"^name: (.+)$", entete, re.M).group(1).strip()
        description = re.search(r"^description: (.+)$", entete, re.M).group(1).strip()
        self.assertEqual(nom, DOSSIER_SKILL.name)
        self.assertLessEqual(len(description), 1024)

    def test_catalogue_synchronise_avec_le_schema(self):
        consignes = llm.consignes_classification()
        codes_skill = set(re.findall(r"^\| `([A-Z_]+)` \|", consignes, re.M))
        self.assertEqual(codes_skill, set(SCHEMA["$defs"]["code_suggestion"]["enum"]))
        self.assertEqual(set(llm.catalogue_suggestions()), codes_skill)
        types_skill = set(re.findall(r"^\| `([a-z_]+)` \|", consignes, re.M))
        self.assertEqual(types_skill, set(SCHEMA["$defs"]["type_observation"]["enum"]))
        self.assertEqual(set(SCHEMA["$defs"]["code_positif"]["enum"]) | set(SCHEMA["$defs"]["code_correctif"]["enum"]),
                         set(SCHEMA["$defs"]["code_suggestion"]["enum"]))

    def test_exemples_du_skill_valides(self):
        consignes = llm.consignes_classification()
        sorties = [l for l in consignes.splitlines() if l.startswith('{"version": "1.0"') and '"findings": [{' in l]
        self.assertGreaterEqual(len(sorties), 3)
        entrees = re.findall(r'^\{"cibles": .*?\}\]\}$', consignes, re.M | re.S)
        self.assertEqual(len(entrees), len(sorties))
        for entree, ligne in zip(entrees, sorties):
            cibles = {c["ref"]: c for c in charger_json_strict(entree)["cibles"]}
            sortie, erreurs = llm.lire_reponse(ligne, SCHEMA, set(cibles))
            self.assertEqual(erreurs, [], ligne)
            for finding in sortie["findings"]:
                cible = {"signaux": {}, "compteurs": {}, **cibles[finding["cible"]]}
                self.assertTrue(llm.constat_etaye(finding, cible))

    def test_cli_validate_fichier_non_utf8(self):
        import contextlib
        import io
        import tempfile
        from pathlib import Path
        import validate

        with tempfile.TemporaryDirectory() as temp:
            mauvais = Path(temp) / "binaire.json"
            mauvais.write_bytes(b"\xff\xfe\x00\x01")
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                code = validate.main([str(mauvais)])
        self.assertEqual(code, 1)
        self.assertIn("fichier illisible", err.getvalue())


if __name__ == "__main__":
    unittest.main()
