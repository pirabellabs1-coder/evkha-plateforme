"""Les factures émises par la plateforme (demande du 07/12/2026).

Aucun courriel réel : le client de messagerie est un témoin. Le PDF n'est pas
rendu ici (WeasyPrint demande des bibliothèques système absentes sous
Windows) : on contrôle le HTML qui le produit, et le PDF en production.
"""
from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any
from unittest import mock

import pytest
from django.test import Client
from django.utils import timezone
from facturation import services
from facturation.models import Facture, RegimeTva

from catalog.models import Formation
from customers.models import Customer
from integrations.brevo import EmailSendResult
from organisations import services as orgas
from organisations.models import Encaissement, Organisation

pytestmark = pytest.mark.django_db


class Temoin:
    def __init__(self) -> None:
        self.envoyes: list[dict[str, Any]] = []

    def send_delivery_email(self, **kwargs: Any) -> EmailSendResult:
        self.envoyes.append(kwargs)
        return EmailSendResult(provider_message_id="id")


@pytest.fixture(autouse=True)
def _apres_validation_immediat(monkeypatch: pytest.MonkeyPatch) -> None:
    """Le test ne valide jamais sa transaction : le déclencheur « après
    validation » part donc tout de suite, comme en production après le COMMIT."""
    from facturation import signaux

    monkeypatch.setattr(signaux, "transaction", mock.Mock(on_commit=lambda rappel, **_: rappel()))


@pytest.fixture
def temoin() -> Any:
    t = Temoin()
    # WeasyPrint ne tourne pas sous Windows : le rendu est doublé, le PDF
    # réel se vérifie en production.
    with (
        mock.patch("integrations.brevo.get_transactional_email_client", return_value=t),
        mock.patch.object(services, "pdf_de", return_value=b"%PDF-1.7 doublure"),
    ):
        yield t


def _organisation() -> Organisation:
    contact = Customer.objects.create(email="client@exemple.fr")
    return orgas.creer_organisation(raison_sociale="Boulangerie Durand", contact=contact)


def _activer(
    etudes: str = RegimeTva.TVA_20, formations: str = RegimeTva.EXONERATION_FORMATION
) -> None:
    r = services.reglages()
    r.regime_etudes = etudes
    r.regime_formations = formations
    r.active = True
    r.save()


def _encaisser(
    org: Organisation, montant: int = 12900, code: str = "credits:3", ref: str = "ref-1"
) -> Encaissement:
    return Encaissement.objects.create(
        organisation=org, formule_code=code, montant_cents=montant,
        reference_facture=ref, paye_le=datetime(2026, 12, 8, 10, tzinfo=UTC),
    )


def test_rien_n_est_emis_tant_que_la_facturation_n_est_pas_activee(temoin: Temoin) -> None:
    _encaisser(_organisation())
    assert not Facture.objects.exists()
    assert not temoin.envoyes


def test_un_paiement_fait_une_facture_numerotee_et_envoyee(temoin: Temoin) -> None:
    _activer()
    org = _organisation()
    _encaisser(org, ref="a")
    _encaisser(org, ref="b")

    numeros = sorted(Facture.objects.values_list("numero", flat=True))
    annee = timezone.localtime().year
    assert numeros == [f"F-{annee}-00001", f"F-{annee}-00002"]
    assert len(temoin.envoyes) == 2
    envoi = temoin.envoyes[0]
    assert envoi["recipient_email"] == "client@exemple.fr"
    assert envoi["attachments"][0].filename.startswith("Facture-F-")


def test_la_tva_a_20_pourcent_se_ventile_au_centime(temoin: Temoin) -> None:
    _activer()
    _encaisser(_organisation(), montant=12900)
    f = Facture.objects.get()
    assert (f.total_ht_cents, f.total_tva_cents, f.total_ttc_cents) == (10750, 2150, 12900)
    html = services.html_de(f)
    assert "TVA 20 %" in html
    assert "107,50" in html and "21,50" in html and "129,00" in html


@pytest.mark.parametrize("ttc", [1, 99, 5900, 18900, 149000, 3333])
def test_ht_plus_tva_egale_toujours_le_ttc(ttc: int) -> None:
    ht, tva = services.ventiler(ttc, 2000)
    assert ht + tva == ttc
    assert abs(ht * 1.2 - ttc) <= 1


def test_franchise_en_base_porte_sa_mention_et_aucune_tva(temoin: Temoin) -> None:
    _activer(etudes=RegimeTva.FRANCHISE)
    _encaisser(_organisation())
    f = Facture.objects.get()
    assert f.total_tva_cents == 0
    assert f.total_ht_cents == f.total_ttc_cents
    assert "293 B du CGI" in services.html_de(f)


def test_une_formation_suit_le_regime_des_formations(temoin: Temoin) -> None:
    _activer()
    Formation.objects.create(titre="Créer sa micro-entreprise", slug="micro")
    _encaisser(_organisation(), code="micro")
    f = Facture.objects.get()
    assert f.regime_tva == RegimeTva.EXONERATION_FORMATION
    assert f.total_tva_cents == 0
    assert "Formation — Créer sa micro-entreprise" in services.html_de(f)
    assert "261-4-4°" in services.html_de(f)


