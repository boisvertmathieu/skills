"""Idempotence, file hors ligne, plafonds, verrou et exclusion des sessions d'analyse."""
from __future__ import annotations

import fcntl
import json
import os
import shutil
import unittest
from datetime import datetime, timezone
from unittest import mock

from aide import SESSION_A, SESSION_B, SESSION_C, CollecteurOtlp, TestAvecEnvironnement, port_ferme


def nb_logs(collecteur):
    return sum(len(c["resourceLogs"][0]["scopeLogs"][0]["logRecords"]) for c in collecteur.charges())


class TestIdempotence(TestAvecEnvironnement):
    def setUp(self):
        super().setUp()
        self.collecteur = CollecteurOtlp()
        self.patch_url = mock.patch.dict(os.environ, {"SESSION_RETRO_OTLP_ENDPOINT": self.collecteur.url})
        self.patch_url.start()

    def tearDown(self):
        self.patch_url.stop()
        self.collecteur.fermer()
        super().tearDown()

    def test_deuxieme_execution_ne_refait_rien(self):
        premier = self.lancer()
        self.assertEqual(premier["code"], 0, premier["stderr"])
        self.assertEqual(len(self.appels_copilot()), 2)  # sessions A et C ; B n'a pas de cible
        self.assertEqual(nb_logs(self.collecteur), 4)
        etat = self.etat_json()
        self.assertEqual(etat["sessions"][SESSION_A]["statut"], "analysee")
        self.assertEqual(etat["sessions"][SESSION_B]["statut"], "sans_cible")
        self.assertEqual(etat["sessions"][SESSION_C]["statut"], "analysee")
        self.assertEqual(len(etat["exportes"]), 4)

        second = self.lancer()
        self.assertEqual(second["code"], 0, second["stderr"])
        self.assertEqual(len(self.appels_copilot()), 2)
        self.assertEqual(nb_logs(self.collecteur), 4)
        self.assertEqual(list((self.etat / "file").glob("*.json")), [])

    def test_identifiants_de_findings_stables(self):
        def identifiants(charges):
            return sorted(a["value"]["stringValue"] for c in charges
                          for log in c["resourceLogs"][0]["scopeLogs"][0]["logRecords"]
                          for a in log["attributes"] if a["key"] == "session_retro.id_finding")

        self.lancer()
        premiers = self.collecteur.charges()
        ids = identifiants(premiers)
        self.assertEqual(len(ids), len(set(ids)))
        shutil.rmtree(self.etat)  # état perdu : la réanalyse redonne les mêmes identifiants
        self.lancer()
        self.assertEqual(identifiants(self.collecteur.charges()[len(premiers):]), ids)

    def test_hors_ligne_puis_reprise(self):
        with mock.patch.dict(os.environ, {"SESSION_RETRO_OTLP_ENDPOINT": port_ferme()}):
            resultat = self.lancer()
        self.assertEqual(resultat["code"], 0, resultat["stderr"])
        self.assertIn("export reporté", resultat["stderr"])
        self.assertEqual(len(list((self.etat / "file").glob("*.json"))), 2)
        self.assertEqual(self.etat_json()["sessions"][SESSION_A]["statut"], "analysee")
        self.assertEqual(self.etat_json()["exportes"], {})

        reprise = self.lancer()
        self.assertEqual(reprise["code"], 0, reprise["stderr"])
        self.assertEqual(len(self.appels_copilot()), 2)  # pas de nouvelle analyse
        self.assertEqual(nb_logs(self.collecteur), 4)
        self.assertEqual(list((self.etat / "file").glob("*.json")), [])

        self.lancer()
        self.assertEqual(nb_logs(self.collecteur), 4)

    def test_plafond_de_file_apres_envoi_et_non_avant(self):
        with mock.patch.dict(os.environ, SESSION_RETRO_QUEUE_MAX_FILES="1"):
            self.lancer()
        self.assertEqual(nb_logs(self.collecteur), 4)
        self.assertEqual(self.etat_json()["derniere_execution"]["bilan"]["lots_purges"], 0)

    def test_plafond_hors_ligne_et_expiration_visibles(self):
        with mock.patch.dict(os.environ, SESSION_RETRO_QUEUE_MAX_FILES="1", SESSION_RETRO_OTLP_ENDPOINT=port_ferme()):
            resultat = self.lancer()
        self.assertIn("plafond de fichiers", resultat["stderr"])
        self.assertEqual(self.etat_json()["derniere_execution"]["bilan"]["lots_purges"], 1)
        fichier, = (self.etat / "file").glob("*.json")
        os.utime(fichier, (1, 1))
        with mock.patch.dict(os.environ, SESSION_RETRO_QUEUE_MAX_FILES="-1"):
            self.assertEqual(self.lancer()["code"], 2)
        self.assertTrue(fichier.exists())
        self.assertIn("expiration", self.lancer()["stderr"])
        self.assertEqual(self.etat_json()["derniere_execution"]["bilan"]["lots_purges"], 1)
        self.assertFalse(fichier.exists())
        self.assertFalse(self.collecteur.requetes)

    def test_session_inconnue_ne_vide_pas_la_file(self):
        with mock.patch.dict(os.environ, SESSION_RETRO_OTLP_ENDPOINT="https://otlp.example.invalid"):
            self.lancer("--session", SESSION_A)
        for identifiant in ("introuvable", ""):
            resultat = self.lancer("--session", identifiant)
            self.assertEqual(resultat["code"], 1)
            self.assertIn("introuvable", resultat["stderr"])
        self.assertFalse(self.collecteur.requetes)
        self.assertEqual(len(self.appels_copilot()), 1)

    def test_reanalyse_forcee_rejetee_preserve_le_succes(self):
        self.lancer()
        avant = self.etat_json()["sessions"][SESSION_A]
        with mock.patch.dict(os.environ, FAKE_COPILOT_MODE="prose"):
            self.lancer("--session", SESSION_A)
        self.assertEqual(self.etat_json()["sessions"][SESSION_A], avant)
        self.lancer()
        self.assertEqual(len(self.appels_copilot()), 3)

    def test_erreur_serveur_temporaire_reprise(self):
        self.collecteur.codes = [503, 503]
        resultat = self.lancer()
        self.assertEqual(resultat["code"], 0, resultat["stderr"])
        self.assertEqual(nb_logs(self.collecteur), 2 * 2 + 4)  # deux tentatives refusées, puis tout passe
        self.assertEqual(list((self.etat / "file").glob("*.json")), [])

    def test_charge_refusee_mise_de_cote(self):
        self.collecteur.codes = [400]
        self.lancer()
        self.assertEqual(len(list((self.etat / "rejets").glob("*.json"))), 1)
        self.assertEqual(list((self.etat / "file").glob("*.json")), [])

    def test_rejet_partiel_sans_fausse_confirmation_ni_rejeu(self):
        self.collecteur.reponse = b'{"partialSuccess":{"rejectedLogRecords":"1","errorMessage":"prive"}}'
        resultat = self.lancer("--session", SESSION_A)
        self.assertIn("succès partiel", resultat["stderr"])
        self.assertNotIn("prive", resultat["stderr"])
        self.assertEqual(self.etat_json()["exportes"], {})
        self.assertEqual(len(list((self.etat / "rejets").glob("*.json"))), 1)
        self.lancer("--max-sessions", "0")
        self.assertEqual(len(self.collecteur.requetes), 1)

    def test_erreur_json_http_200_conserve_le_lot_sans_confirmation(self):
        self.collecteur.reponse = b'{"error":"ingestion failed"}'
        resultat = self.lancer("--session", SESSION_A)
        self.assertNotIn("ingestion failed", resultat["stderr"])
        self.assertEqual(self.etat_json()["exportes"], {})
        chemin, = (self.etat / "rejets").glob("*.json")
        self.assertEqual(len(json.loads(chemin.read_text(encoding="utf-8"))["findings"]), 2)

    def test_file_alteree_isolee_avant_serialisation(self):
        dossier = self.etat / "file"
        dossier.mkdir(parents=True)
        lots = ['{"findings":[null]}', '{"findings":[],"findings":[]}', '{"findings":[{"id_finding":[]}]}']
        for i, texte in enumerate(lots):
            (dossier / f"secret-{i}.json").write_text(texte, encoding="utf-8")
        resultat = self.lancer("--session", SESSION_A)
        self.assertEqual(resultat["code"], 0, resultat["stderr"])
        self.assertNotIn("secret-", resultat["stderr"])
        self.assertEqual(len(list((self.etat / "rejets").glob("*.json"))), len(lots))
        self.assertEqual(nb_logs(self.collecteur), 2)

    def test_dry_run_ne_marque_ni_n_envoie(self):
        resultat = self.lancer("--dry-run")
        self.assertEqual(resultat["code"], 0, resultat["stderr"])
        self.assertEqual(self.collecteur.requetes, [])
        etat = self.etat_json()
        self.assertEqual(etat["sessions"], {})
        self.assertEqual(etat["exportes"], {})
        self.assertEqual(len(etat["analyses"]), 2)  # sessions d'analyse créées : à exclure plus tard
        self.lancer()
        self.assertEqual(nb_logs(self.collecteur), 4)

    def test_plafond_de_sessions(self):
        self.lancer("--max-sessions", "1")
        self.assertEqual(len(self.appels_copilot()), 1)
        self.lancer("--max-sessions", "1")
        self.assertEqual(len(self.appels_copilot()), 2)
        self.lancer("--max-sessions", "1")
        self.assertEqual(len(self.appels_copilot()), 2)

    def test_plafond_de_tokens(self):
        resultat = self.lancer("--max-tokens", "100")
        self.assertEqual(self.appels_copilot(), [])
        self.assertIn("plafond de tokens", resultat["stderr"])
        self.assertNotIn(SESSION_A, self.etat_json()["sessions"])

    def test_verrou(self):
        self.etat.mkdir(parents=True, exist_ok=True)
        with open(self.etat / "session-retro.lock", "a+") as verrou:
            fcntl.flock(verrou.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            resultat = self.lancer()
        self.assertEqual(resultat["code"], 0)
        self.assertIn("autre exécution", resultat["stderr"])
        self.assertEqual(self.appels_copilot(), [])

    def test_session_d_analyse_exclue(self):
        identifiant = "44444444-4444-4444-8444-444444444444"
        dossier = self.racine / "session-state" / identifiant
        dossier.mkdir(parents=True)
        travail = self.etat / "travail" / identifiant
        evenements = [
            {"type": "session.start", "timestamp": "2026-11-02T10:00:00Z", "id": "1", "parentId": None,
             "data": {"sessionId": identifiant, "startTime": "2026-11-02T10:00:00Z", "context": {"cwd": str(travail)}}},
            {"type": "skill.invoked", "timestamp": "2026-11-02T10:00:01Z", "id": "2", "parentId": "1",
             "data": {"name": "explore", "path": "", "content": "x"}},
            {"type": "session.shutdown", "timestamp": "2026-11-02T10:00:02Z", "id": "3", "parentId": "2",
             "data": {"shutdownType": "routine"}},
        ]
        (dossier / "events.jsonl").write_text("\n".join(json.dumps(e) for e in evenements) + "\n", encoding="utf-8")
        self.lancer()
        self.assertEqual(len(self.appels_copilot()), 2)
        etat = self.etat_json()
        self.assertIn(identifiant, etat["analyses"])
        self.assertNotIn(identifiant, etat["sessions"])

    def test_session_en_cours_ignoree(self):
        identifiant = "55555555-5555-4555-8555-555555555555"
        dossier = self.racine / "session-state" / identifiant
        dossier.mkdir(parents=True)
        maintenant = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        evenements = [
            {"type": "session.start", "timestamp": maintenant, "id": "1", "parentId": None,
             "data": {"sessionId": identifiant, "startTime": maintenant}},
            {"type": "skill.invoked", "timestamp": maintenant, "id": "2", "parentId": "1",
             "data": {"name": "pr-stack", "path": "", "content": "x"}},
        ]
        (dossier / "events.jsonl").write_text("\n".join(json.dumps(e) for e in evenements) + "\n", encoding="utf-8")
        self.lancer()
        self.assertNotIn(identifiant, self.etat_json()["sessions"])
        self.assertEqual(self.etat_json()["derniere_execution"]["bilan"]["sessions_en_cours"], 1)

    def test_statut(self):
        bilan = self.lancer()
        resultat = self.lancer("--status")
        for type_ in ("consigne_ignoree", "resultat_incorrect", "declenchement_inapproprie"):
            self.assertIn(type_, bilan["stderr"])
            self.assertIn(type_, resultat["stdout"])
        with mock.patch.dict(os.environ, SESSION_RETRO_EXCERPTS="copilot"):
            self.assertNotIn("Types indisponibles", self.lancer("--status")["stdout"])
        self.assertEqual(resultat["code"], 0)
        self.assertIn("analysee 2", resultat["stdout"])
        self.assertIn("Findings acceptés par le collecteur : 4", resultat["stdout"])
        self.assertIn("Modèle : fusion high", resultat["stdout"])
        self.assertNotIn("/v1/logs", resultat["stdout"])  # l'hôte seulement
        with mock.patch.dict(os.environ, SESSION_RETRO_MODEL="autre-modele"):
            autre = self.lancer("--status")
            self.assertIn("Modèle : autre-modele\n", autre["stdout"])

    def test_heures_lister_rapport_et_inclure_analysees(self):
        ancien = 946684800  # 2000-01-01
        os.utime(self.racine / "session-state" / SESSION_C / "events.jsonl", (ancien, ancien))
        liste = self.lancer("--lister", "--heures", "24")
        self.assertEqual(liste["code"], 0, liste["stderr"])
        self.assertEqual(self.appels_copilot(), [])
        self.assertEqual(self.collecteur.requetes, [])
        self.assertIn(SESSION_A, liste["stdout"])
        self.assertNotIn(SESSION_C, liste["stdout"])

        self.assertEqual(self.lancer("--inclure-analysees")["code"], 2)
        self.assertEqual(self.lancer("--dry-run", "--rapport")["code"], 2)
        self.assertEqual(self.lancer("--heures", "0")["code"], 2)

        self.assertEqual(self.lancer("--heures", "24")["code"], 0)
        self.assertEqual(len(self.appels_copilot()), 1)
        self.assertEqual(nb_logs(self.collecteur), 2)

        # Après export normal, --rapport --heures 24 signale les sessions déjà traitées,
        # et --inclure-analysees réanalyse localement sans OTLP.
        rapport_vide = self.lancer("--rapport", "--heures", "24")
        self.assertEqual(rapport_vide["code"], 0, rapport_vide["stderr"])
        self.assertIn("--inclure-analysees", rapport_vide["stdout"])
        rapport = self.lancer("--rapport", "--heures", "24", "--inclure-analysees")
        self.assertEqual(rapport["code"], 0, rapport["stderr"])
        self.assertEqual(len(self.appels_copilot()), 2)
        self.assertEqual(nb_logs(self.collecteur), 2)
        self.assertIn("generateur-tests", rapport["stdout"])
        self.assertIn("Synthèse des actions prioritaires", rapport["stdout"])
        self.assertIn("messages_utilisateur=", rapport["stdout"])
        self.assertIn("24 dernières heures", rapport["stdout"])

    def test_inclure_en_cours_local_uniquement_et_aide_rapport(self):
        identifiant = "66666666-6666-4666-8666-666666666666"
        dossier = self.racine / "session-state" / identifiant
        dossier.mkdir(parents=True)
        maintenant = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        evenements = [
            {"type": "session.start", "timestamp": maintenant, "id": "1", "parentId": None,
             "data": {"sessionId": identifiant, "startTime": maintenant}},
            {"type": "skill.invoked", "timestamp": maintenant, "id": "2", "parentId": "1",
             "data": {"name": "skill-en-cours", "source": "personal-copilot", "trigger": "user-invoked"}},
            {"type": "tool.execution_complete", "timestamp": maintenant, "id": "3", "parentId": "2",
             "data": {"toolCallId": "t1", "toolName": "bash", "success": False, "error": "command not found"}},
        ]
        (dossier / "events.jsonl").write_text("\n".join(json.dumps(e) for e in evenements) + "\n", encoding="utf-8")

        # Refusé en mode export OTLP
        self.assertEqual(self.lancer("--inclure-en-cours")["code"], 2)
        self.assertEqual(self.appels_copilot(), [])
        self.assertEqual(self.collecteur.requetes, [])

        # Sans --inclure-en-cours, --rapport l'ignore et indique l'option dans le Markdown
        rapport_sans = self.lancer("--rapport", "--heures", "24")
        self.assertEqual(rapport_sans["code"], 0, rapport_sans["stderr"])
        self.assertIn("--inclure-en-cours", rapport_sans["stdout"])
        self.assertNotIn("skill-en-cours", rapport_sans["stdout"])

        # Avec --inclure-en-cours, --rapport l'inclut localement sans export ni marquage
        rapport_avec = self.lancer("--rapport", "--heures", "24", "--inclure-en-cours")
        self.assertEqual(rapport_avec["code"], 0, rapport_avec["stderr"])
        self.assertIn("skill-en-cours", rapport_avec["stdout"])
        self.assertEqual(self.collecteur.requetes, [])
        self.assertEqual(self.etat_json()["sessions"], {})

        # Idem avec --dry-run
        dry = self.lancer("--dry-run", "--heures", "24", "--inclure-en-cours")
        self.assertEqual(dry["code"], 0, dry["stderr"])
        self.assertEqual(self.collecteur.requetes, [])
        self.assertEqual(self.etat_json()["sessions"], {})
        logs = json.loads(dry["stdout"])["resourceLogs"][0]["scopeLogs"][0]["logRecords"]
        self.assertGreaterEqual(len(logs), 3)  # 2 de SESSION_A + 1 de skill-en-cours

    def test_rapport_endpoint_fictif_casse_et_erreur_copilot_dans_markdown(self):
        with mock.patch.dict(os.environ, {"SESSION_RETRO_OTLP_ENDPOINT": "https://OTLP.EXAMPLE.INVALID:4318"}):
            statut = self.lancer("--status")
            self.assertIn("valeur fictive, export désactivé", statut["stdout"])
            self.assertIn("valeur fictive", statut["stderr"])

            dry = self.lancer("--dry-run", "--session", SESSION_A)
            self.assertIn("valeur fictive", dry["stderr"])

            rapport = self.lancer("--rapport", "--session", SESSION_A)
            self.assertEqual(rapport["code"], 0, rapport["stderr"])
            self.assertNotIn("valeur fictive", rapport["stderr"])

            # En mode normal, example.invalid en majuscules désactive bien l'export OTLP
            normal = self.lancer("--session", SESSION_A)
            self.assertEqual(normal["code"], 0, normal["stderr"])
            self.assertEqual(self.collecteur.requetes, [])
            self.assertEqual(len(list((self.etat / "file").glob("*.json"))), 1)

        with mock.patch.dict(os.environ, {"FAKE_COPILOT_MODE": "echec"}):
            rapport_err = self.lancer("--rapport", "--session", SESSION_A)
        self.assertEqual(rapport_err["code"], 1)
        self.assertIn("Rapport incomplet", rapport_err["stdout"])
        self.assertIn("erreur(s) Copilot CLI", rapport_err["stdout"])

    def test_session_illisible_oserror_sans_crash_ni_fuite_chemin(self):
        import copilot_format

        vrai_lire = copilot_format.lire_session

        def lire_avec_erreur(disque, *args, **kwargs):
            if disque.identifiant == SESSION_A:
                raise PermissionError(13, "Permission denied", "/home/alice/secret/events.jsonl")
            return vrai_lire(disque, *args, **kwargs)

        with mock.patch.object(copilot_format, "lire_session", side_effect=lire_avec_erreur):
            liste = self.lancer("--lister")
            self.assertEqual(liste["code"], 0)
            self.assertIn(SESSION_C, liste["stdout"])
            self.assertNotIn("/home/alice/secret", liste["stdout"] + liste["stderr"])

            digest = self.lancer("--digest", SESSION_A)
            self.assertEqual(digest["code"], 1)
            self.assertNotIn("/home/alice/secret", digest["stdout"] + digest["stderr"])

            execution = self.lancer()
            self.assertEqual(execution["code"], 0, execution["stderr"])
            self.assertNotIn("/home/alice/secret", execution["stdout"] + execution["stderr"])
            self.assertEqual(self.etat_json()["sessions"][SESSION_C]["statut"], "analysee")
            self.assertNotIn(SESSION_A, self.etat_json()["sessions"])
            self.assertEqual(self.etat_json()["derniere_execution"]["bilan"]["sessions_reportees"], 1)

    def test_rapport_sans_cle_hmac_mais_refuse_cle_non_privee(self):
        os.remove(self.env["SESSION_RETRO_HMAC_KEY_FILE"])
        rapport = self.lancer("--rapport", "--session", SESSION_A)
        self.assertEqual(rapport["code"], 0, rapport["stderr"])
        self.assertIn("generateur-tests", rapport["stdout"])
        self.assertEqual(self.collecteur.requetes, [])
        # Si la clé existe mais est trop permissive, même --rapport échoue.
        cle = self.config / "hmac.key"
        cle.write_text("0123456789abcdef" * 4 + "\n", encoding="utf-8")
        cle.chmod(0o644)
        self.assertEqual(self.lancer("--rapport", "--session", SESSION_A)["code"], 2)

    def test_etat_corrompu_refuse_sans_ecrasement(self):
        self.etat.mkdir(parents=True, exist_ok=True)
        chemin = self.etat / "state.json"
        for contenu in ("{corrompu", '{"version": 1, "sessions": []}', '{"version": 99}'):
            chemin.write_text(contenu, encoding="utf-8")
            self.assertEqual(self.lancer("--status")["code"], 2, contenu)
            self.assertEqual(self.lancer()["code"], 2, contenu)
            self.assertEqual(chemin.read_text(encoding="utf-8"), contenu)

    def test_bornes_configuration_invalides(self):
        for var, val in (
            ("SESSION_RETRO_LLM_TIMEOUT_S", "0"),
            ("SESSION_RETRO_OTLP_TIMEOUT_S", "-1"),
            ("SESSION_RETRO_OTLP_TENTATIVES", "0"),
            ("SESSION_RETRO_IDLE_HOURS", "-1"),
            ("SESSION_RETRO_MAX_TENTATIVES_ANALYSE", "0"),
            ("SESSION_RETRO_MAX_TOKENS_SESSION", "0"),
        ):
            with mock.patch.dict(os.environ, {var: val}):
                self.assertEqual(self.lancer("--dry-run")["code"], 2, (var, val))

    def test_modes_conflictuels_config_tilde_cle_binaire_et_plafond_rapport(self):
        import config as configuration
        import llm

        # Combinaisons d'options exclusives refusées avec CODE_CONFIG (2)
        for args in (
            ("--lister", "--rapport"),
            ("--status", "--dry-run"),
            ("--digest", SESSION_A, "--rapport"),
            ("--lister", "--session", SESSION_A),
            ("--status", "--session", SESSION_A),
        ):
            self.assertEqual(self.lancer(*args)["code"], 2, args)

        # --lister valide aussi SESSION_RETRO_IDLE_HOURS
        with mock.patch.dict(os.environ, {"SESSION_RETRO_IDLE_HOURS": "-1"}):
            self.assertEqual(self.lancer("--lister")["code"], 2)

        # SESSION_RETRO_CONFIG avec ~ est développé ; vide revient au défaut
        cfg_tilde = self.temp / "perso.env"
        cfg_tilde.write_text("SESSION_RETRO_SERVICE_NAME=service-tilde\n", encoding="utf-8")
        with mock.patch.dict(os.environ, {"HOME": str(self.temp), "SESSION_RETRO_CONFIG": "~/perso.env"}):
            self.assertEqual(configuration.charger().texte("SESSION_RETRO_SERVICE_NAME"), "service-tilde")
        with mock.patch.dict(os.environ, {"HOME": str(self.temp), "SESSION_RETRO_CONFIG": ""}):
            self.assertEqual(configuration.charger().texte("SESSION_RETRO_SERVICE_NAME"), "session-retro")

        # Fichiers non UTF-8 (hmac.key, config.env) retournent proprement CODE_CONFIG sans traceback
        cle_bin = self.temp / "bin.key"
        cle_bin.write_bytes(b"\xff\xfe" * 32)
        cle_bin.chmod(0o600)
        with mock.patch.dict(os.environ, {"SESSION_RETRO_HMAC_KEY_FILE": str(cle_bin)}):
            self.assertEqual(self.lancer("--dry-run")["code"], 2)
        cfg_bin = self.temp / "bin.env"
        cfg_bin.write_bytes(b"\xff\xfe=1\n")
        with mock.patch.dict(os.environ, {"SESSION_RETRO_CONFIG": str(cfg_bin)}):
            self.assertEqual(self.lancer("--status")["code"], 2)

        # --rapport signale le plafond --max-sessions lorsque des candidates restent
        rapport = self.lancer("--rapport", "--max-sessions", "1")
        self.assertEqual(rapport["code"], 0, rapport["stderr"])
        self.assertIn("--max-sessions", rapport["stdout"])
        self.assertIn("non examinée(s)", rapport["stdout"])

        # --lister neutralise les retours à la ligne dans un nom de cible
        journal = self.racine / "session-state" / SESSION_B / "events.jsonl"
        journal.write_text(
            json.dumps({"type": "skill.invoked", "timestamp": "2026-11-02T10:00:00Z", "data": {"name": "a\nfake-line"}}) + "\n",
            encoding="utf-8",
        )
        liste = self.lancer("--lister")
        self.assertEqual(liste["code"], 0)
        self.assertFalse(any(l.startswith("fake-line") for l in liste["stdout"].splitlines()))

        # _resoudre_binaire ignore un dossier candidat inaccessible (EACCES)
        bloque = self.temp / "bloque"
        ok_dir = self.temp / "ok-dir"
        bloque.mkdir()
        ok_dir.mkdir()
        (ok_dir / "faux-cli").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        (ok_dir / "faux-cli").chmod(0o700)
        bloque.chmod(0o000)
        try:
            with mock.patch.object(llm, "_dossiers_utilisateur_copilot", return_value=[bloque, ok_dir]):
                resolu, _ = llm._resoudre_binaire("faux-cli", {"PATH": "/nonexistent"})
            self.assertEqual(resolu, str(ok_dir / "faux-cli"))
        finally:
            bloque.chmod(0o700)

    def test_compteurs_extremes_bornes_au_schema(self):
        journal = self.racine / "session-state" / SESSION_B / "events.jsonl"
        evenements = [
            {"type": "session.start", "timestamp": "1970-01-01T00:00:00Z", "data": {"startTime": "1970-01-01T00:00:00Z"}},
            {"type": "skill.invoked", "timestamp": "1970-01-01T00:00:01Z", "data": {"name": "s"}},
            {"type": "tool.execution_complete", "timestamp": "1970-01-01T00:00:02Z", "data": {"success": True}},
            {"type": "assistant.message", "timestamp": "2026-12-12T10:00:00Z", "data": {"content": "ok"}},
            {"type": "session.shutdown", "timestamp": "2026-12-12T10:00:01Z", "data": {"shutdownType": "routine"}},
        ]
        journal.write_text("\n".join(map(json.dumps, evenements)), encoding="utf-8")
        resultat = self.lancer("--dry-run", "--session", SESSION_B)
        self.assertEqual(resultat["code"], 0, resultat["stderr"])
        logs = json.loads(resultat["stdout"])["resourceLogs"][0]["scopeLogs"][0]["logRecords"]
        self.assertEqual(len(logs), 1)
        attrs = {a["key"]: a["value"] for a in logs[0]["attributes"]}
        self.assertEqual(attrs["session_retro.compteurs.duree_s"], {"intValue": "1000000000"})


class TestEchecs(TestAvecEnvironnement):
    mode_copilot = "prose"

    def test_sortie_malformee_puis_abandon(self):
        with mock.patch.dict(os.environ, {"SESSION_RETRO_MAX_TENTATIVES_ANALYSE": "2"}):
            self.lancer()
            etat = self.etat_json()
            self.assertEqual(etat["sessions"][SESSION_A], {**etat["sessions"][SESSION_A], "statut": "echec", "tentatives": 1})
            self.lancer()
            self.assertEqual(self.etat_json()["sessions"][SESSION_A]["statut"], "abandonnee")
            self.assertEqual(self.etat_json()["derniere_execution"]["bilan"]["sessions_abandonnees"], 2)
            appels = len(self.appels_copilot())
            self.lancer()
            self.assertEqual(len(self.appels_copilot()), appels)
        self.assertEqual(list((self.etat / "file").glob("*.json")), [])


class TestCopilotEnEchec(TestAvecEnvironnement):
    mode_copilot = "echec"

    def test_sortie_en_erreur_comptee_avec_son_usage(self):
        self.lancer("--session", SESSION_A)
        bilan = self.etat_json()["derniere_execution"]["bilan"]
        self.assertEqual(bilan["appels_modele"], 1)
        self.assertEqual(bilan["tokens"], 1200)
        self.assertEqual(bilan["reponses_validees"], 0)

    def test_usage_nul_distinct_d_un_releve_absent(self):
        for usage in (0, None):
            with mock.patch("copilot_format.tokens_usage", return_value=usage):
                self.lancer("--session", SESSION_A)
            bilan = self.etat_json()["derniere_execution"]["bilan"]
            self.assertEqual(bilan["tokens_estimes"], bilan["tokens"])
            self.assertEqual(bilan["tokens"] > 0, usage is None)

    def test_delai_depasse_puis_autre_session_prioritaire(self):
        os.utime(self.racine / "session-state" / SESSION_A / "events.jsonl", (1, 1))
        with mock.patch.dict(os.environ, FAKE_COPILOT_MODE="lent", SESSION_RETRO_LLM_TIMEOUT_S="1"):
            self.assertEqual(self.lancer()["code"], 1)
        bilan = self.etat_json()["derniere_execution"]["bilan"]
        self.assertEqual((bilan["appels_modele"], bilan["tokens"]), (1, 1200))
        self.assertNotIn(SESSION_A, self.etat_json()["sessions"])
        self.lancer("--dry-run")
        self.lancer("--session", SESSION_C)
        self.lancer("--max-sessions", "0")
        self.lancer("--heures", "1")
        self.assertEqual(self.etat_json()["reprendre_apres"], SESSION_A)
        with mock.patch.dict(os.environ, FAKE_COPILOT_MODE="valide"):
            self.lancer("--max-sessions", "1")
            self.assertEqual(self.etat_json()["derniere_execution"]["bilan"]["reponses_validees"], 1)
            self.assertEqual(self.etat_json()["sessions"][SESSION_C]["statut"], "analysee")
            self.assertNotIn(SESSION_A, self.etat_json()["sessions"])
            self.lancer()
            self.assertEqual(self.etat_json()["sessions"][SESSION_A]["statut"], "analysee")

    def test_panne_globale_puis_reprise_sans_abandon(self):
        for i in range(3):
            resultat = self.lancer()
            self.assertEqual(resultat["code"], 1)
            self.assertIn("code 1", resultat["stderr"])
            self.assertEqual(len(self.appels_copilot()), i + 1)
            self.assertEqual(self.etat_json()["derniere_execution"]["bilan"]["erreurs_copilot"], 1)
            self.assertNotIn(SESSION_A, self.etat_json()["sessions"])
            self.assertNotIn(SESSION_C, self.etat_json()["sessions"])
        with mock.patch.dict(os.environ, FAKE_COPILOT_MODE="valide"):
            self.assertEqual(self.lancer()["code"], 0)
        self.assertEqual(self.etat_json()["derniere_execution"]["bilan"]["sessions_analysees"], 2)

    def test_binaire_absent_ne_consomme_pas_de_tentative(self):
        with mock.patch.dict(os.environ, SESSION_RETRO_COPILOT_BIN=str(self.temp / "absent")):
            resultat = self.lancer("--session", SESSION_A)
        self.assertEqual(resultat["code"], 1)
        self.assertIn("introuvable", resultat["stderr"])
        self.assertNotIn(SESSION_A, self.etat_json()["sessions"])
        bilan = self.etat_json()["derniere_execution"]["bilan"]
        self.assertEqual(bilan["sessions_reportees"], 1)
        self.assertEqual((bilan["appels_modele"], bilan["tokens"]), (0, 0))

    def test_extra_path_et_resolution_binaire_wsl(self):
        import llm

        dossier = self.temp / "bin-wsl"
        dossier.mkdir()
        binaire = dossier / "faux-copilot-wsl"
        binaire.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        binaire.chmod(0o700)
        env = llm._environnement(str(dossier))
        self.assertTrue(env["PATH"].startswith(str(dossier)))
        resolu, env2 = llm._resoudre_binaire("faux-copilot-wsl", env)
        self.assertEqual(resolu, "faux-copilot-wsl")
        with mock.patch.object(llm, "_dossiers_utilisateur_copilot", return_value=[dossier]):
            resolu3, env3 = llm._resoudre_binaire("faux-copilot-wsl", {"PATH": "/usr/bin:/bin"})
        self.assertEqual(resolu3, str(binaire))
        self.assertIn(str(dossier), env3["PATH"])
        # Expansion ~ sur SESSION_RETRO_COPILOT_BIN et découverte de node voisin.
        (dossier / "node").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        (dossier / "node").chmod(0o700)
        with mock.patch.dict(os.environ, {"HOME": str(self.temp)}):
            resolu4, env4 = llm._resoudre_binaire("~/bin-wsl/faux-copilot-wsl", {"PATH": "/nonexistent"})
        self.assertEqual(resolu4, str(binaire))
        self.assertIn(str(dossier), env4["PATH"])

    def test_repli_automatique_fusion_tier_vers_effort(self):
        binaire = self.temp / "copilot-effort"
        binaire.write_text(
            "#!/usr/bin/env python3\n"
            "import json, sys\n"
            "args = sys.argv[1:]\n"
            "if '--fusion-tier' in args:\n"
            "    print(\"error: unknown option '--fusion-tier'\", file=sys.stderr)\n"
            "    sys.exit(1)\n"
            "assert '--effort' in args and args[args.index('--effort') + 1] == 'high'\n"
            "print(json.dumps({'version': '1.0', 'findings': []}))\n",
            encoding="utf-8",
        )
        binaire.chmod(0o700)
        with mock.patch.dict(os.environ, {"SESSION_RETRO_COPILOT_BIN": str(binaire)}):
            resultat = self.lancer("--dry-run", "--session", SESSION_A)
        self.assertEqual(resultat["code"], 0, resultat["stderr"])
        self.assertEqual(self.etat_json()["derniere_execution"]["bilan"]["reponses_validees"], 1)

    def test_repli_fusion_tier_flag_sur_stdout_nvm_tri_numerique_et_casse_modele(self):
        import llm
        from pathlib import Path

        binaire = self.temp / "copilot-flag-stdout"
        binaire.write_text(
            "#!/usr/bin/env python3\n"
            "import json, sys\n"
            "args = sys.argv[1:]\n"
            "if '--fusion-tier' in args:\n"
            "    print('flag provided but not defined: --fusion-tier')\n"
            "    sys.exit(1)\n"
            "assert args[args.index('--model') + 1] == 'fusion'\n"
            "assert '--effort' in args and args[args.index('--effort') + 1] == 'high'\n"
            "print(json.dumps({'version': '1.0', 'findings': []}))\n",
            encoding="utf-8",
        )
        binaire.chmod(0o700)
        with mock.patch.dict(os.environ, {
            "SESSION_RETRO_COPILOT_BIN": str(binaire),
            "SESSION_RETRO_MODEL": " Fusion ",
            "SESSION_RETRO_FUSION_TIER": " High ",
        }):
            resultat = self.lancer("--dry-run", "--session", SESSION_A)
            statut = self.lancer("--status")
        self.assertEqual(resultat["code"], 0, resultat["stderr"])
        self.assertIn("Modèle : fusion high", statut["stdout"])

        # Tri numérique NVM (v22 avant v9) et présence des dossiers WSL usuels
        faux_home = self.temp / "home-nvm"
        for ver in ("v9.0.0", "v18.20.0", "v22.2.0", "v22.10.0"):
            (faux_home / ".nvm" / "versions" / "node" / ver / "bin").mkdir(parents=True)
        with mock.patch.object(Path, "home", return_value=faux_home):
            dossiers = llm._dossiers_utilisateur_copilot()
        attendus = (
            faux_home / ".local" / "share" / "mise" / "shims",
            faux_home / ".asdf" / "shims",
            faux_home / ".local" / "share" / "pnpm",
            faux_home / ".npm-packages" / "bin",
            faux_home / ".npm" / "bin",
            Path("/home/linuxbrew/.linuxbrew/bin"),
        )
        for dossier in attendus:
            self.assertIn(dossier, dossiers, dossier)
        nvm_dossiers = [d.parent.name for d in dossiers if ".nvm" in d.parts]
        self.assertEqual(nvm_dossiers, ["v22.10.0", "v22.2.0", "v18.20.0", "v9.0.0"])

    def test_modele_personnalise_conserve_casse_dans_cli_status_et_rapport(self):
        compteur = self.temp / "appels_custom.txt"
        binaire = self.temp / "copilot-custom-case"
        binaire.write_text(
            "#!/usr/bin/env python3\n"
            "import json, os, sys\n"
            "args = sys.argv[1:]\n"
            f"with open({str(compteur)!r}, 'a', encoding='utf-8') as f:\n"
            "    f.write(args[args.index('--model') + 1] + '\\n')\n"
            "assert args[args.index('--model') + 1] == 'MyCustom-Model', args\n"
            "assert '--fusion-tier' not in args and '--effort' not in args, args\n"
            "if os.environ.get('TEST_FORCE_ERR') == '1':\n"
            "    print(\"unknown option '--fusion-tier'\", file=sys.stderr)\n"
            "    sys.exit(1)\n"
            "print(json.dumps({'version': '1.0', 'findings': []}))\n",
            encoding="utf-8",
        )
        binaire.chmod(0o700)
        with mock.patch.dict(os.environ, {
            "SESSION_RETRO_COPILOT_BIN": str(binaire),
            "SESSION_RETRO_MODEL": " MyCustom-Model ",
            "SESSION_RETRO_FUSION_TIER": " HIGH ",
        }):
            dry = self.lancer("--dry-run", "--session", SESSION_A)
            statut = self.lancer("--status")
            rapport = self.lancer("--rapport", "--session", SESSION_A)
        self.assertEqual(dry["code"], 0, dry["stderr"])
        self.assertEqual(rapport["code"], 0, rapport["stderr"])
        self.assertIn("Modèle : MyCustom-Model\n", statut["stdout"])
        self.assertIn("`MyCustom-Model`", rapport["stdout"])
        self.assertEqual(compteur.read_text(encoding="utf-8").splitlines(), ["MyCustom-Model", "MyCustom-Model"])

        # Hors fusion, aucun repli --effort ne doit être tenté en cas d'erreur CLI.
        compteur.unlink()
        with mock.patch.dict(os.environ, {
            "SESSION_RETRO_COPILOT_BIN": str(binaire),
            "SESSION_RETRO_MODEL": "MyCustom-Model",
            "SESSION_RETRO_FUSION_TIER": "high",
            "TEST_FORCE_ERR": "1",
        }):
            echec = self.lancer("--dry-run", "--session", SESSION_A)
        self.assertEqual(echec["code"], 1)
        self.assertEqual(compteur.read_text(encoding="utf-8").splitlines(), ["MyCustom-Model"])

    def test_modele_vide_permissions_statut_tri_rapport_et_repli_usage(self):
        import session_retro

        # Modèle vidé explicitement : affichage clair dans --status et --rapport (jamais de `` vide).
        with mock.patch.dict(os.environ, {"SESSION_RETRO_MODEL": "", "FAKE_COPILOT_MODE": "valide"}):
            statut = self.lancer("--status")
            rapport = self.lancer("--rapport", "--session", SESSION_A)
        self.assertEqual(statut["code"], 0)
        self.assertIn("Modèle : défaut Copilot CLI\n", statut["stdout"])
        self.assertEqual(rapport["code"], 0, rapport["stderr"])
        self.assertIn("`défaut Copilot CLI`", rapport["stdout"])
        self.assertNotIn("``", rapport["stdout"])

        # --status signale un fichier secret trop permissif et tolère un fichier planificateur corrompu.
        headers = self.config / "otlp-headers"
        headers.write_text("Authorization=Bearer test\n", encoding="utf-8")
        headers.chmod(0o644)
        (self.config / "planificateur").write_bytes(b"\xff\xfe")
        try:
            statut_perm = self.lancer("--status")
        finally:
            headers.chmod(0o600)
            (self.config / "planificateur").unlink()
        self.assertEqual(statut_perm["code"], 0)
        self.assertIn("chmod 600", statut_perm["stderr"])

        # Tri déterministe des actions prioritaires par fréquence puis gravité puis code, et session assainie.
        cfg = session_retro.configuration.charger()
        ex = session_retro.Execution(cfg, dry_run=True, max_sessions=5, max_tokens=10000, rapport=True)
        ex.bilan["findings"] = 2
        cpt = {k: 0 for k in ("invocations", "appels_outils", "echecs_outils", "refus_permission",
                              "messages_utilisateur", "interruptions", "erreurs", "duree_s", "tokens")}
        ex.constats_locaux = [
            {
                "session": "id`1\nfake", "date_session": "2026-11-02T09:00:00Z",
                "cible_type": "skill", "cible_nom": "s1", "cible_origine": "personnel",
                "cible_declenchement": "agent", "categorie": "amelioration", "type": "echec_execution",
                "severite": "faible", "confiance": 0.7, "suggestions": ["EXEMPLE_A_AJOUTER"],
                "compteurs": cpt, "signaux": {},
            },
            {
                "session": "id2", "date_session": "2026-11-02T10:00:00Z",
                "cible_type": "skill", "cible_nom": "s2", "cible_origine": "personnel",
                "cible_declenchement": "agent", "categorie": "erreur", "type": "echec_execution",
                "severite": "critique", "confiance": 0.9, "suggestions": ["SCRIPT_A_FIABILISER"],
                "compteurs": cpt, "signaux": {},
            },
        ]
        md = session_retro.formater_rapport_local(ex, 24)
        self.assertLess(md.index("`SCRIPT_A_FIABILISER`"), md.index("`EXEMPLE_A_AJOUTER`"))
        self.assertNotIn("`id`1", md)
        self.assertIn("`id'1 fak`", md)

        # Repli --fusion-tier -> --effort sur "not recognized" et purge d'un usage.json nul résiduel.
        binaire = self.temp / "copilot-stale-usage"
        binaire.write_text(
            "#!/usr/bin/env python3\n"
            "import json, sys\n"
            "args = sys.argv[1:]\n"
            "if '--fusion-tier' in args:\n"
            "    with open(args[args.index('--usage-output-file') + 1], 'w', encoding='utf-8') as f:\n"
            "        json.dump({'totalTokens': 0}, f)\n"
            "    print(\"Option '--fusion-tier' is not recognized\", file=sys.stderr)\n"
            "    sys.exit(1)\n"
            "assert '--effort' in args\n"
            "print(json.dumps({'version': '1.0', 'findings': []}))\n",
            encoding="utf-8",
        )
        binaire.chmod(0o700)
        with mock.patch.dict(os.environ, {"SESSION_RETRO_COPILOT_BIN": str(binaire)}):
            res = self.lancer("--dry-run", "--session", SESSION_A)
        self.assertEqual(res["code"], 0, res["stderr"])
        bilan = self.etat_json()["derniere_execution"]["bilan"]
        self.assertGreater(bilan["tokens_estimes"], 0)
        self.assertEqual(bilan["tokens"], bilan["tokens_estimes"])


class TestSansCle(TestAvecEnvironnement):
    def test_cle_absente(self):
        os.remove(self.env["SESSION_RETRO_HMAC_KEY_FILE"])
        resultat = self.lancer()
        self.assertEqual(resultat["code"], 2)
        self.assertIn("install.sh", resultat["stderr"])


if __name__ == "__main__":
    unittest.main()
