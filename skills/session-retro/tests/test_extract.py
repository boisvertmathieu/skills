"""Extracteur déterministe et lecture du format, sur les fixtures synthétiques."""
from __future__ import annotations

import json
import shutil
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from aide import FIXTURES, SESSION_A, SESSION_B, SESSION_C, TestAvecEnvironnement

import copilot_format
import extract


def lire(identifiant: str, racine: Path = FIXTURES, extraits: bool = False):
    session = next(s for s in copilot_format.lister_sessions(racine) if s.identifiant == identifiant)
    return copilot_format.lire_session(session, racine, extraits)


class TestLectureFormat(unittest.TestCase):
    def test_liste_les_trois_sessions(self):
        ids = [s.identifiant for s in copilot_format.lister_sessions(FIXTURES)]
        self.assertEqual(ids, [SESSION_A, SESSION_B, SESSION_C])

    def test_ligne_illisible_et_evenement_ephemere_ignores(self):
        lue = lire(SESSION_A)
        self.assertEqual(lue.lignes_illisibles, 1)
        self.assertNotIn("texte éphémère", json.dumps([f.champs for f in lue.faits], ensure_ascii=False))

    def test_texte_des_messages_non_conserve_par_defaut(self):
        for extraits in (False, True):
            lue = lire(SESSION_A, extraits=extraits)
            textes = [f.get("texte") for f in lue.faits if f.genre.startswith("message_")]
            self.assertEqual(any(textes), extraits)

    def test_outil_herite_du_contexte_de_demarrage(self):
        with tempfile.TemporaryDirectory() as temp:
            racine = Path(temp)
            dossier = racine / "session-state" / "test"
            dossier.mkdir(parents=True)
            evenements = [
                {"type": "subagent.started", "data": {"agentName": "task", "toolCallId": "x"}},
                {"type": "tool.execution_start", "agentId": "x", "data": {"toolCallId": "y", "toolName": "bash"}},
                {"type": "tool.execution_complete", "data": {"toolCallId": "y"}},
                {"type": "subagent.completed", "data": {"toolCallId": "x"}},
            ]
            (dossier / "events.jsonl").write_text("\n".join(map(json.dumps, evenements)), encoding="utf-8")
            cible, = extract.extraire(lire("test", racine)).cibles
            self.assertEqual(cible.compteurs["appels_outils"], 1)
            self.assertEqual(cible.compteurs["echecs_outils"], 0)
            self.assertEqual(cible.signaux["outils_indetermines"], 1)

    def test_session_terminee_par_shutdown(self):
        self.assertTrue(lire(SESSION_A).terminee)
        self.assertFalse(lire(SESSION_C).terminee)  # pas de shutdown : l'inactivité décidera

    def test_dates(self):
        self.assertEqual(
            copilot_format.lire_date("2026-11-02T09:14:03.120Z"),
            datetime(2026, 11, 2, 9, 14, 3, 120000, tzinfo=timezone.utc),
        )
        self.assertEqual(
            copilot_format.lire_date("2026-11-02T11:14:03+02:00"),
            datetime(2026, 11, 2, 9, 14, 3, tzinfo=timezone.utc),
        )
        self.assertEqual(copilot_format.lire_date(0), datetime(1970, 1, 1, tzinfo=timezone.utc))
        self.assertIsNone(copilot_format.lire_date("pas une date"))
        self.assertIsNone(copilot_format.lire_date(True))

    def test_index_session_store_en_lecture_seule(self):
        temp = Path(tempfile.mkdtemp())
        try:
            racine = temp / "home"
            shutil.copytree(FIXTURES, racine)
            base = sqlite3.connect(racine / "session-store.db")
            base.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, cwd TEXT, summary TEXT, created_at TEXT, updated_at TEXT)")
            base.execute("INSERT INTO sessions VALUES (?, '/secret', 'résumé', '2026-11-02 09:14:03', '2099-01-01 00:00:00')", (SESSION_A,))
            base.commit()
            base.close()
            avant = (racine / "session-store.db").read_bytes()
            session = next(s for s in copilot_format.lister_sessions(racine) if s.identifiant == SESSION_A)
            self.assertEqual(session.creation, datetime(2026, 11, 2, 9, 14, 3, tzinfo=timezone.utc))
            self.assertEqual(session.derniere_modification.year, 2099)
            self.assertEqual((racine / "session-store.db").read_bytes(), avant)
        finally:
            shutil.rmtree(temp)

    def test_serveurs_mcp_desactives_et_outils_refuses(self):
        arguments = copilot_format.arguments_analyse(
            FIXTURES, "fusion", "standard", "id", Path("/tmp/x"), Path("/tmp/u.json")
        )
        self.assertIn("--disable-builtin-mcps", arguments)
        for serveur in ("serveur-interne", "outils-locaux"):
            i = arguments.index(serveur)
            self.assertEqual(arguments[i - 1], "--disable-mcp-server")
        for famille in ("shell", "write", "read", "url", "memory"):
            self.assertIn(f"--deny-tool={famille}", arguments)
        self.assertIn("--excluded-tools=bash", arguments)
        self.assertIn("--no-custom-instructions", arguments)
        self.assertIn("--sync-session=off", arguments)
        self.assertEqual(arguments[arguments.index("--model") + 1], "fusion")
        self.assertEqual(arguments[arguments.index("--fusion-tier") + 1], "standard")
        self.assertNotIn("--allow-all", arguments)
        self.assertNotIn("--yolo", arguments)
        self.assertFalse([a for a in arguments if a.startswith("--allow-tool")])

    def test_niveau_fusion_absent_pour_un_autre_modele(self):
        arguments = copilot_format.arguments_analyse(FIXTURES, "autre-modele", "high", "id", Path("/x"), Path("/u"))
        self.assertNotIn("--fusion-tier", arguments)

    def test_defaut_modele_fusion_high(self):
        import config

        self.assertEqual(config.DEFAUTS["SESSION_RETRO_MODEL"], "fusion")
        self.assertEqual(config.DEFAUTS["SESSION_RETRO_FUSION_TIER"], "high")
        exemple = config.lire_fichier_env(FIXTURES.parents[2] / "config" / "config.example.env")
        self.assertEqual(exemple["SESSION_RETRO_MODEL"], "fusion")
        self.assertEqual(exemple["SESSION_RETRO_FUSION_TIER"], "high")
        arguments = copilot_format.arguments_analyse(
            FIXTURES, config.DEFAUTS["SESSION_RETRO_MODEL"], config.DEFAUTS["SESSION_RETRO_FUSION_TIER"],
            "id", Path("/tmp/x"), Path("/tmp/u.json"),
        )
        self.assertEqual(arguments[arguments.index("--model") + 1], "fusion")
        self.assertEqual(arguments[arguments.index("--fusion-tier") + 1], "high")

    def test_parent_tool_call_id_instance_et_erreurs_objet(self):
        with tempfile.TemporaryDirectory() as temp:
            racine = Path(temp)
            dossier = racine / "session-state" / "s1"
            dossier.mkdir(parents=True)
            evenements = [
                {"type": "subagent.started", "timestamp": "2026-11-02T10:00:00Z",
                 "data": {"agentName": "explore", "toolCallId": "tc1", "agentId": "inst-1"}},
                {"type": "subagent.started", "timestamp": "2026-11-02T10:00:01Z",
                 "data": {"agentType": "task", "toolCallId": "tc2", "agentId": "inst-2"}},
                {"type": "tool.execution_start", "timestamp": "2026-11-02T10:00:02Z",
                 "data": {"toolCallId": "o1", "toolName": "grep", "parentToolCallId": "tc1"}},
                {"type": "tool.execution_complete", "timestamp": "2026-11-02T10:00:03Z",
                 "data": {"toolCallId": "o1", "success": True, "parentToolCallId": "tc1"}},
                {"type": "tool.execution_complete", "timestamp": "2026-11-02T10:00:04Z", "agentId": "inst-2",
                 "data": {"toolCallId": "o2", "toolName": "bash", "success": False, "error": "unknown option --foo"}},
                {"type": "subagent.completed", "timestamp": "2026-11-02T10:00:05Z",
                 "data": {"agentId": "inst-1"}},
                {"type": "subagent.failed", "timestamp": "2026-11-02T10:00:06Z",
                 "data": {"agentId": "inst-2", "error": {"code": "ERR", "message": "No module named foo"}}},
                {"type": "session.shutdown", "timestamp": "2026-11-02T10:00:10Z", "data": {"shutdownType": "routine"}},
            ]
            (dossier / "events.jsonl").write_text("\n".join(map(json.dumps, evenements)), encoding="utf-8")
            lue = lire("s1", racine)
            self.assertEqual(lue.debut, datetime(2026, 11, 2, 10, 0, 0, tzinfo=timezone.utc))
            extraction = extract.extraire(lue)
            self.assertEqual(extraction.resume_session["faits_sans_agent_identifie"], 0)
            explore, task = extraction.cibles
            self.assertEqual((explore.nom, explore.compteurs["appels_outils"], explore.signaux["agents_termines"]), ("explore", 1, 1))
            self.assertEqual((task.nom, task.compteurs["echecs_outils"], task.compteurs["erreurs"]), ("task", 1, 1))
            self.assertEqual(task.signaux["option_invalide"], 1)
            self.assertEqual(task.signaux["dependance_manquante"], 1)

    def test_result_content_echec_subagent_run_id_et_bom(self):
        with tempfile.TemporaryDirectory() as temp:
            racine = Path(temp)
            dossier = racine / "session-state" / "s3"
            dossier.mkdir(parents=True)
            evenements = [
                {"type": "subagent.started", "timestamp": "2026-11-02T10:00:00Z",
                 "data": {"agentName": "explore", "subagentRunId": "run-1"}},
                {"type": "tool.execution_start", "timestamp": "2026-11-02T10:00:01Z",
                 "data": {"toolCallId": "t1", "subagentRunId": "run-1"}},
                {"type": "tool.execution_end", "timestamp": "2026-11-02T10:00:02Z",
                 "data": {"toolCallId": "t1", "toolName": "bash", "success": False,
                          "result": {"content": "bash: jq: command not found"}}},
                {"type": "assistant.usage", "timestamp": "2026-11-02T10:00:03Z", "subagentRunId": "run-1",
                 "data": {"input_tokens": 120, "output_tokens": 30}},
                {"type": "subagent.completed", "timestamp": "2026-11-02T10:00:04Z",
                 "data": {"subagentRunId": "run-1"}},
                {"type": "session.shutdown", "timestamp": "2026-11-02T10:00:05Z", "data": {"shutdownType": "routine"}},
            ]
            (dossier / "events.jsonl").write_text(
                "\ufeff" + "\n".join(map(json.dumps, evenements)), encoding="utf-8",
            )
            lue = lire("s3", racine)
            self.assertEqual(lue.lignes_illisibles, 0)
            cible, = extract.extraire(lue).cibles
            self.assertEqual(cible.compteurs["appels_outils"], 1)
            self.assertEqual(cible.compteurs["echecs_outils"], 1)
            self.assertEqual(cible.compteurs["tokens"], 150)
            self.assertEqual(cible.signaux["commande_introuvable"], 1)
            self.assertEqual(cible.signaux["agents_termines"], 1)
            usage = Path(temp) / "usage.json"
            usage.write_text('{"models":{"fusion":{"input_tokens":400,"output_tokens":100}}}', encoding="utf-8")
            self.assertEqual(copilot_format.tokens_usage(usage), 500)
            usage.write_text('{"totalTokens": 777}', encoding="utf-8")
            self.assertEqual(copilot_format.tokens_usage(usage), 777)

    def test_tour_outils_sans_texte_ne_cree_pas_de_fausse_reponse(self):
        with tempfile.TemporaryDirectory() as temp:
            racine = Path(temp)
            dossier = racine / "session-state" / "s2"
            dossier.mkdir(parents=True)
            evenements = [
                {"type": "skill.invoked", "timestamp": "2026-11-02T10:00:00Z", "data": {"name": "s"}},
                {"type": "assistant.message", "timestamp": "2026-11-02T10:00:01Z",
                 "data": {"content": "", "toolRequests": [{"toolCallId": "t1", "name": "bash"}]}},
                {"type": "tool.execution_start", "timestamp": "2026-11-02T10:00:02Z",
                 "data": {"toolCallId": "t1", "toolName": "bash"}},
                {"type": "tool.execution_complete", "timestamp": "2026-11-02T10:00:03Z",
                 "data": {"toolCallId": "t1", "success": True}},
                {"type": "user.message", "timestamp": "2026-11-02T10:00:04Z", "data": {"content": "continue"}},
                {"type": "session.shutdown", "timestamp": "2026-11-02T10:00:05Z", "data": {"shutdownType": "routine"}},
            ]
            (dossier / "events.jsonl").write_text("\n".join(map(json.dumps, evenements)), encoding="utf-8")
            for extraits in (False, True):
                cible, = extract.extraire(lire("s2", racine, extraits=extraits), extraits=extraits).cibles
                genres = [e["e"] for e in cible.chronologie]
                self.assertNotIn("reponse_finale", genres)
                self.assertNotIn("reaction_utilisateur", genres)
                self.assertIn("message_utilisateur", genres)


