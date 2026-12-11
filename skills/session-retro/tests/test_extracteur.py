"""Extracteur déterministe sur les fixtures synthétiques."""

import hashlib
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import aides  # noqa: F401  (chemins)
from aides import TOUS_LES_SECRETS, copier_fixtures
from generer_fixtures import S1, S2, S3, S4, S5
from retro import copilot_format as fmt
from retro.extracteur import categoriser_erreur, est_correction, extraire
from retro.validation import valider_def

CATALOGUE = {"qa-test-cases", "explore", "principal", "hors_catalogue"}


class BaseFixtures(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = copier_fixtures(Path(self.tmp.name))
        self.refs = {r.id: r for r in fmt.lister_sessions(self.home)}

    def tearDown(self):
        self.tmp.cleanup()

    def extraire(self, sid):
        session = fmt.lire_session(self.refs[sid])
        return session, extraire(session, self.home, catalogue=CATALOGUE, agents_integres={"explore"})

    @staticmethod
    def par_nom(ex, type_, nom):
        for cid, ctx in ex.cibles.items():
            if ctx.type == type_ and ctx.nom == nom:
                return cid, ctx, next(c for c in ex.dossier["cibles"] if c["cible_id"] == cid)
        raise AssertionError(f"cible {type_}/{nom} absente")


class TestDecouverte(BaseFixtures):
    def test_liste_les_sessions_et_ignore_les_dossiers_caches(self):
        self.assertEqual(set(self.refs), {S1, S2, S3, S4, S5})

    def test_ancien_format_a_plat(self):
        self.assertTrue(self.refs[S5].evenements.name.endswith(".jsonl"))
        _, ex = self.extraire(S5)
        self.assertEqual(ex.dossier["cibles"][0]["appels_outils"], 3)

    def test_ligne_tronquee_type_inconnu_et_checkpoint(self):
        session, ex = self.extraire(S4)
        self.assertEqual(session.lignes_invalides, 1)
        self.assertEqual(session.types_inconnus, 1)
        principal = ex.dossier["cibles"][0]
        self.assertEqual(principal["appels_outils"], 1, "un événement checkpoint ne doit pas être recompté")
        self.assertEqual(principal["erreurs"], {"delai_depasse": 1})
        self.assertEqual(ex.dossier["session"]["interruptions"], 1)
        self.assertIn("INTERRUPTION_UTILISATEUR", principal["indices"])

    def test_session_terminee(self):
        maintenant = datetime.now(timezone.utc)
        self.assertTrue(fmt.est_terminee(fmt.lire_session(self.refs[S1]), maintenant, 4))
        ouverte = fmt.lire_session(self.refs[S3])
        self.assertFalse(fmt.est_terminee(ouverte, maintenant, 4))
        self.assertTrue(fmt.est_terminee(ouverte, maintenant + timedelta(hours=5), 4))

    def test_workspace_yaml(self):
        ws = fmt.lire_workspace(self.refs[S1].workspace)
        self.assertEqual(ws["id"], S1)
        self.assertIn("updated_at", ws)


class TestSession1(BaseFixtures):
    def test_skill_qui_bute(self):
        _, ex = self.extraire(S1)
        _, ctx, c = self.par_nom(ex, "skill", "qa-test-cases")
        contenu = json.loads(self.refs[S1].evenements.read_text().splitlines()[3])["data"]["content"]
        self.assertEqual(ctx.sha256, hashlib.sha256(contenu.encode()).hexdigest())
        self.assertEqual((ctx.sha_statut, ctx.origine, ctx.declencheur), ("contenu_session", "projet", "agent"))
        self.assertEqual((c["appels_outils"], c["echecs_outils"], c["echecs_consecutifs_max"]), (4, 3, 3))
        self.assertEqual(c["relances_apres_echec"], 2)
        self.assertEqual(c["corrections_utilisateur"], 1)
        self.assertEqual(c["outils"], {"lecture": {"appels": 1, "echecs": 0}, "shell": {"appels": 3, "echecs": 3}})
        self.assertEqual(c["indices"], ["CORRECTION_UTILISATEUR", "ECHECS_REPETES"])
        self.assertGreater(c["duree_ms"], 0)

    def test_agent_principal(self):
        _, ex = self.extraire(S1)
        _, ctx, c = self.par_nom(ex, "agent", "principal")
        self.assertEqual((ctx.origine, ctx.declencheur, ctx.sha_statut), ("integre", "defaut", "integre"))
        self.assertEqual((c["appels_outils"], c["echecs_outils"], c["tokens"]), (6, 3, 22400))
        self.assertIn("TAUX_ECHEC_ELEVE", c["indices"])
        self.assertEqual(ex.dossier["session"]["tours_utilisateur"], 2)
        self.assertEqual(ex.version_copilot, "1.0.124")


class TestSession2(BaseFixtures):
    def test_delegation_reussie_vers_agent_personnel_hors_catalogue(self):
        _, ex = self.extraire(S2)
        sous_agents = [(cid, ctx) for cid, ctx in ex.cibles.items() if ctx.declencheur == "delegation"]
        self.assertEqual(len(sous_agents), 1)
        cid, ctx = sous_agents[0]
        fichier = self.home / "agents" / "revue-securite.agent.md"
        self.assertEqual(ctx.nom, "hors_catalogue")
        self.assertEqual((ctx.origine, ctx.sha_statut), ("personnel", "fichier_actuel"))
        self.assertEqual(ctx.sha256, hashlib.sha256(fichier.read_bytes()).hexdigest())
        c = next(x for x in ex.dossier["cibles"] if x["cible_id"] == cid)
        self.assertEqual((c["issue"], c["appels_outils"], c["duree_ms"], c["tokens"]), ("reussite", 3, 95000, 6000))
        self.assertEqual(c["indices"], ["PREMIER_ESSAI", "SANS_ECHEC"])

    def test_permission_refusee_sur_l_agent_principal(self):
        _, ex = self.extraire(S2)
        _, _, c = self.par_nom(ex, "agent", "principal")
        self.assertEqual((c["permissions_demandees"], c["permissions_refusees"]), (1, 1))
        self.assertIn("PERMISSION_REFUSEE", c["indices"])
        self.assertEqual(ex.dossier["session"]["tache"], "completee")

    def test_skill_hors_catalogue(self):
        _, ex = self.extraire(S2)
        skills = [ctx for ctx in ex.cibles.values() if ctx.type == "skill"]
        self.assertEqual([s.nom for s in skills], ["hors_catalogue"])
        self.assertEqual(skills[0].declencheur, "utilisateur")


class TestDossier(BaseFixtures):
    def test_dossiers_conformes_et_sans_texte(self):
        for sid in self.refs:
            _, ex = self.extraire(sid)
            valider_def(ex.dossier, "dossier.schema.json")
            texte = json.dumps(ex.dossier, ensure_ascii=False)
            self.assertNotIn("/", texte)
            for secret in TOUS_LES_SECRETS + ["qa-test-cases", "hors_catalogue", "principal", "modele-fictif"]:
                self.assertNotIn(secret, texte, f"{secret!r} dans le dossier de {sid}")


class TestAttribution(unittest.TestCase):
    def session(self, evenements):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        d = Path(tmp.name) / "session-state" / "s-test"
        d.mkdir(parents=True)
        lignes = [json.dumps({"type": t, "timestamp": f"2026-12-01T10:00:{i:02d}Z", "data": data, **env})
                  for i, (t, data, env) in enumerate(evenements)]
        (d / "events.jsonl").write_text("\n".join(lignes) + "\n")
        ref = fmt.lister_sessions(Path(tmp.name))[0]
        return extraire(fmt.lire_session(ref), Path(tmp.name), catalogue=CATALOGUE | {"mon-agent"},
                        agents_integres={"explore"})

    def test_agent_choisi_remplace_le_principal(self):
        ex = self.session([
            ("session.start", {"sessionId": "s", "startTime": "2026-12-01T10:00:00Z"}, {}),
            ("subagent.selected", {"agentName": "mon-agent", "agentDisplayName": "M", "tools": None}, {}),
            ("user.message", {"content": "go"}, {}),
            ("tool.execution_start", {"toolCallId": "a", "toolName": "bash"}, {}),
            ("tool.execution_complete", {"toolCallId": "a", "success": True}, {}),
            ("session.shutdown", {"shutdownType": "routine"}, {}),
        ])
        noms = {(c.nom, c.declencheur) for c in ex.cibles.values()}
        self.assertEqual(noms, {("mon-agent", "selection")})

    def test_agent_id_sans_parent_tool_call_id(self):
        ex = self.session([
            ("session.start", {"sessionId": "s", "startTime": "2026-12-01T10:00:00Z"}, {}),
            ("user.message", {"content": "go"}, {}),
            ("subagent.started", {"toolCallId": "t1", "agentName": "explore"}, {}),
            ("tool.execution_start", {"toolCallId": "x", "toolName": "grep"}, {"agentId": "inst-1"}),
            ("tool.execution_complete", {"toolCallId": "x", "success": False, "error": {"message": "ENOENT"}},
             {"agentId": "inst-1"}),
            ("subagent.failed", {"toolCallId": "t1", "agentName": "explore", "error": "boom"}, {}),
            ("session.shutdown", {"shutdownType": "error"}, {}),
        ])
        explore = next(c for c in ex.dossier["cibles"] if ex.cibles[c["cible_id"]].nom == "explore")
        self.assertEqual((explore["appels_outils"], explore["echecs_outils"], explore["issue"]), (1, 1, "echec"))
        self.assertEqual(explore["erreurs"], {"introuvable": 1})
        self.assertIn("INVOCATION_ECHOUEE", explore["indices"])
        self.assertEqual(ex.dossier["session"]["fin"], "erreur")
        self.assertIn("FIN_ANORMALE", ex.dossier["session"]["indices"])


class TestHeuristiques(unittest.TestCase):
    def test_categories_d_erreur(self):
        cas = {("", "Permission denied by user", None): "permission_refusee",
               ("", "No such file or directory", 2): "introuvable",
               ("", "Timed out after 600s", 124): "delai_depasse",
               ("", "exit status 1", 1): "commande_echouee",
               ("", "getaddrinfo ENOTFOUND", None): "reseau",
               ("", "SyntaxError: Unexpected token", None): "syntaxe",
               ("", "quelque chose", None): "autre"}
        for (code, message, sortie), attendu in cas.items():
            self.assertEqual(categoriser_erreur(code, message, sortie), attendu, message)

    def test_corrections(self):
        for texte in ("Non, c'est pas ça", "ça marche pas", "That's not what I asked", "revert this"):
            self.assertTrue(est_correction(texte), texte)
        for texte in ("Merci, parfait", "Ajoute un test", "nonobstant"):
            self.assertFalse(est_correction(texte), texte)


if __name__ == "__main__":
    unittest.main()
