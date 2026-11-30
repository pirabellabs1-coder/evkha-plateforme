"""« Ma marque » disparaît pour l'organisation de la gérante, et elle seule.

Demande du 30/11/2026 : EVKHA est sa propre plateforme ; elle ajoute un
client avec son logo et sa charte, puis génère pour lui. « Ma marque » ne lui
sert pas et prête à confusion — mais reste pour tous les autres abonnés.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from django.test import Client

from tests.test_lot4_espace_client import Agence, charge

pytestmark = pytest.mark.django_db


def _basculer(client: Any, agence: Agence, actif: Any) -> Any:
    return client.post(
        f"/api/dashboard/supervision/organisations/{agence.organisation.id}/marque-par-client/",
        data=json.dumps({"actif": actif}),
        content_type="application/json",
    )


def test_desactive_par_defaut_les_abonnes_gardent_ma_marque() -> None:
    agence = Agence("Agence Lumen", "lumen-marque@exemple.fr")
    moi = charge(Client().get("/api/espace/moi/", headers=agence.entetes))
    assert moi["organisation"]["marque_par_fiche_client"] is False


def test_l_administration_active_puis_retire_le_reglage(client_admin: Any) -> None:
    gerante = Agence("Plateforme", "gerante-marque@exemple.fr")
    autre = Agence("Autre abonné", "autre-marque@exemple.fr")

    assert _basculer(client_admin, gerante, True).status_code == 200
    moi = charge(Client().get("/api/espace/moi/", headers=gerante.entetes))
    assert moi["organisation"]["marque_par_fiche_client"] is True
    # Les autres abonnés ne sont pas touchés.
    autre_moi = charge(Client().get("/api/espace/moi/", headers=autre.entetes))
    assert autre_moi["organisation"]["marque_par_fiche_client"] is False

    assert _basculer(client_admin, gerante, False).status_code == 200
    gerante.organisation.refresh_from_db()
    assert gerante.organisation.marque_par_fiche_client is False


def test_une_valeur_ambigue_est_refusee(client_admin: Any) -> None:
    agence = Agence("Agence", "ambigu-marque@exemple.fr")
    reponse = _basculer(client_admin, agence, "oui")
    assert reponse.status_code == 400
    agence.organisation.refresh_from_db()
    assert agence.organisation.marque_par_fiche_client is False


def test_seule_l_administration_peut_basculer() -> None:
    agence = Agence("Agence", "intrus-marque@exemple.fr")
    assert _basculer(Client(), agence, True).status_code in (401, 403)