def test_un_paiement_n_a_jamais_deux_factures(temoin: Temoin) -> None:
    _activer()
    e = _encaisser(_organisation())
    premiere = Facture.objects.get()
    assert services.emettre(e) == premiere
    assert Facture.objects.count() == 1


def test_une_facture_emise_ne_change_plus(temoin: Temoin) -> None:
    _activer()
    org = _organisation()
    _encaisser(org)
    f = Facture.objects.get()
    org.raison_sociale = "Autre nom"
    org.save()
    r = services.reglages()
    r.raison_sociale = "Nouveau nom vendeur"
    r.save()
    html = services.html_de(Facture.objects.get(pk=f.pk))
    assert "Boulangerie Durand" in html and "Autre nom" not in html
    assert "Nouveau nom vendeur" not in html


def test_le_html_echappe_ce_qui_vient_du_client(temoin: Temoin) -> None:
    _activer()
    contact = Customer.objects.create(email="x@exemple.fr")
    org = orgas.creer_organisation(raison_sociale="<script>alert(1)</script>", contact=contact)
    _encaisser(org)
    html = services.html_de(Facture.objects.get())
    assert "<script>" not in html and "&lt;script&gt;" in html


def test_l_activation_refuse_des_reglages_incomplets(client_admin: Any) -> None:
    reponse = client_admin.put(
        "/api/dashboard/facturation/reglages/",
        data=json.dumps({"active": True}), content_type="application/json",
    )
    assert reponse.status_code == 409
    assert "régime de TVA" in reponse.json()["erreur"]
    ok = client_admin.put(
        "/api/dashboard/facturation/reglages/",
        data=json.dumps({"regime_etudes": "tva_20", "regime_formations": "exoneration_formation",
                         "active": True}),
        content_type="application/json",
    ).json()
    assert ok["active"] is True and ok["manques"] == []


def test_un_paiement_d_avant_l_activation_se_facture_a_la_main(
    client_admin: Any, temoin: Temoin
) -> None:
    e = _encaisser(_organisation())
    liste = client_admin.get("/api/dashboard/facturation/factures/").json()
    assert [x["id"] for x in liste["sans_facture"]] == [str(e.pk)]
    refus = client_admin.post(f"/api/dashboard/facturation/encaissements/{e.pk}/emettre/")
    assert refus.status_code == 409
    _activer()
    cree = client_admin.post(f"/api/dashboard/facturation/encaissements/{e.pk}/emettre/")
    assert cree.status_code == 201
    assert cree.json()["envoyee_le"] is not None


def test_le_lien_signe_ne_sert_que_sa_facture(temoin: Temoin) -> None:
    _activer()
    _encaisser(_organisation())
    f = Facture.objects.get()
    assert services.facture_du_jeton(services.jeton_de(f)) == f
    assert services.facture_du_jeton(services.jeton_de(f) + "x") is None
    assert Client().get("/f/faux/Facture.pdf").status_code == 404


def test_l_espace_client_ne_voit_que_ses_factures(temoin: Temoin, monkeypatch: Any) -> None:
    from facturation import vues

    _activer()
    a = _organisation()
    autre = orgas.creer_organisation(
        raison_sociale="Autre", contact=Customer.objects.create(email="o@exemple.fr")
    )
    _encaisser(a, ref="a")
    _encaisser(autre, ref="b")
    fa = Facture.objects.get(organisation=a)
    fb = Facture.objects.get(organisation=autre)
    # Appel direct de la vue décorée, sans jeton : on teste le cloisonnement.
    requete = mock.Mock(GET={})
    corps = json.loads(vues.factures_espace.__wrapped__.__wrapped__(requete, None, a).content)
    assert [x["numero"] for x in corps["factures"]] == [fa.numero]
    monkeypatch.setattr(services, "pdf_de", lambda f: b"%PDF")
    refus = vues.facture_espace_pdf.__wrapped__.__wrapped__(requete, None, a, str(fb.pk))
    assert refus.status_code == 404


def test_un_echec_d_envoi_est_note_et_ne_perd_pas_la_facture() -> None:
    class Panne:
        def send_delivery_email(self, **_: Any) -> EmailSendResult:
            raise RuntimeError("prestataire indisponible")

    _activer()
    with mock.patch("integrations.brevo.get_transactional_email_client", return_value=Panne()):
        _encaisser(_organisation())
    f = Facture.objects.get()
    assert f.envoyee_le is None
    assert "prestataire indisponible" in f.erreur_envoi
    assert timezone.now() >= f.emise_le


# --- Relecture du 09/12/2026 ---------------------------------------------------


def test_une_file_en_panne_ne_casse_pas_le_paiement(monkeypatch: pytest.MonkeyPatch) -> None:
    """La mise en file qui lève ne remonte pas à la livraison de l'achat."""
    from facturation import tasks

    monkeypatch.setattr(tasks.facturer, "delay", mock.Mock(side_effect=ConnectionError("redis")))
    encaissement = _encaisser(_organisation())  # ne lève pas
    assert Encaissement.objects.filter(pk=encaissement.pk).exists()


