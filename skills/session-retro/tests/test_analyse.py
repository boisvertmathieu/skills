"""Cas limites de l'attribution, des indices et du traitement par lots."""
import json
import os
import unittest
from unittest import mock

from aide import SESSION_A, SESSION_B, TestAvecEnvironnement

import extract
import llm
from modele import Fait, SessionLue


def fait(genre, agent=None, **champs):
    return Fait(genre, None, agent, champs)


def extraire(*faits):
    return extract.extraire(SessionLue("test", None, None, True, None, list(faits)))


class TestAttribution(unittest.TestCase):
    def test_succes_et_issue_dans_la_meme_invocation_uniquement(self):
        skill = fait("skill", nom="s")
        ok = fait("outil", nom="outil", succes=True, rang_fin=8)
        reponse = fait("message_assistant", rang=5)
        for faits in (
            [skill, ok, skill, reponse],
            [skill, reponse, ok],
            [skill, ok, reponse],  # lancé avant la réponse mais terminé après
            [fait("agent_debut", nom="a", appel="x"), fait("agent_fin", appel="x", succes=True, appels_outils=5)],
        ):
            cible, = extraire(*faits).digest()["cibles"]
            self.assertFalse(llm.constat_etaye(dict(type="reussite_directe", suggestions=[]), cible))

    def test_une_reprise_simple_ne_resout_pas_la_boucle_d_une_autre_invocation(self):
        skill = fait("skill", nom="s")
        echec = fait("outil", nom="bash", succes=False)
        ok = fait("outil", nom="bash", succes=True)
        reponse = fait("message_assistant")
        boucle = dict(type="boucle_ou_repetition", categorie="amelioration", suggestions=["CRITERES_ARRET_A_DEFINIR"])
        for faits, attendu in (([skill, echec, echec, skill, echec, ok, reponse], False),
                               ([skill, echec, echec, ok, reponse], True)):
            cible, = extraire(*faits).digest()["cibles"]
            self.assertEqual(llm.constat_etaye(boucle, cible), attendu)

    def test_agent_ferme_ne_recupere_pas_l_appel_encore_libre(self):
        for precedents in ([], [fait("outil", agent="a", succes=True)]):
            bilan = extraire(
                fait("agent_debut", appel="a", nom="premier"), fait("agent_debut", appel="b", nom="second"),
                *precedents, fait("agent_fin", appel="a", succes=True), fait("erreur", agent="a"),
                fait("outil", agent="instance-b", succes=True), fait("agent_fin", appel="b", succes=True),
            )
            self.assertEqual(bilan.resume_session["faits_sans_agent_identifie"], 1)
            self.assertEqual([c.compteurs["erreurs"] for c in bilan.cibles], [0, 0])
            self.assertEqual(bilan.cibles[1].compteurs["appels_outils"], 1)

    def test_resultat_incorrect_exige_une_reaction_dans_la_meme_invocation(self):
        agent = fait("agent_selection", nom="a")
        question = fait("message_utilisateur", texte="Calcule le total")
        reponse = fait("message_assistant", texte="42")
        correction = fait("message_utilisateur", texte="Le total est 43")
        debut = fait("agent_debut", nom="a", appel="x")
        constat = {"type": "resultat_incorrect", "suggestions": []}
        for faits, attendu in (
            ([agent, question], False), ([agent, question, reponse], False),
            ([agent, reponse, agent, question], False),
            ([agent, question, reponse, correction, reponse], True),
            ([fait("skill", nom="s"), reponse, correction], True),
            ([debut, fait("agent_fin", appel="x", succes=True), correction], True),
            ([debut, fait("agent_fin", appel="x", annule=True), question], False),
        ):
            with self.subTest(faits=faits):
                session = SessionLue("test", None, None, True, None, faits)
                bilan = extract.extraire(session, extraits=True)
                self.assertEqual(llm.constat_etaye(constat, bilan.digest(True)["cibles"][0]), attendu)
                self.assertFalse(llm.constat_etaye(constat, bilan.digest(False)["cibles"][0]))

    def test_skills_successifs_et_repetes_sans_double_compte(self):
        a, b = extraire(
            fait("skill", nom="a"), fait("outil", nom="x", succes=False),
            fait("skill", nom="a"), fait("outil", nom="x", succes=True), fait("usage", tokens=5),
            fait("skill", nom="b"), fait("outil", nom="x", succes=False), fait("usage", tokens=10),
            fait("message_utilisateur", automatique=True), fait("message_utilisateur"),
            fait("outil", nom="x", succes=False),
        ).cibles
        self.assertEqual(a.compteurs["invocations"], 2)
        self.assertEqual(a.compteurs["appels_outils"], 2)
        self.assertEqual(a.compteurs["echecs_outils"], 1)
        self.assertNotIn("reprises_reussies", a.signaux)  # deux occurrences distinctes
        self.assertEqual(b.compteurs["appels_outils"], 1)
        self.assertEqual([c.compteurs["tokens"] for c in (a, b)], [5, 10])
        self.assertEqual([c.compteurs["messages_utilisateur"] for c in (a, b)], [0, 1])

    def test_agents_paralleles_et_interruption_ciblee(self):
        bilan = extraire(
            fait("agent_selection", nom="principal"),
            fait("agent_debut", appel="x", nom="a"), fait("agent_debut", appel="y", nom="b"),
            fait("outil", agent="inconnu", succes=False), fait("erreur", agent="x"),
            fait("interruption", agent="y"), fait("agent_fin", appel="x", succes=True),
            fait("outil", agent="inconnu", succes=False), fait("agent_fin", appel="y", succes=True),
            fait("message_utilisateur"),
        )
        self.assertEqual(bilan.resume_session["faits_sans_agent_identifie"], 2)
        self.assertEqual([c.compteurs["erreurs"] for c in bilan.cibles], [0, 1, 0])
        self.assertEqual([c.compteurs["interruptions"] for c in bilan.cibles], [0, 0, 1])
        self.assertEqual([c.compteurs["messages_utilisateur"] for c in bilan.cibles], [1, 0, 0])
        self.assertTrue(all(c.compteurs["appels_outils"] == 0 for c in bilan.cibles))

    def test_pas_de_succes_invente_ni_de_fin_empruntee(self):
        a, b = extraire(
            fait("agent_debut", appel="a", nom="a"), fait("outil", agent="a", succes=None),
            fait("agent_debut", appel="b", nom="b"), fait("agent_fin", appel="b", succes=False, annule=True),
        ).cibles
        self.assertEqual(a.signaux, {"outils_indetermines": 1, "agents_sans_fin": 1})
        self.assertEqual(a.compteurs["echecs_outils"], 0)
        self.assertEqual(b.compteurs["interruptions"], 1)
        self.assertEqual(b.compteurs["erreurs"], 0)
        self.assertEqual(b.signaux, {"agents_annules": 1})

    def test_annulation_ou_interruption_non_attribuee_ne_prouve_pas_une_action_humaine(self):
        constat = {"type": "interruption_utilisateur", "suggestions": ["DECOUPER_LA_TACHE"]}
        for faits, attendu in (([], False), ([fait("interruption", agent="a")], False),
                               ([fait("interruption", agent="a", utilisateur=True)], True)):
            cible, = extraire(fait("agent_debut", nom="a", appel="a"), *faits,
                              fait("agent_fin", appel="a", annule=True)).digest()["cibles"]
            self.assertEqual(llm.constat_etaye(constat, cible), attendu)

    def test_indices_minimaux_cout_gain_et_issue(self):
        def accepte(type_, *faits, categorie="bon_coup", **compteurs):
            cible, = extraire(fait("skill", nom="a"), *faits).digest()["cibles"]
            cible["compteurs"].update(compteurs)
            return llm.constat_etaye({"type": type_, "categorie": categorie, "suggestions": []}, cible)

        ok = fait("outil", nom="o", succes=True)
        reponse = fait("message_assistant")
        for type_ in ("gain_efficacite", "reussite_directe", "autre"):
            self.assertFalse(accepte(type_))
            self.assertFalse(accepte(type_, ok))
            self.assertTrue(accepte(type_, ok, ok, reponse, duree_s=4))
        self.assertFalse(accepte("autre", categorie="erreur"))
        self.assertFalse(accepte("cout_excessif", categorie="erreur", duree_s=7200))
        self.assertTrue(accepte("cout_excessif", categorie="erreur", tokens=50000))

    def test_echecs_centraux_et_reprise_restent_visibles(self):
        ok = fait("outil", nom="outil-prive", succes=True)
        echec = fait("outil", nom="outil-prive", succes=False, texte="secret: command not found")
        cible, = extraire(fait("skill", nom="skill-prive"), *([ok] * 70), echec, echec, ok,
                          fait("permission", accordee=False), *([ok] * 80), fait("message_utilisateur")).cibles
        self.assertEqual(cible.signaux, {"serie_echecs_max": 2, "commande_introuvable": 2, "reprises_reussies": 1})
        digest = cible.digest(False, 4)
        self.assertEqual([e["e"] for e in digest["chronologie"]],
                         ["outil_echec", "permission_refusee", "message_utilisateur", "omis"])
        self.assertEqual(digest["chronologie"][-1]["n"], 153)
        self.assertEqual(digest["compteurs"]["appels_outils"], 153)
        self.assertNotIn("prive", json.dumps(digest))
        self.assertNotIn("secret", json.dumps(digest))

    def test_constats_etayes_par_la_bonne_cible(self):
        a, b = extraire(fait("skill", nom="a"), fait("permission", accordee=False),
                       fait("agent_debut", nom="b", appel="x"), fait("agent_fin", appel="x", succes=True),
                       fait("message_utilisateur", texte="correction")).digest()["cibles"]

        def etaye(type_, cible):
            return llm.constat_etaye({"type": type_, "suggestions": []}, cible)

        self.assertTrue(etaye("blocage_permission", a))
        self.assertFalse(etaye("blocage_permission", b))
        self.assertFalse(etaye("bonne_delegation", b))  # fin seule, aucune preuve du travail effectué
        self.assertFalse(etaye("bonne_delegation", a))
        self.assertFalse(etaye("reussite_directe", a))
        for type_ in ("interruption_utilisateur", "echec_execution", "boucle_ou_repetition", "resultat_incorrect",
                      "declenchement_inapproprie", "consigne_ignoree"):
            self.assertFalse(etaye(type_, b), type_)

    def test_indices_erreurs_etendus_locaux(self):
        messages = [
            ("unknown option --bad", "option_invalide"),
            ("flag provided but not defined: -foo", "option_invalide"),
            ("Error: No such option: --xyz", "option_invalide"),
            ("ModuleNotFoundError: No module named 'yaml'", "dependance_manquante"),
            ("Error [ERR_MODULE_NOT_FOUND]: Cannot find package 'zod'", "dependance_manquante"),
            ("ERROR: Could not find a version that satisfies the requirement foo", "dependance_manquante"),
            ("SyntaxError: unexpected token", "erreur_syntaxe"),
            ("IndentationError: unexpected indent", "erreur_syntaxe"),
            ("invalid syntax near line 12", "erreur_syntaxe"),
            ("Unexpected end of JSON input", "erreur_syntaxe"),
            ("HTTP 401 Unauthorized", "authentification_requise"),
            ("Bad credentials", "authentification_requise"),
            ("401 Unauthorized", "authentification_requise"),
            ("unauthenticated request", "authentification_requise"),
            ("token expired, please run gh auth login", "authentification_requise"),
            ("Connection refused ECONNREFUSED", "erreur_reseau"),
            ("getaddrinfo ENOTFOUND api.example.com", "erreur_reseau"),
            ("unable to get local issuer certificate", "erreur_reseau"),
            ("Temporary failure in name resolution", "erreur_reseau"),
            ("Error: socket hang up", "erreur_reseau"),
            ("connect ENETUNREACH 10.0.0.1", "erreur_reseau"),
            ("process exited with exit code 127", "commande_introuvable"),
            ("tool not found in PATH", "commande_introuvable"),
            ("sh: 1: pytest: not found", "commande_introuvable"),
            ("Operation not permitted", "acces_refuse"),
            ("FileNotFoundError: missing.yaml", "fichier_absent"),
            ("context deadline exceeded", "delai_depasse"),
        ]
        faits = [fait("skill", nom="s")] + [fait("outil", nom="bash", succes=False, texte=m) for m, _ in messages]
        # Non-faux-positifs : un numéro de ligne 127 ou 401 ne doit pas déclencher d'indice.
        faits.append(fait("outil", nom="bash", succes=False, texte="assertion failed at line 127 and 401"))
        cible, = extraire(*faits).cibles
        attendus = {}
        for _, indice in messages:
            attendus[indice] = attendus.get(indice, 0) + 1
        for indice, compte in attendus.items():
            self.assertEqual(cible.signaux.get(indice), compte, indice)

    def test_issue_preservee_apres_compression_chronologie(self):
        ok = fait("outil", nom="bash", succes=True)
        cible, = extraire(
            fait("skill", nom="s"), *([ok] * 25), fait("message_assistant"),
            fait("message_utilisateur"), fait("message_utilisateur"),
        ).cibles
        cible.compteurs["duree_s"] = 12
        reduit = cible.digest(False, 4)
        self.assertTrue(llm.constat_etaye({"type": "reussite_directe", "categorie": "bon_coup", "suggestions": []}, reduit))
        self.assertTrue(llm.constat_etaye({"type": "gain_efficacite", "categorie": "bon_coup", "suggestions": []}, reduit))

    def test_borner_prefere_reaction_avec_extrait(self):
        chronologie = [
            {"t": 1, "e": "skill_debut"},
            {"t": 2, "e": "reaction_utilisateur", "extrait": "ce résultat est faux"},
            {"t": 3, "e": "outil_ok"}, {"t": 4, "e": "outil_ok"}, {"t": 5, "e": "outil_ok"},
            {"t": 6, "e": "reaction_utilisateur"},
        ]
        reduit = extract._borner(chronologie, 4)
        self.assertTrue(any(e["e"] == "reaction_utilisateur" and e.get("extrait") for e in reduit))

    def test_origine_connue_preservee_entre_occurrences(self):
        a, b = extraire(
            fait("skill", nom="a", origine="personnel"), fait("skill", nom="a", origine="inconnue"),
            fait("skill", nom="b", origine="personnel"), fait("skill", nom="b", origine="projet"),
        ).cibles
        self.assertEqual(a.origine, "personnel")
        self.assertEqual(b.origine, "inconnue")

    def test_assistant_sans_content_coherent_avec_ou_sans_extraits(self):
        session = SessionLue("test", None, None, True, None, [
            fait("skill", nom="s"),
            fait("outil", nom="bash", succes=True),
            fait("message_assistant", texte="", a_texte=True),
        ])
        sans = extract.extraire(session, extraits=False).digest(False)["cibles"][0]
        avec = extract.extraire(session, extraits=True).digest(True)["cibles"][0]
        self.assertEqual(sans["signaux"].get("reponses_finales"), 1)
        self.assertEqual(avec["signaux"].get("reponses_finales"), 1)
        self.assertTrue(any(e["e"] == "reponse_finale" for e in avec["chronologie"]))

    def test_skill_sous_agent_non_ferme_par_message_principal_et_reaction_non_faussee(self):
        s1 = SessionLue("s1", None, None, True, None, [
            fait("agent_debut", nom="explore", appel="a1"),
            fait("skill", agent="a1", nom="sub-skill", origine="personnel", declenchement="agent"),
            fait("message_utilisateur", texte="message principal"),
            fait("outil", agent="a1", nom="grep", succes=False, texte="permission denied"),
            fait("agent_fin", nom="explore", appel="a1", succes=True),
        ])
        explore, sub_skill = extract.extraire(s1, extraits=True).cibles
        self.assertEqual((sub_skill.compteurs["appels_outils"], sub_skill.compteurs["echecs_outils"]), (1, 1))
        self.assertEqual(sub_skill.compteurs["messages_utilisateur"], 0)
        self.assertEqual(explore.compteurs["echecs_outils"], 1)

        s2 = SessionLue("s2", None, None, True, None, [
            fait("agent_debut", nom="explore", appel="a1"),
            fait("agent_fin", nom="explore", appel="a1", succes=True),
            fait("skill", nom="mon-skill", origine="personnel", declenchement="agent"),
            fait("message_assistant", texte="rapport", a_texte=True),
            fait("message_utilisateur", texte="ce rapport de mon-skill est faux"),
        ])
        exp2, mon_skill = extract.extraire(s2, extraits=True).cibles
        self.assertFalse(any(e["e"] == "reaction_utilisateur" for e in exp2.chronologie))
        self.assertTrue(any(e["e"] == "reaction_utilisateur" for e in mon_skill.chronologie))

    def test_horodatage_manquant_et_indice_401_precis(self):
        from datetime import datetime, timezone

        t0 = datetime(2026, 11, 2, 10, 0, 0, tzinfo=timezone.utc)
        t1 = datetime(2026, 11, 2, 10, 0, 10, tzinfo=timezone.utc)
        t2 = datetime(2026, 11, 2, 10, 0, 30, tzinfo=timezone.utc)
        session = SessionLue("t", t0, t2, True, None, [
            Fait("skill", t1, None, {"nom": "s"}),
            Fait("outil", t2, None, {"nom": "bash", "succes": False, "texte": "failed at line 401"}),
            Fait("outil", None, None, {"nom": "bash", "succes": False, "texte": "HTTP/1.1 403 Forbidden"}),
        ])
        cible, = extract.extraire(session).cibles
        self.assertEqual([e["t"] for e in cible.chronologie], [10, 30, 30])
        self.assertEqual(cible.signaux.get("authentification_requise"), 1)

    def test_agent_fin_direct_sans_outil_intermediaire_et_priorite_dependance(self):
        # Un seul sous-agent ouvert sans instance connue reçoit sa fin directe portant un agentId d'instance.
        bilan = extraire(
            fait("agent_debut", appel="tc1", nom="explore"),
            fait("agent_fin", appel="inst-99", nom="explore", succes=True, duree_ms=5000, tokens=300),
        )
        cible, = bilan.cibles
        self.assertEqual(cible.signaux, {"agents_termines": 1})
        self.assertEqual(cible.compteurs["duree_s"], 5)
        self.assertEqual(cible.compteurs["tokens"], 300)

        # Deux sous-agents ouverts en parallèle sans instance : ne jamais deviner sur agent_fin.
        paralleles = extraire(
            fait("agent_debut", appel="tc1", nom="a"),
            fait("agent_debut", appel="tc2", nom="b"),
            fait("agent_fin", appel="inst-inconnu", succes=True),
        )
        self.assertEqual([c.signaux for c in paralleles.cibles], [{"agents_sans_fin": 1}, {"agents_sans_fin": 1}])

        # Erreur Node/Python combinant Cannot find module et ENOENT -> dependance_manquante.
        dep, = extraire(
            fait("skill", nom="s"),
            fait("outil", nom="node", succes=False, texte="Error: Cannot find module 'zod' (ENOENT)"),
        ).cibles
        self.assertEqual(dep.signaux.get("dependance_manquante"), 1)
        self.assertNotIn("fichier_absent", dep.signaux)


