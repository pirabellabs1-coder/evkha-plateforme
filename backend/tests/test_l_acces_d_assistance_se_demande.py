"""EVKHA n'entre dans l'espace d'un client qu'avec son accord.

Demande du gérant, 15/12/2026 : « pour accéder à l'espace de la personne, il
faut avertir la personne ». La console ouvrait déjà une vraie session sur
l'espace de n'importe quelle organisation ; le titulaire l'apprenait par
courriel, après coup, sans qu'on lui ait rien demandé.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from django.test import Client

from organisations import accord_assistance, courriels
from organisations.authentification import ouvrir_une_assistance, session_du_jeton
from organisations.models import MembreOrganisation, Organisation, RoleOrganisation
from tests.test_assistance_et_signalements import Abonne

pytestmark = pytest.mark.django_db


def _ouvrir(client_admin: Any, organisation: Organisation) -> Any:
    return client_admin.post(
        f"/api/dashboard/organisations/{organisation.id}/assistance/",
        content_type="application/json",
    )


def _poster(abonne: Abonne, chemin: str, corps: dict[str, Any], **entetes: str) -> Any:
    return Client().post(
        f"/api/espace/{chemin}", data=json.dumps(corps),
        content_type="application/json", headers=entetes or abonne.entetes,
    )


@pytest.fixture(autouse=True)
def _sans_courriel(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(courriels, "prevenir_d_une_assistance", lambda **_: True)
    monkeypatch.setattr(courriels, "prevenir_d_un_signalement", lambda **_: True)


# ── La console n'entre pas sans accord ───────────────────────────────────────


def test_sans_accord_la_console_n_ouvre_pas_l_espace(client_admin: Any) -> None:
    abonne = Abonne()

    reponse = _ouvrir(client_admin, abonne.organisation)

    assert reponse.status_code == 403
    assert reponse.json()["code"] == "accord_manquant"
    assert "jeton" not in reponse.json()


def test_contre_epreuve_avec_l_accord_l_espace_s_ouvre(client_admin: Any) -> None:
    abonne = Abonne()
    accord_assistance.accorder(abonne.organisation, par=abonne.contact.email)

    reponse = _ouvrir(client_admin, abonne.organisation)

    assert reponse.status_code == 200
    assert session_du_jeton(reponse.json()["jeton"]) is not None


# ── L'accord se donne à l'inscription, par une case ──────────────────────────


def _inscrire(**plus: Any) -> Organisation:
    reponse = Client().post(
        "/api/public/inscription/",
        data=json.dumps({
            "raison_sociale": "Cabinet Nouveau", "email": "nouveau@exemple.fr",
            "mot_de_passe": "Un-Mot-De-Passe-Long-2026", "prenom": "Ada", "nom": "Lo",
            **plus,
        }),
        content_type="application/json",
    )
    assert reponse.status_code in (200, 201), reponse.content
    return Organisation.objects.get(id=reponse.json()["organisation"]["id"])


def test_la_case_cochee_a_l_inscription_enregistre_qui_et_quand() -> None:
    organisation = _inscrire(accord_assistance=True)

    assert organisation.acces_assistance_accorde_le is not None
    assert organisation.acces_assistance_accorde_par == "nouveau@exemple.fr"


@pytest.mark.parametrize("valeur", [None, False, "false", "true", 1, "on"])
def test_contre_epreuve_seule_la_case_cochee_vaut_accord(valeur: Any) -> None:
    """Un accord ne se déduit pas : ni d'une absence, ni d'une chaîne."""
    plus = {} if valeur is None else {"accord_assistance": valeur}

    organisation = _inscrire(**plus)

    assert not accord_assistance.est_accorde(organisation)


# ── Il se donne et se retire depuis l'espace ─────────────────────────────────


def test_le_proprietaire_donne_puis_retire_son_accord(client_admin: Any) -> None:
    abonne = Abonne()

    donne = _poster(abonne, "acces-assistance/", {"accorde": True})
    assert donne.status_code == 200 and donne.json()["accorde"] is True
    assert _ouvrir(client_admin, abonne.organisation).status_code == 200

    retire = _poster(abonne, "acces-assistance/", {"accorde": False})
    assert retire.status_code == 200 and retire.json()["accorde"] is False
    assert _ouvrir(client_admin, abonne.organisation).status_code == 403


def test_retirer_l_accord_ferme_la_session_ouverte(client_admin: Any) -> None:
    """Sinon le retrait ne vaudrait qu'à l'expiration de la session en cours."""
    abonne = Abonne()
    accord_assistance.accorder(abonne.organisation, par=abonne.contact.email)
    jeton = _ouvrir(client_admin, abonne.organisation).json()["jeton"]
    assert session_du_jeton(jeton) is not None

    _poster(abonne, "acces-assistance/", {"accorde": False})

    assert session_du_jeton(jeton) is None
    # Contre-épreuve : la session de la cliente elle-même, elle, tient.
    assert session_du_jeton(abonne.jeton) is not None


def test_une_session_d_assistance_ne_touche_pas_a_l_accord() -> None:
    """Un agent ne s'accorde pas l'entrée, et n'empêche pas son retrait."""
    abonne = Abonne()
    accord_assistance.accorder(abonne.organisation, par=abonne.contact.email)

    reponse = _poster(
        abonne, "acces-assistance/", {"accorde": False}, **abonne.entetes_assistance(),
    )

    assert reponse.status_code == 403
    abonne.organisation.refresh_from_db()
    assert accord_assistance.est_accorde(abonne.organisation)