def test_le_lien_valide_sert_le_pdf_de_sa_facture(temoin: Temoin) -> None:
    _activer()
    _encaisser(_organisation())
    f = Facture.objects.get()
    from django.urls import reverse

    chemin = reverse("facture-publique", kwargs={"jeton": services.jeton_de(f), "nom": "x.pdf"})
    reponse = Client().get(chemin)
    assert reponse.status_code == 200
    assert reponse["Content-Type"] == "application/pdf"
    assert reponse["X-Robots-Tag"] == "noindex"
    assert services.lien_de(f).endswith(f"/Facture-{f.numero}.pdf")


def test_une_vente_inconnue_n_est_pas_facturee_au_hasard(temoin: Temoin) -> None:
    from monitoring.models import OperationalIncident

    _activer()
    _encaisser(_organisation(), code="inconnu-du-catalogue")
    assert not Facture.objects.exists()
    incident = OperationalIncident.objects.get(details__type="facture_non_emise")
    assert "non identifiée" in incident.details["motif"]


def test_un_client_hors_de_france_n_est_pas_facture_d_office_avec_tva(temoin: Temoin) -> None:
    _activer()
    org = _organisation()
    e = Encaissement.objects.create(
        organisation=org, formule_code="credits:2", montant_cents=5000, reference_facture="be",
        paye_le=timezone.now(), client_facturation={"nom": "SPRL Dupont", "pays": "BE"},
    )
    assert not Facture.objects.exists()
    with pytest.raises(services.EmissionRefusee):
        services.emettre(e)
    assert services.emettre(e, forcer=True).client["pays"] == "BE"


def test_le_nom_et_l_adresse_saisis_au_paiement_vont_sur_la_facture(temoin: Temoin) -> None:
    from facturation.client import client_depuis_stripe

    saisi = client_depuis_stripe({"customer_details": {"name": "SARL Durand", "address": {
        "line1": "3 rue Nationale", "postal_code": "59000", "city": "Lille", "country": "fr"}}})
    assert saisi == {"nom": "SARL Durand", "adresse": "3 rue Nationale\n59000 Lille", "pays": "FR"}
    _activer()
    Encaissement.objects.create(
        organisation=_organisation(), formule_code="credits:1", montant_cents=5900,
        reference_facture="adr", paye_le=timezone.now(), client_facturation=saisi,
    )
    html = services.html_de(Facture.objects.get())
    assert "SARL Durand" in html and "59000 Lille" in html


def test_un_siret_ou_un_email_mal_forme_empeche_l_activation() -> None:
    r = services.reglages()
    r.regime_etudes = RegimeTva.TVA_20
    r.regime_formations = RegimeTva.FRANCHISE
    assert services.manques(r) == []
    r.siret = "751 737"
    r.email = "pas-une-adresse"
    absents = services.manques(r)
    assert any("SIRET" in x for x in absents) and any("e-mail" in x for x in absents)


def test_la_facture_n_est_envoyee_qu_une_fois(temoin: Temoin) -> None:
    _activer()
    _encaisser(_organisation())
    f = Facture.objects.get()
    assert services.envoyer(f) is False  # déjà prise par la tâche
    assert len(temoin.envoyes) == 1
    assert services.envoyer(f, renvoi=True) is True
    assert len(temoin.envoyes) == 2


@pytest.mark.parametrize("ttc", [1, 5, 99, 101, 12900, 5900, 123457])
def test_la_ventilation_entiere_tient_au_centime(ttc: int) -> None:
    ht, tva = services.ventiler(ttc, 2000)
    assert ht + tva == ttc
    assert abs(ht * 1.2 - ttc) <= 0.6


def test_la_remise_a_zero_refuse_sans_lever_quand_des_factures_existent(
    temoin: Temoin, monkeypatch: pytest.MonkeyPatch
) -> None:
    from io import StringIO

    from django.core.management import call_command

    from organisations.management.commands.reinitialiser_la_plateforme import phrase_attendue

    _activer()
    _encaisser(_organisation())
    monkeypatch.setenv("EVKHA_REINITIALISER", phrase_attendue())
    sortie = StringIO()
    call_command("reinitialiser_la_plateforme", stdout=sortie)  # ne lève pas
    assert "REFUSÉE" in sortie.getvalue()
    assert Facture.objects.count() == 1


def test_un_remboursement_nomme_la_facture_a_annuler_par_un_avoir(temoin: Temoin) -> None:
    from paiement import abonnements

    from monitoring.models import IncidentSeverity, OperationalIncident

    _activer()
    _encaisser(_organisation(), ref="in_123")
    numero = Facture.objects.get().numero
    abonnements._signaler_un_paiement_repris(
        {"invoice": "in_123", "payment_intent": "pi_1", "amount": 12900, "currency": "eur"},
        titre="Paiement rembourse", gravite=IncidentSeverity.HIGH, type_incident="remboursement",
    )
    details = OperationalIncident.objects.get(details__type="remboursement").details
    assert details["facture"] == numero
    assert "avoir" in details["avoir"]