class TestLots(TestAvecEnvironnement):
    def setUp(self):
        super().setUp()
        journal = self.racine / "session-state" / SESSION_B / "events.jsonl"
        evenements = []
        for i in range(23):
            evenements.extend([{"type": "skill.invoked", "data": {"name": f"prive-{i}"}},
                               {"type": "tool.execution_complete", "data": {"success": True}},
                               {"type": "assistant.message", "data": {}}])
        journal.write_text("\n".join(json.dumps(e) for e in evenements), encoding="utf-8")

    def test_toutes_les_cibles_une_seule_fois(self):
        sortie = self.lancer("--digest", SESSION_B)
        lots = json.loads(sortie["stdout"])["lots"]
        self.assertEqual([c["ref"] for lot in lots for c in lot["digest"]["cibles"]], [f"c{i}" for i in range(1, 24)])
        self.assertFalse(self.appels_copilot())
        resultat = self.lancer("--session", SESSION_B, "--max-sessions", "1")
        self.assertEqual(resultat["code"], 0, resultat["stderr"])
        self.assertEqual(len(self.appels_copilot()), 3)
        self.assertEqual(self.etat_json()["sessions"][SESSION_B]["findings"], 23)
        self.assertEqual(self.etat_json()["derniere_execution"]["bilan"]["tokens"], 3600)
        fichier, = (self.etat / "file").glob("*.json")
        lot = json.loads(fichier.read_text(encoding="utf-8"))
        self.assertEqual(len({f["id_finding"] for f in lot["findings"]}), 23)
        self.assertNotIn("prive-", json.dumps(lot))

    def test_budget_insuffisant_ne_demarre_pas_un_lot_partiel(self):
        self.lancer("--session", SESSION_B, "--max-tokens", "9000")
        self.assertFalse(self.appels_copilot())
        self.assertNotIn(SESSION_B, self.etat_json()["sessions"])
        self.assertEqual(self.etat_json()["derniere_execution"]["bilan"]["sessions_reportees"], 1)
        with mock.patch.dict(os.environ, {"SESSION_RETRO_MAX_TOKENS_SESSION": "1"}):
            self.assertEqual(self.lancer("--digest", SESSION_B)["code"], 2)
            self.lancer("--session", SESSION_B)
        self.assertFalse(self.appels_copilot())
        self.assertNotIn(SESSION_B, self.etat_json()["sessions"])

    def test_contradiction_au_deuxieme_lot_aucun_export_partiel(self):
        analyser = llm.analyser

        def simuler(*args, **kwargs):
            resultat = analyser(*args, **kwargs)
            if "c11" in args[1]:
                resultat.sortie["findings"][0].update(type="bonne_delegation")  # impossible pour un skill
            return resultat

        with mock.patch.object(llm, "analyser", side_effect=simuler):
            resultat = self.lancer("--session", SESSION_B)
        self.assertIn("non étayé", resultat["stderr"])
        self.assertIn("bonne_delegation/bon_coup", resultat["stderr"])
        self.assertEqual(self.etat_json()["sessions"][SESSION_B]["statut"], "echec")
        self.assertEqual(len(self.appels_copilot()), 2)
        self.assertFalse(list((self.etat / "file").glob("*.json")))

    def test_taille_en_octets_du_prompt_reel(self):
        with mock.patch.dict(os.environ, {"SESSION_RETRO_EXCERPTS": "copilot"}):
            digest = json.loads(self.lancer("--digest", SESSION_A)["stdout"])["digest"]
        consignes = llm.consignes_classification()
        budget = llm.octets_disponibles(consignes)
        reel = len(llm.construire_prompt(consignes, digest).encode())
        self.assertEqual(reel, llm.TAILLE_ARGUMENT_MAX - budget + len(extract.json_compact(digest).encode()))