def test_un_membre_sans_gestion_des_acces_ne_donne_pas_l_accord() -> None:
    abonne = Abonne()
    MembreOrganisation.objects.filter(organisation=abonne.organisation).update(
        role=RoleOrganisation.LECTURE
    )

    reponse = _poster(abonne, "acces-assistance/", {"accorde": True})

    assert reponse.status_code == 403
    abonne.organisation.refresh_from_db()
    assert not accord_assistance.est_accorde(abonne.organisation)


def test_un_corps_sans_reponse_claire_est_refuse() -> None:
    abonne = Abonne()

    assert _poster(abonne, "acces-assistance/", {"accorde": "oui"}).status_code == 400
    assert _poster(abonne, "acces-assistance/", {}).status_code == 400


def test_moi_dit_ou_en_est_l_accord() -> None:
    abonne = Abonne()

    avant = Client().get("/api/espace/moi/", headers=abonne.entetes).json()
    accord_assistance.accorder(abonne.organisation, par=abonne.contact.email)
    apres = Client().get("/api/espace/moi/", headers=abonne.entetes).json()

    assert avant["organisation"]["acces_assistance"]["accorde"] is False
    assert apres["organisation"]["acces_assistance"]["accorde"] is True
    assert apres["organisation"]["acces_assistance"]["accorde_par"] == abonne.contact.email


def test_moi_ne_dit_pas_qui_a_donne_l_accord_a_qui_ne_gere_pas_les_acces() -> None:
    abonne = Abonne()
    accord_assistance.accorder(abonne.organisation, par=abonne.contact.email)
    MembreOrganisation.objects.filter(organisation=abonne.organisation).update(
        role=RoleOrganisation.LECTURE
    )

    recu = Client().get("/api/espace/moi/", headers=abonne.entetes).json()

    assert recu["organisation"]["acces_assistance"]["accorde"] is True
    assert recu["organisation"]["acces_assistance"]["accorde_par"] == ""


# ── L'accord se juge à l'usage, pas seulement à l'ouverture ──────────────────


def test_une_assistance_ouverte_sans_accord_est_fermee_a_son_premier_usage() -> None:
    """Session d'avant la mise en ligne, course avec un retrait, compte passé
    dans une autre organisation : la porte d'entrée ne les voit pas."""
    abonne = Abonne()
    jeton = ouvrir_une_assistance(abonne.compte, par="console de test")

    reponse = Client().get(
        "/api/espace/moi/", headers={"Authorization": f"Bearer {jeton}"}
    )

    assert reponse.status_code == 403
    assert reponse.json()["code"] == "accord_manquant"
    assert session_du_jeton(jeton) is None, "la session doit être fermée, pas seulement refusée"


def test_contre_epreuve_avec_l_accord_l_assistance_lit_l_espace() -> None:
    abonne = Abonne()
    accord_assistance.accorder(abonne.organisation, par=abonne.contact.email)
    jeton = ouvrir_une_assistance(abonne.compte, par="console de test")

    reponse = Client().get(
        "/api/espace/moi/", headers={"Authorization": f"Bearer {jeton}"}
    )

    assert reponse.status_code == 200
    assert reponse.json()["assistance"] is True
    # Et la session du client, elle, n'a besoin d'aucun accord.
    autre = Abonne("Sans Accord", "sans-accord@exemple.fr")
    assert Client().get("/api/espace/moi/", headers=autre.entetes).status_code == 200


def test_la_migration_ferme_les_assistances_ouvertes_avant_l_accord() -> None:
    import importlib

    from django.apps import apps

    abonne = Abonne()
    jeton = ouvrir_une_assistance(abonne.compte, par="console de test")
    migration = importlib.import_module(
        "organisations.migrations.0024_accord_assistance_et_photo_du_porteur"
    )

    migration.fermer_les_assistances_ouvertes(apps, None)

    assert session_du_jeton(jeton) is None
    assert session_du_jeton(abonne.jeton) is not None


# ── Et en signalant un problème ──────────────────────────────────────────────


def test_la_case_du_signalement_donne_l_accord(client_admin: Any) -> None:
    abonne = Abonne()

    reponse = _poster(
        abonne, "signalements/",
        {"message": "Mon document ne s'ouvre pas.", "autoriser_acces": True},
    )

    assert reponse.status_code in (200, 201), reponse.content
    assert _ouvrir(client_admin, abonne.organisation).status_code == 200


def test_contre_epreuve_un_signalement_sans_la_case_ne_donne_rien(client_admin: Any) -> None:
    abonne = Abonne()

    _poster(abonne, "signalements/", {"message": "Mon document ne s'ouvre pas."})

    assert _ouvrir(client_admin, abonne.organisation).status_code == 403


def test_la_case_d_un_compte_en_lecture_seule_n_engage_pas_l_organisation(
    client_admin: Any,
) -> None:
    """Le signalement part quand même : signaler reste ouvert à tous."""
    abonne = Abonne()
    MembreOrganisation.objects.filter(organisation=abonne.organisation).update(
        role=RoleOrganisation.LECTURE
    )

    reponse = _poster(
        abonne, "signalements/",
        {"message": "Mon document ne s'ouvre pas.", "autoriser_acces": True},
    )

    assert reponse.status_code in (200, 201)
    assert _ouvrir(client_admin, abonne.organisation).status_code == 403


def test_la_console_voit_si_l_accord_est_donne(client_admin: Any) -> None:
    abonne = Abonne()
    _poster(abonne, "signalements/", {"message": "Mon document ne s'ouvre pas."})

    avant = client_admin.get("/api/dashboard/signalements/").json()["signalements"][0]
    accord_assistance.accorder(abonne.organisation, par=abonne.contact.email)
    apres = client_admin.get("/api/dashboard/signalements/").json()["signalements"][0]

    assert avant["acces_assistance_accorde"] is False
    assert apres["acces_assistance_accorde"] is True
