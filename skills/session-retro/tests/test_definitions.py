"""Du journal au constat, sans données du poste ni appel au service Copilot."""
import json
import os
import unittest
from pathlib import Path
from unittest import mock

from aide import DOSSIER_TESTS, SESSION_A, SESSION_B, SESSION_C, TestAvecEnvironnement

import config
import copilot_format
import definitions
import extract
import llm
import session_retro


CORPUS = DOSSIER_TESTS / "fixtures/pertinence"


class TestPertinence(unittest.TestCase):
    def setUp(self):
        self.catalogue = definitions.Catalogue(CORPUS / "github", passages=False)
        self.sessions = {s.identifiant: s for s in copilot_format.lister_sessions(CORPUS)}

    def extraire(self, nom):
        session = copilot_format.lire_session(self.sessions[nom], CORPUS)
        return extract.extraire(session, catalogue=self.catalogue).digest()["cibles"]

    def test_rapprochement_et_version_sur_deux_reprises_similaires(self):
        with mock.patch.object(definitions, "_lire", wraps=definitions._lire) as lecture:
            courante, = self.extraire("a")
            ancienne, = self.extraire("d")
            self.assertEqual(lecture.call_count, 1)
        self.assertEqual(courante["signaux"], ancienne["signaux"])
        self.assertEqual(courante["definition"]["etat"], "identique")
        self.assertEqual(courante["definition"]["correspondances"], {"option_invalide": 5})
        self.assertEqual(ancienne["definition"]["etat"], "differente")
        self.assertFalse(ancienne["definition"]["correspondances"])
        self.assertEqual(courante["signaux"]["reprises_avec_issue"], 1)
        erreur = dict(type="echec_execution", categorie="erreur", suggestions=["COMMANDE_A_CORRIGER"])
        self.assertFalse(llm.constat_etaye(erreur, courante))
        self.assertTrue(llm.constat_etaye(dict(erreur, categorie="amelioration"), courante))
        self.assertFalse(llm.constat_etaye(dict(erreur, categorie="amelioration"), ancienne))

    def test_agent_et_skills_ne_partagent_ni_indices_ni_reussites(self):
        agent, = self.extraire("b")
        self.assertEqual(agent["definition"]["mentions"]["outils"], 3)
        self.assertEqual(agent["definition"]["correspondances"], {"option_invalide": 5})
        self.assertNotIn("reprises_avec_issue", agent["signaux"])
        boucle = dict(type="boucle_ou_repetition", categorie="erreur", suggestions=["CRITERES_ARRET_A_DEFINIR"])
        self.assertTrue(llm.constat_etaye(boucle, agent))
        self.assertFalse(llm.constat_etaye(dict(boucle, categorie="amelioration"), agent))
        self.assertFalse(llm.constat_etaye(dict(boucle, suggestions=["INSTRUCTIONS_CONTRADICTOIRES"]), agent))
        skill, autre_agent = self.extraire("c")
        self.assertFalse(llm.constat_etaye(boucle, skill))
        self.assertFalse(autre_agent["definition"]["correspondances"])
        for type_ in ("bonne_delegation", "reussite_directe", "autre"):
            self.assertFalse(llm.constat_etaye(dict(type=type_, categorie="bon_coup", suggestions=[]), autre_agent))


