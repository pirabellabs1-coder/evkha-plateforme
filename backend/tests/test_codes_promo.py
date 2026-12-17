"""Un code promo se déduit, et la commande est quand même livrée.

Demande de la cliente du 17/12/2026 : un code de 30 % « sur les études et
abonnements », pour la newsletter d'un cabinet comptable.

Le code d'avant ne proposait aucun champ de code ; et s'il l'avait fait,
`exiger_ce_qui_a_ete_ouvert` refusait tout montant différent du prix : la
personne aurait payé 104,30 € et n'aurait rien reçu.

Contre-épreuves : un prix plus bas SANS remise déclarée reste refusé, et les
crédits, la boutique et les formations n'acceptent aucune remise.
"""
from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest
import stripe
from django.test import override_settings
from django.utils import timezone
from facturation import services as facturation
from facturation.models import Facture, RegimeTva
from paiement import abonnements, achats, stripe_api

from customers.models import Customer
from dashboard import supervision
from monitoring.models import OperationalIncident
from organisations import credits, retours
from organisations import services as orgas
from organisations.models import (
    Encaissement,
    EtatTentative,
    Formule,
    ObjetTentative,
    Organisation,
    TentativePaiement,
)
from tests.test_achat_a_l_unite import offre_a_l_unite, session_stripe

pytestmark = pytest.mark.django_db

REGLAGES = {"STRIPE_SECRET_KEY": "sk_test_x", "EVKHA_APP_URL": "https://exemple.test"}


def _remisee(prix: int = 14_900, remise: int = 4_470) -> dict[str, Any]:
    session = session_stripe(offre_a_l_unite(prix))
    session["amount_subtotal"] = prix
    session["amount_total"] = prix - remise
    session["total_details"] = {"amount_discount": remise}
    return session


def _panier(session: dict[str, Any], montant: int = 14_900) -> TentativePaiement:
    return TentativePaiement.objects.create(
        objet=ObjetTentative.LIVRABLE,
        montant_cents=montant,
        devise="EUR",
        reference_session=session["id"],
    )


def _organisation() -> Organisation:
    contact = Customer.objects.create(email="cliente@example.com")
    return orgas.creer_organisation(raison_sociale="Atelier", contact=contact)


def _formule() -> Formule:
    return Formule.objects.create(
        code="solo-promo", libelle="Solo", credits_par_echeance=2,
        prix_mensuel_cents=12_900, reference_paiement="price_x",
    )


# ── Le champ, là où la cliente l'a demandé et nulle part ailleurs ───────────


@override_settings(**REGLAGES)
def test_le_champ_est_propose_sur_l_etude_et_l_abonnement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    envois: list[dict[str, Any]] = []

    def create(**kwargs: Any) -> dict[str, Any]:
        envois.append(kwargs)
        return {"id": "cs_1", "url": "https://checkout.stripe.com/x"}

    monkeypatch.setattr(stripe.checkout.Session, "create", create)
    formule = _formule()

    stripe_api.creer_paiement_de_livrable(offre=offre_a_l_unite())
    stripe_api.creer_session_de_paiement(_organisation(), formule, email="")

    assert [e.get("allow_promotion_codes") for e in envois] == [True, True]