class TestReprises(TestAvecEnvironnement):
    def journal(self, *evenements):
        maintenant = datetime.now(timezone.utc).isoformat()
        journal = self.racine / "session-state" / SESSION_B / "events.jsonl"
        lignes = [json.dumps({"timestamp": maintenant, **e}) for e in evenements]
        journal.write_text("\n".join(lignes), encoding="utf-8")
        return lire(SESSION_B, self.racine)

    def test_resultats_dans_le_contexte_du_lancement_meme_si_ordre_inverse(self):
        lue = self.journal(
            {"type": "skill.invoked", "data": {"name": "a"}},
            {"type": "tool.execution_start", "data": {"toolCallId": "1", "toolName": "bash"}},
            {"type": "skill.invoked", "data": {"name": "b"}},
            {"type": "tool.execution_start", "data": {"toolCallId": "2", "toolName": "bash"}},
            {"type": "tool.execution_complete", "data": {"toolCallId": "2", "success": True}},
            {"type": "tool.execution_complete", "data": {"toolCallId": "1", "success": False}},
            {"type": "session.shutdown"},
        )
        a, b = extract.extraire(lue).cibles
        self.assertEqual([c.compteurs["appels_outils"] for c in (a, b)], [1, 1])
        self.assertEqual([c.compteurs["echecs_outils"] for c in (a, b)], [1, 0])

    def test_appels_paralleles_du_meme_outil_ne_sont_pas_des_reprises(self):
        for succes in (True, False):
            lue = self.journal(
                {"type": "skill.invoked", "data": {"name": "a"}},
                {"type": "tool.execution_start", "data": {"toolCallId": "1", "toolName": "bash"}},
                {"type": "tool.execution_start", "data": {"toolCallId": "2", "toolName": "bash"}},
                {"type": "tool.execution_complete", "data": {"toolCallId": "1", "success": False}},
                {"type": "tool.execution_complete", "data": {"toolCallId": "2", "success": succes}},
            )
            cible, = extract.extraire(lue).cibles
            self.assertEqual(cible.signaux, {"serie_echecs_max": 1})

    def test_reprise_apres_fermeture(self):
        for activite in ({"type": "tool.execution_start", "data": {"toolCallId": "1"}}, {"type": "session.resume"}):
            lue = self.journal({"type": "skill.invoked", "data": {"name": "a"}},
                               {"type": "session.shutdown"}, activite)
            self.assertFalse(lue.terminee)
            bilan = extract.extraire(lue)
            self.assertEqual(bilan.resume_session["fin"], "inconnue")
            self.assertEqual(bilan.cibles[0].compteurs["appels_outils"], 0)
            self.lancer()
            self.assertNotIn(SESSION_B, self.etat_json()["sessions"])

    def test_reprise_sans_date_ou_ligne_incomplete_apres_ancienne_fermeture(self):
        lue = self.journal({"type": "session.shutdown", "timestamp": "2001-01-01T00:00:00Z"},
                           {"type": "session.resume", "timestamp": None})
        journal = self.racine / "session-state" / SESSION_B / "events.jsonl"
        self.assertFalse(lue.terminee)
        self.assertEqual(lue.derniere_activite, datetime.fromtimestamp(journal.stat().st_mtime, tz=timezone.utc))
        self.journal({"type": "session.shutdown", "timestamp": "2001-01-01T00:00:00Z"})
        with journal.open("a", encoding="utf-8") as fichier:
            fichier.write('\n{"type":')
        self.lancer()
        self.assertNotIn(SESSION_B, self.etat_json()["sessions"])

    def test_exclusion_des_evenements_ephemeres_et_outil_sans_fin(self):
        lue = self.journal(
            {"type": "skill.invoked", "data": {"name": "a"}},
            {"type": "tool.execution_start", "data": {"toolCallId": "1"}},
            {"type": "abort", "data": {"reason": "user_initiated"}},
            {"type": "session.shutdown"}, {"type": "session.resume", "ephemeral": True},
        )
        self.assertTrue(lue.terminee)
        cible, = extract.extraire(lue).cibles
        self.assertEqual(cible.signaux, {"outils_indetermines": 1, "interruptions_utilisateur": 1})