class TestDefinitions(TestAvecEnvironnement):
    def setUp(self):
        super().setUp()
        self.github = self.temp / ".github"
        self.skill = self.github / "skills/generateur-tests/SKILL.md"
        self.agent = self.github / "agents/revue-securite.agent.md"
        self.skill.parent.mkdir(parents=True)
        self.agent.parent.mkdir()
        self.skill.write_text("\ufeff---\nname: generateur-tests\ndescription: DonnéePrivée token=test123\n---\n"
                              "Prérequis : installer pytest-gen avant le test.\n", encoding="utf-8")
        self.agent.write_text("tools: [read]\nVérifier les permissions.\n", encoding="utf-8")

    def cible(self, session=SESSION_A):
        sortie = self.lancer("--digest", session)
        self.assertEqual(sortie["code"], 0, sortie["stderr"])
        return json.loads(sortie["stdout"])["digest"]["cibles"][0]

    def test_racine_par_defaut_et_deux_formats_agent(self):
        with mock.patch.dict(os.environ, {"HOME": str(self.temp)}):
            del os.environ["SESSION_RETRO_GITHUB_HOME"]
            self.assertEqual(config.charger().chemin("SESSION_RETRO_GITHUB_HOME"), self.github)
            self.assertEqual(self.cible()["definition"]["correspondances"]["prerequis_cite"], 5)
            self.assertEqual(self.cible(SESSION_C)["definition"]["mentions"], {"permissions": 2, "outils": 1,
                                                                            "verification": 2})
            court = self.agent.with_name("revue-securite.md")
            court.write_text("Arrêt au second échec.", encoding="utf-8")
            self.assertEqual(self.cible(SESSION_C)["definition"], {"etat": "ambigue"})
            self.agent.unlink()
            self.assertEqual(self.cible(SESSION_C)["definition"]["mentions"], {"arret": 1})

    def test_extraits_de_session_et_definitions_actifs_par_defaut(self):
        with mock.patch.dict(os.environ), mock.patch.object(
                llm, "appeler_copilot", wraps=llm.appeler_copilot) as appel:
            del os.environ["SESSION_RETRO_DEFINITION_EXCERPTS"]
            del os.environ["SESSION_RETRO_EXCERPTS"]
            for session, texte in ((SESSION_A, "DonnéePrivée"), (SESSION_C, "Vérifier les permissions.")):
                resultat = self.lancer("--dry-run", "--session", session)
                self.assertEqual(resultat["code"], 0, resultat["stderr"])
                resume = appel.call_args.args[0].rsplit("```json\n", 1)[1].split("\n```", 1)[0]
                cible = json.loads(resume)["cibles"][0]
                self.assertIn(texte, " ".join(cible["definition"]["passages"]))
                self.assertTrue(any(e.get("extrait") for e in cible["chronologie"]))
                for interdit in ("test123", "hunter2", "Sup3rS3cret", "alice@example.com", "ghp_AAAA"):
                    self.assertNotIn(interdit, resume)
                self.assertNotIn(texte, resultat["stdout"])
            (self.config / "config.env").write_text("SESSION_RETRO_DEFINITION_EXCERPTS=0\n", encoding="utf-8")
            cible = self.cible()
            self.assertNotIn("passages", cible["definition"])
            self.assertTrue(any(e.get("extrait") for e in cible["chronologie"]))
            self.assertIn("Passages de définitions transmis à Copilot : non", self.lancer("--status")["stdout"])

    def test_zero_et_valeurs_inconnues_ne_transmettent_aucun_passage(self):
        for valeur in ("0", "", "true"):
            with mock.patch.dict(os.environ, {"SESSION_RETRO_DEFINITION_EXCERPTS": valeur,
                                              "SESSION_RETRO_EXCERPTS": "copilot"}):
                cible = self.cible()
                self.assertNotIn("passages", cible["definition"])
                self.assertNotIn("DonnéePrivée", json.dumps(cible, ensure_ascii=False))
                self.assertTrue(any(e["e"] == "demande_initiale" for e in cible["chronologie"]))

    def test_extraits_independants_et_jamais_dans_les_sorties_ou_etat(self):
        with mock.patch.object(llm, "appeler_copilot", wraps=llm.appeler_copilot) as appel:
            self.lancer("--dry-run", "--session", SESSION_A)
            prompt = appel.call_args.args[0]
            self.assertIn("prerequis_cite", prompt)
            for interdit in ("DonnéePrivée", "test123", "pytest-gen", str(self.github), "generateur-tests"):
                self.assertNotIn(interdit, prompt)
        with mock.patch.dict(os.environ, {"SESSION_RETRO_DEFINITION_EXCERPTS": "copilot"}):
            cible = self.cible()
            self.assertFalse(any("extrait" in e for e in cible["chronologie"]))
            passages = " ".join(cible["definition"]["passages"])
            self.assertIn("DonnéePrivée", passages)
            self.assertNotIn("test123", passages)
            rapport = self.lancer("--rapport", "--session", SESSION_A)["stdout"]
            self.assertIn("commande_introuvable L5", rapport)
            self.assertIn("contenu différent", rapport)
            charge = self.lancer("--dry-run", "--session", SESSION_A)["stdout"]
            self.lancer("--session", SESSION_A)
            etat = "".join(p.read_text(encoding="utf-8") for p in self.etat.rglob("*.json"))
            for interdit in ("DonnéePrivée", "test123", "pytest-gen", str(self.github)):
                self.assertNotIn(interdit, rapport + charge + etat)
            for interdit in ("prerequis_cite", "correspondances", "passages", "differente"):
                self.assertNotIn(interdit, charge + etat)

    def test_echec_de_lecture_n_empeche_pas_la_retro(self):
        self.skill.unlink()
        self.assertEqual(self.cible()["definition"]["etat"], "absente")
        self.skill.symlink_to(self.config / "hmac.key")
        self.assertEqual(self.cible()["definition"]["etat"], "illisible")
        self.skill.unlink()
        self.skill.write_bytes(b"\xff")
        self.assertEqual(self.cible()["definition"]["etat"], "illisible")
        self.skill.write_bytes(b"a" * (definitions.MAX_OCTETS + 1))
        self.assertEqual(self.cible()["definition"]["etat"], "trop_grande")
        self.assertEqual(self.appels_copilot(), [])

    def test_homonymes_projet_plugin_et_chemins_non_fiables(self):
        fichier = self.racine / "session-state" / SESSION_B / "events.jsonl"
        for nom, source, chemin, etat in (
            ("../generateur-tests", "custom", str(self.skill), "hors_perimetre"),
            ("generateur-tests", "plugin", str(self.skill), "hors_perimetre"),
            ("generateur-tests", "project", "/projet/SKILL.md", "hors_perimetre"),
            ("generateur-tests", "custom", "/autre/SKILL.md", "autre_chemin"),
            ("generateur-tests", "project", str(self.skill), "actuelle"),
        ):
            fichier.write_text(json.dumps({"type": "skill.invoked", "data": {
                "name": nom, "source": source, "path": chemin}}), encoding="utf-8")
            self.assertEqual(self.cible(SESSION_B)["definition"]["etat"], etat)

    def test_budget_des_passages_diminue_avant_de_reporter_une_cible(self):
        self.skill.write_text("\n".join(["vérifier " + "mot " * 80] * 20), encoding="utf-8")
        disque = next(s for s in copilot_format.lister_sessions(self.racine) if s.identifiant == SESSION_A)
        session = copilot_format.lire_session(disque, self.racine)
        ext = extract.extraire(session, catalogue=definitions.Catalogue(self.github, True))
        self.assertTrue(ext.cibles[0].definition["passages"])
        limite = len(extract.json_compact(ext.digest()).encode()) - 500
        (digest, _), = extract.digests_bornes(ext, False, 20_000, limite)
        self.assertEqual(len(digest["cibles"]), 2)
        self.assertNotIn("passages", digest["cibles"][0]["definition"])
        self.assertLessEqual(len(extract.json_compact(digest).encode()), limite)

    def test_synthese_compte_les_sessions_et_separe_les_cibles(self):
        execution = session_retro.Execution(config.charger(), True, 10, 50000, rapport=True)
        execution.cibles_vues = {("skill", "a"): 3, ("agent", "a"): 1}
        constat = dict(session="s1", cible_type="skill", cible_nom="a", categorie="erreur", type="echec_execution",
                       suggestions=["COMMANDE_A_CORRIGER"], severite="moyenne", confiance=0.8, signaux={},
                       compteurs={k: 0 for k in extract.COMPTEURS}, date_session="", cible_origine="personnel",
                       cible_declenchement="agent")
        execution.constats_locaux = [constat, dict(constat, type="boucle_ou_repetition"), dict(constat, session="s2"),
                                     dict(constat, cible_type="agent", severite="critique")]
        md = session_retro.formater_rapport_local(execution, 24)
        self.assertLess(md.index("agent:a"), md.index("skill:a"))
        self.assertIn("(2/3 sessions)", md)
        self.assertIn("(1/1 session)", md)