@override_settings(**REGLAGES)
def test_le_champ_n_est_pas_propose_ailleurs(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ces achats refusent une remise : leur proposer le champ ferait payer
    quelqu'un pour rien. Jugé sur ce qui PART chez Stripe."""
    envois: list[dict[str, Any]] = []

    def create(**kwargs: Any) -> dict[str, Any]:
        envois.append(kwargs)
        return {"id": "cs_1", "url": "https://checkout.stripe.com/x"}

    monkeypatch.setattr(stripe.checkout.Session, "create", create)
    monkeypatch.setattr("catalog.formations.a_un_programme", lambda formation: True)
    formule = _formule()
    formule.prix_credit_supplementaire_cents = 5_900
    vendu = SimpleNamespace(
        slug="x", titre="X", prix_cents=6_900, devise="EUR", fichier="x.pdf"
    )

    stripe_api.creer_paiement_de_credits(
        organisation=_organisation(), formule=formule, quantite=1
    )
    stripe_api.creer_paiement_de_produit(produit=vendu)
    stripe_api.creer_paiement_de_formation(formation=vendu)

    assert len(envois) == 3
    assert all("allow_promotion_codes" not in envoi for envoi in envois)


# ── L'étude à l'unité ───────────────────────────────────────────────────────


@pytest.mark.parametrize("avec_panier", [True, False])
def test_une_etude_payee_avec_un_code_est_livree(avec_panier: bool) -> None:
    session = _remisee()
    if avec_panier:
        _panier(session)

    achat = achats.livrer_l_achat(session)

    assert achat.nouveau
    assert credits.solde(achat.organisation) == 1
    recette = Encaissement.objects.get()
    assert (recette.montant_cents, recette.remise_cents) == (10_430, 4_470)


@pytest.mark.parametrize("details", [
    None, {}, {"amount_discount": 0}, {"amount_discount": 100},
    {"amount_discount": "4470"}, {"amount_discount": True},
])
def test_un_prix_plus_bas_sans_la_remise_qui_l_explique_est_refuse(details: Any) -> None:
    session = _remisee()
    session["total_details"] = details

    with pytest.raises(achats.AchatInexploitable):
        achats.livrer_l_achat(session)
    assert not Encaissement.objects.exists()


def test_sans_remise_admise_un_code_reste_un_ecart() -> None:
    """Crédits, boutique, formations : l'appelant ne dit rien, on refuse."""
    with pytest.raises(achats.AchatInexploitable):
        achats.exiger_ce_qui_a_ete_ouvert(
            _remisee(), reference="cs_x", prix_cents=14_900, devise="EUR"
        )


@pytest.mark.parametrize("statut", ["paid", "no_payment_required"])
def test_une_commande_gratuite_se_signale_au_lieu_de_disparaitre(statut: str) -> None:
    """Les deux valeurs : Stripe ne documente pas celle qu'il rend ici."""
    session = _remisee(remise=14_900)
    session["payment_status"] = statut
    session["customer"] = "cus_42"
    panier = _panier(session)

    verdict = abonnements.sur_session_terminee(session)

    assert verdict == "commande gratuite, rien n'est verse"
    incident = OperationalIncident.objects.get()
    assert "gratuite" in incident.title
    assert incident.details["client_stripe"] == "cus_42"
    assert not Encaissement.objects.exists()
    panier.refresh_from_db()
    assert panier.etat == EtatTentative.PAYEE, "elle n'est pas à relancer"
    # La page de retour ne dit pas « votre paiement a bien été reçu ».
    refus = retours.refus_si_non_encaisse(session)
    assert refus is not None
    assert refus.code == "commande_gratuite"


def test_une_etude_remisee_ne_passe_pas_pour_gratuite() -> None:
    assert retours.refus_si_non_encaisse(_remisee()) is None


def test_un_rejeu_remise_ne_livre_qu_une_fois() -> None:
    session = _remisee()
    premier = achats.livrer_l_achat(session)
    second = achats.livrer_l_achat(session)

    assert (premier.nouveau, second.nouveau) == (True, False)
    assert credits.solde(premier.organisation) == 1
    assert Encaissement.objects.count() == 1


# ── L'abonnement ────────────────────────────────────────────────────────────


def test_la_facture_d_abonnement_garde_la_remise() -> None:
    organisation = _organisation()
    formule = _formule()
    abonnements.sur_facture_payee({
        "id": "in_remisee", "subscription": "sub_remise", "currency": "eur",
        "amount_paid": 9_030,
        "total_discount_amounts": [{"amount": 3_870, "discount": "di_1"}],
        "metadata": {
            "organisation_id": str(organisation.id), "formule_code": formule.code,
        },
    })

    recette = Encaissement.objects.get()
    assert (recette.montant_cents, recette.remise_cents) == (9_030, 3_870)


def test_un_abonnement_offert_s_ouvre_sans_recette_ni_facture() -> None:
    """Un premier mois à 0 € est un cadeau que la cliente a créé chez Stripe :
    l'abonnement s'ouvre, et rien ne compte comme encaissé."""
    organisation = _organisation()
    formule = _formule()
    abonnements.sur_facture_payee({
        "id": "in_offerte", "subscription": "sub_offert", "currency": "eur",
        "amount_paid": 0, "total_discount_amounts": [{"amount": 12_900}],
        "metadata": {
            "organisation_id": str(organisation.id), "formule_code": formule.code,
        },
    })

    assert credits.solde(organisation) == formule.credits_par_echeance
    assert not Encaissement.objects.exists()


# ── Ce que lisent la cliente et l'acheteur ──────────────────────────────────


def test_les_transactions_comptent_ce_qui_est_paye(rf: Any) -> None:
    session = _remisee()
    _panier(session)
    abonnements.sur_session_terminee(session)

    lu = json.loads(supervision.transactions(rf.get("/")).content)

    assert lu["resume"]["encaisse_cents"] == 10_430
    assert lu["transactions"][0]["montant_cents"] == 10_430


def _facture(remise: int) -> str:
    reglages = facturation.reglages()
    reglages.regime_etudes = RegimeTva.TVA_20
    reglages.regime_formations = RegimeTva.EXONERATION_FORMATION
    reglages.active = True
    reglages.save()
    encaissement = Encaissement.objects.create(
        organisation=_organisation(), formule_code="credits:1",
        montant_cents=10_430, remise_cents=remise,
        reference_facture="cs_f", paye_le=timezone.now(),
    )
    facture = Facture.objects.filter(encaissement=encaissement).first()
    return str(facturation.html_de(facture or facturation.emettre(encaissement)))


def test_la_facture_dit_la_remise() -> None:
    html = _facture(4_470)

    assert "Remise déduite (code promo) : 44,70" in html


def test_sans_remise_la_facture_n_en_parle_pas() -> None:
    assert "remise" not in _facture(0).lower()