class TestExtracteur(unittest.TestCase):
    def test_session_a_cibles_et_compteurs(self):
        extraction = extract.extraire(lire(SESSION_A))
        self.assertEqual([(c.ref, c.type, c.nom) for c in extraction.cibles],
                         [("c1", "skill", "generateur-tests"), ("c2", "agent", "explore")])
        skill, agent = extraction.cibles
        self.assertEqual(skill.origine, "personnel")
        self.assertEqual(skill.declenchement, "agent")
        self.assertEqual(skill.signaux["serie_echecs_max"], 2)
        self.assertEqual(skill.compteurs, {
            "invocations": 1, "appels_outils": 2, "echecs_outils": 2, "refus_permission": 0,
            "messages_utilisateur": 1, "interruptions": 0, "erreurs": 0, "duree_s": 44, "tokens": 1500,
        })
        self.assertEqual(agent.origine, "integre")
        self.assertEqual(agent.compteurs["appels_outils"], 3)   # max(outils vus, totalToolCalls)
        self.assertEqual(agent.compteurs["tokens"], 650)        # totalTokens du sous-agent
        self.assertEqual(agent.compteurs["duree_s"], 42)        # durationMs du sous-agent
        self.assertEqual(agent.compteurs["messages_utilisateur"], 1)  # réaction après la fin
        self.assertEqual(extraction.resume_session["fin"], "normale")

    def test_session_b_sans_cible(self):
        self.assertEqual(extract.extraire(lire(SESSION_B)).cibles, [])

    def test_session_c_agent_personnalise_et_sous_agent_en_echec(self):
        extraction = extract.extraire(lire(SESSION_C))
        choisi, tache = extraction.cibles
        self.assertEqual((choisi.nom, choisi.origine, choisi.declenchement), ("revue-securite", "personnel", "utilisateur"))
        self.assertEqual(tache.signaux["agents_echoues"], 1)
        self.assertEqual(choisi.compteurs["refus_permission"], 1)
        self.assertEqual(choisi.compteurs["interruptions"], 1)
        self.assertEqual(choisi.compteurs["appels_outils"], 0)  # l'outil du sous-agent ne compte pas ici
        self.assertEqual((tache.nom, tache.origine), ("task", "integre"))
        self.assertEqual(tache.compteurs["echecs_outils"], 1)
        self.assertEqual(tache.compteurs["erreurs"], 1)
        self.assertEqual(tache.compteurs["appels_outils"], 2)
        self.assertEqual(extraction.resume_session["fin"], "inconnue")

    def test_deterministe(self):
        premier = json.dumps(extract.extraire(lire(SESSION_A)).digest(), sort_keys=True)
        second = json.dumps(extract.extraire(lire(SESSION_A)).digest(), sort_keys=True)
        self.assertEqual(premier, second)

    def test_chronologie_triee(self):
        for cible in extract.extraire(lire(SESSION_A)).cibles:
            temps = [e["t"] for e in cible.chronologie]
            self.assertEqual(temps, sorted(temps))

    def test_extraits_nettoyes(self):
        texte = json.dumps(extract.extraire(lire(SESSION_A, extraits=True), True).digest(True), ensure_ascii=False)
        texte += json.dumps(extract.extraire(lire(SESSION_C, extraits=True), True).digest(True), ensure_ascii=False)
        self.assertIn("pytest-gen", texte)
        for interdit in ("ghp_AAAA", "alice@example.com", "hunter2", "Sup3rS3cret", "AKIAABCDEFGHIJKLMNOP",
                         "sk-ABCDEFGH", "user:pa55", "/home/alice"):
            self.assertNotIn(interdit, texte)

    def test_sans_extraits(self):
        digest = extract.extraire(lire(SESSION_A), True).digest(extraits=False)
        for interdit in ("extrait", "pytest-gen", "generateur-tests", "bash", "explore", "grep"):
            self.assertNotIn(interdit, json.dumps(digest))

    def test_digest_borne(self):
        extraction = extract.extraire(lire(SESSION_A), True)
        [(complet, taille)] = extract.digests_bornes(extraction, True, 100000, 100000)
        self.assertIn("extrait", json.dumps(complet))
        lots = extract.digests_bornes(extraction, True, 250, 100000)
        self.assertEqual([c["ref"] for d, _ in lots for c in d["cibles"]], ["c1", "c2"])
        for reduit, taille_reduite in lots:
            self.assertLessEqual(taille_reduite, min(taille, 250))
            self.assertTrue(all("compteurs" in c for c in reduit["cibles"]))
        with self.assertRaises(extract.BudgetInsuffisant):
            extract.digests_bornes(extraction, True, 10, 100000)

    def test_nettoyer(self):
        self.assertEqual(extract.nettoyer("Bearer abcdefghijklmnop"), "Bearer [secret]")
        self.assertEqual(extract.nettoyer("Basic dXNlcjpwYXNzMTIz"), "Basic [secret]")
        self.assertEqual(extract.nettoyer("Authorization: Token mysecret12345"), "Authorization: [secret]")
        self.assertEqual(extract.nettoyer("Authorization: Bearer abc123"), "Authorization: [secret]")
        self.assertEqual(extract.nettoyer("api_key: 12345678"), "api_key: [secret]")
        self.assertEqual(extract.nettoyer("client_secret=supersecret"), "client_secret=[secret]")
        self.assertEqual(extract.nettoyer("GITHUB_TOKEN=mysecret12345"), "GITHUB_TOKEN=[secret]")
        self.assertEqual(extract.nettoyer("DB_PASSWORD=hunter2"), "DB_PASSWORD=[secret]")
        self.assertEqual(extract.nettoyer("OPENAI_API_KEY=mykey123456"), "OPENAI_API_KEY=[secret]")
        self.assertEqual(extract.nettoyer("AWS_SECRET_ACCESS_KEY=secretval99"), "AWS_SECRET_ACCESS_KEY=[secret]")
        self.assertEqual(extract.nettoyer('{"db_password": "hunter2"}'), '{"db_password": [secret]}')
        self.assertEqual(extract.nettoyer("https://mysecret123@internal-git/repo"), "https://[identifiants]@internal-git/repo")
        self.assertEqual(extract.nettoyer("ASIAABCDEFGHIJKLMNOP"), "[secret]")
        self.assertEqual(extract.nettoyer("glpat-abcdefghijklmnopqrst"), "[secret]")
        self.assertEqual(extract.nettoyer("npm_abcdefghijklmnopqrst"), "[secret]")
        self.assertEqual(extract.nettoyer("/mnt/c/Users/alice/code/app.py"), "~/code/app.py")
        self.assertEqual(extract.nettoyer(r"\\wsl.localhost\Ubuntu\home\alice\projet"), r"~\projet")
        self.assertEqual(extract.nettoyer("//wsl.localhost/Ubuntu/home/alice/projet"), "~/projet")
        self.assertEqual(extract.nettoyer("C:/Users/alice/code/app.py"), "~/code/app.py")
        self.assertIn("[cle_privee]", extract.nettoyer("-----BEGIN RSA PRIVATE KEY-----\nabc\n-----END RSA PRIVATE KEY-----"))
        self.assertEqual(len(extract.nettoyer("mot " * 300)), extract.LONGUEUR_EXTRAIT)
        self.assertEqual(extract.nettoyer("x" * 1000), "[valeur_longue]")


if __name__ == "__main__":
    unittest.main()
