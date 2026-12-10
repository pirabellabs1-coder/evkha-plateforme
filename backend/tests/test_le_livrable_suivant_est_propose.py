"""Après une livraison, proposer le livrable suivant — sans jamais rien envoyer seul.

Stratégie commerciale du 19/11/2026 : « Aujourd'hui, rien dans la plateforme
ne propose le livrable suivant. » Demande du 09/12/2026 : le faire sur le
modèle de la relance des paniers, la gérante relit et envoie.

Ce que ces tests tiennent :

1. la proposition vient APRÈS le délai, et pas après le délai maximal ;
2. on propose le premier livrable SUIVANT que le projet n'a pas ;
3. une seule proposition par projet, même avec deux livraisons ;
4. jamais à qui a refusé, s'est désinscrit, a été effacé ou rebondit ;
5. ce qui part est l'aperçu, mot pour mot, avec le lien de refus — et un
   aperçu périmé n'envoie rien ; aucune phrase ne s'accorde avec le livrable ;
6. un échec d'envoi laisse la proposition en liste ET son incident ; un
   double clic n'envoie qu'une fois ;
7. le lien de refus demande avant d'exécuter, tient, et marche même quand
   l'envoi est interrompu après le départ du courriel.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any

import pytest
from django.test import Client, RequestFactory
from django.utils import timezone

from audience.adresses import empreinte
from audience.models import Contact, Opposition
from catalog.models import DeliverableType, Offer
from customers.models import Customer
from delivery.models import DeliveryBatch, DeliveryStatus
from orders import suites
from orders.models import Order, OrderStatus, RefusDesSuggestions, SuiteProposee

pytestmark = pytest.mark.django_db

MAINTENANT = timezone.now()


def _offre(type_document: str) -> Offer:
    objet, _ = Offer.objects.get_or_create(
        slug=f"offre-{type_document}",
        defaults={"name": type_document, "deliverable_type": type_document},
    )
    return objet


_compteur = iter(range(10_000))


def _commande(
    client: Customer,
    type_document: str,
    *,
    livree_il_y_a: timedelta | None = timedelta(days=10),
    statut: str = OrderStatus.DELIVERED,
    envoi: str = DeliveryStatus.SENT,
    **autres: Any,
) -> Order:
    commande = Order.objects.create(
        systeme_order_id=f"cmd-{next(_compteur)}",
        customer=client,
        offer=_offre(type_document),
        status=statut,
        **autres,
    )
    if livree_il_y_a is not None:
        DeliveryBatch.objects.create(
            order=commande,
            status=envoi,
            recipient_email=client.email,
            sent_at=MAINTENANT - livree_il_y_a,
        )
    return commande


@pytest.fixture
def porteur() -> Customer:
    return Customer.objects.create(email="porteur@exemple.fr", first_name="Marie")


def _proposes(maintenant: datetime = MAINTENANT) -> list[tuple[str, str]]:
    return [(str(c.commande.id), c.propose) for c in suites.candidates(maintenant)]


# ── 1. Le délai ──────────────────────────────────────────────────────────────


def test_apres_une_semaine_le_livrable_suivant_est_propose(porteur: Customer) -> None:
    """Sur le code d'avant : aucune proposition, nulle part."""
    commande = _commande(porteur, DeliverableType.MARKET_STUDY)
    assert _proposes() == [(str(commande.id), DeliverableType.BUSINESS_PLAN)]


@pytest.mark.parametrize("age", [timedelta(days=3), timedelta(days=121)])
def test_ni_trop_tot_ni_trop_tard(porteur: Customer, age: timedelta) -> None:
    _commande(porteur, DeliverableType.MARKET_STUDY, livree_il_y_a=age)
    assert _proposes() == []


def test_un_document_jamais_parti_n_appelle_aucune_suite(porteur: Customer) -> None:
    """Un envoi en échec n'est pas une livraison : le client n'a rien lu."""
    _commande(porteur, DeliverableType.MARKET_STUDY, envoi=DeliveryStatus.FAILED)
    assert _proposes() == []


# ── 2. Le parcours ───────────────────────────────────────────────────────────


def test_on_saute_ce_que_le_projet_a_deja(porteur: Customer) -> None:
    """Marché livré, business plan déjà commandé : on propose la stratégie."""
    commande = _commande(porteur, DeliverableType.MARKET_STUDY)
    _commande(
        porteur, DeliverableType.BUSINESS_PLAN,
        livree_il_y_a=None, statut=OrderStatus.PROCESSING,
    )
    assert _proposes() == [(str(commande.id), DeliverableType.BUSINESS_STRATEGY)]


def test_une_commande_annulee_ne_compte_pas_comme_possedee(porteur: Customer) -> None:
    """Contre-épreuve : un business plan annulé n'a jamais été reçu."""
    commande = _commande(porteur, DeliverableType.MARKET_STUDY)
    _commande(
        porteur, DeliverableType.BUSINESS_PLAN,
        livree_il_y_a=None, statut=OrderStatus.CANCELLED,
    )
    assert _proposes() == [(str(commande.id), DeliverableType.BUSINESS_PLAN)]


def test_on_ne_propose_jamais_de_revenir_en_arriere(porteur: Customer) -> None:
    """La stratégie est la dernière marche : rien après elle, même si la
    concurrence manque au projet."""
    _commande(porteur, DeliverableType.BUSINESS_STRATEGY)
    assert _proposes() == []


def test_les_projets_ne_se_melangent_pas() -> None:
    """Le business plan d'UN client de l'abonnée n'éteint pas la proposition
    faite pour un AUTRE de ses clients."""
    from organisations.models import ClientFinal, Projet
    from tests.test_cycle_de_l_abonnement import Abonne

    abonnee = Abonne()
    fiche = ClientFinal.objects.create(
        organisation=abonnee.organisation, raison_sociale="Café Lumière"
    )
    a = Projet.objects.create(client=fiche, nom="Café Lumière")
    b = Projet.objects.create(client=fiche, nom="Boulangerie Soleil")
    commande_a = _commande(
        abonnee.contact, DeliverableType.MARKET_STUDY,
        organisation=abonnee.organisation, projet=a,
    )
    _commande(
        abonnee.contact, DeliverableType.BUSINESS_PLAN,
        organisation=abonnee.organisation, projet=b, livree_il_y_a=timedelta(days=40),
    )
    proposes = dict(_proposes())
    assert proposes[str(commande_a.id)] == DeliverableType.BUSINESS_PLAN


# ── 3. Une proposition par projet ────────────────────────────────────────────


def test_deux_livraisons_du_meme_projet_une_seule_proposition(porteur: Customer) -> None:
    """Concurrence puis marché : sans la règle, le business plan était proposé
    deux fois au même porteur."""
    _commande(porteur, DeliverableType.COMPETITOR_STUDY, livree_il_y_a=timedelta(days=30))
    marche = _commande(porteur, DeliverableType.MARKET_STUDY, livree_il_y_a=timedelta(days=9))
    assert _proposes() == [(str(marche.id), DeliverableType.BUSINESS_PLAN)]


def test_un_type_deja_propose_au_projet_ne_l_est_plus(porteur: Customer) -> None:
    ancienne = _commande(
        porteur, DeliverableType.COMPETITOR_STUDY, livree_il_y_a=timedelta(days=60)
    )
    SuiteProposee.objects.create(
        commande=ancienne,
        livrable_propose=DeliverableType.BUSINESS_PLAN,
        envoyee_le=MAINTENANT - timedelta(days=50),
    )
    # Le marché a été acheté depuis : sa suite serait encore le business plan.
    _commande(porteur, DeliverableType.MARKET_STUDY)
    assert _proposes() == []


# ── 4. Jamais à qui a dit non ────────────────────────────────────────────────


@pytest.mark.parametrize("cas", ["refus", "opposition", "desinscrit", "rebond"])
def test_jamais_a_qui_a_dit_non(porteur: Customer, cas: str) -> None:
    _commande(porteur, DeliverableType.MARKET_STUDY)
    trace = empreinte(porteur.email)
    if cas == "refus":
        RefusDesSuggestions.objects.create(empreinte=trace)
    elif cas == "opposition":
        Opposition.objects.create(empreinte=trace)
    elif cas == "desinscrit":
        Contact.objects.create(
            email=porteur.email,
            lettre_le=MAINTENANT - timedelta(days=90),
            desinscrit_le=MAINTENANT - timedelta(days=5),
        )
    else:
        Contact.objects.create(email=porteur.email, rebond_le=MAINTENANT)
    assert _proposes() == []


def test_un_contact_reinscrit_depuis_est_de_nouveau_joignable(porteur: Customer) -> None:
    """Contre-épreuve : une désinscription suivie d'une réinscription ne vaut
    plus refus."""
    commande = _commande(porteur, DeliverableType.MARKET_STUDY)
    Contact.objects.create(
        email=porteur.email,
        desinscrit_le=MAINTENANT - timedelta(days=90),
        lettre_le=MAINTENANT - timedelta(days=5),
    )
    assert _proposes() == [(str(commande.id), DeliverableType.BUSINESS_PLAN)]


def test_un_refus_ecrit_en_majuscules_est_reconnu() -> None:
    client = Customer.objects.create(email="Marie.Dupont@Exemple.fr")
    _commande(client, DeliverableType.MARKET_STUDY)
    RefusDesSuggestions.objects.create(empreinte=empreinte("marie.dupont@exemple.fr"))
    assert _proposes() == []


# ── 5 et 6. L'envoi ──────────────────────────────────────────────────────────


def _boite_aux_lettres(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Remplace l'envoi réel : chaque courriel est gardé, et « part »."""
    from organisations import courriels

    boite: list[dict[str, Any]] = []

    def garder(**kwargs: Any) -> bool:
        boite.append(kwargs)
        return True

    monkeypatch.setattr(courriels, "_envoyer", garder)
    return boite


@pytest.fixture
def envoyes(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    return _boite_aux_lettres(monkeypatch)


def _admin(
    chemin: str, methode: str = "get", corps: dict[str, Any] | None = None
) -> Any:
    from tests.conftest import JETON_ADMIN

    appel = getattr(Client(raise_request_exception=False), methode)
    options: dict[str, Any] = {"headers": {"Authorization": f"Bearer {JETON_ADMIN}"}}
    if corps is not None:
        options |= {"data": json.dumps(corps), "content_type": "application/json"}
    return appel(f"/api/dashboard/supervision/suites/{chemin}", **options)


def _apercu(commande: Order) -> dict[str, Any]:
    """L'aperçu tel que l'écran l'affiche pour cette commande."""
    for ligne in _admin("").json()["suites"]:
        if ligne["id"] == str(commande.id):
            return dict(ligne["apercu"])
    raise AssertionError("commande absente de la liste")


def _ecarter(commande: Order, empreinte_lue: str | None = None) -> Any:
    """Le clic « Écarter » : lui aussi porte l'empreinte de ce qui est affiché."""
    if empreinte_lue is None:
        empreinte_lue = _apercu(commande)["empreinte"]
    return _admin(f"{commande.id}/ecarter/", "post", {"empreinte": empreinte_lue})


def _envoyer(commande: Order, empreinte_lue: str | None = None) -> Any:
    """Le clic « Envoyer » : avec l'empreinte de l'aperçu affiché."""
    if empreinte_lue is None:
        empreinte_lue = _apercu(commande)["empreinte"]
    return _admin(f"{commande.id}/envoyer/", "post", {"empreinte": empreinte_lue})


def test_ce_qui_part_est_l_apercu_mot_pour_mot(
    porteur: Customer, envoyes: list[dict[str, Any]]
) -> None:
    commande = _commande(porteur, DeliverableType.MARKET_STUDY)

    liste = _admin("").json()["suites"]
    assert [s["id"] for s in liste] == [str(commande.id)]
    apercu = liste[0]["apercu"]

    reponse = _envoyer(commande, apercu["empreinte"])

    assert reponse.status_code == 200, reponse.content
    assert len(envoyes) == 1
    courriel = envoyes[0]
    assert courriel["destinataire"] == porteur.email
    assert courriel["sujet"] == apercu["sujet"]
    from html import escape

    for phrase in apercu["phrases"]:
        assert escape(phrase) in courriel["corps_html"]
    suite = SuiteProposee.objects.get(commande=commande)
    assert f"/s/arret/{suite.jeton}/" in courriel["corps_html"]
    # Le bouton « Se désabonner » des messageries poste sur le même lien.
    assert courriel["entetes"]["List-Unsubscribe"].endswith(f"/s/arret/{suite.jeton}/>")
    assert courriel["entetes"]["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
    assert suite.livrable_propose == DeliverableType.BUSINESS_PLAN
    assert suite.envoyee_le is not None
    # Envoyée : elle quitte la liste.
    assert _admin("").json()["suites"] == []


def test_le_message_propose_sans_presser_et_au_vous(porteur: Customer) -> None:
    commande = _commande(porteur, DeliverableType.MARKET_STUDY)
    texte = suites.message(suites.candidates(MAINTENANT)[0])
    tout = " ".join([texte.sujet, texte.titre, *texte.phrases])
    assert "business plan" in tout
    assert "étude de marché" in tout
    assert "serait" in tout, "un avis au conditionnel, pas une injonction"
    assert " tu " not in f" {tout} "
    # Le porteur sans organisation commande depuis la page publique.
    assert texte.lien.endswith("/etudes")
    assert commande.organisation_id is None


@pytest.mark.parametrize("livre", suites.PARCOURS[:-1])
def test_aucune_phrase_ne_s_accorde_avec_le_livrable(
    porteur: Customer, livre: str
) -> None:
    """« Votre étude de marché vous a été remis » : l'accord calculé se
    trompait. Vise la classe (règle 4) : aucun participe ni pronom qui
    reprenne le livrable, pour chaque livrable du parcours."""
    _commande(porteur, livre)
    texte = suites.message(suites.candidates(MAINTENANT)[0])
    tout = f" {' '.join([texte.sujet, texte.titre, *texte.phrases, texte.bouton])} "
    tout = tout.replace(" il y a ", " ")  # impersonnel : ne reprend rien
    accords = (
        " été remis", " été remise", " il ", " elle ",
        " le commander", " la commander", " qu'il ", " qu'elle ",
    )
    for accord in accords:
        assert accord not in tout, accord


def test_un_abonne_commande_depuis_son_espace() -> None:
    from organisations.models import ClientFinal, Projet
    from tests.test_cycle_de_l_abonnement import Abonne

    abonnee = Abonne()
    fiche = ClientFinal.objects.create(
        organisation=abonnee.organisation, raison_sociale="Café Lumière"
    )
    projet = Projet.objects.create(client=fiche, nom="Café Lumière")
    _commande(
        abonnee.contact, DeliverableType.MARKET_STUDY,
        organisation=abonnee.organisation, projet=projet,
    )
    texte = suites.message(suites.candidates(MAINTENANT)[0])
    assert texte.lien.endswith("/espace/commander")
    assert "« Café Lumière »" in texte.phrases[0]


def test_un_echec_d_envoi_garde_l_incident_et_la_proposition(
    porteur: Customer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Le prestataire refuse. Avant, la transaction annulée emportait l'incident
    que `courriels._envoyer` venait d'ouvrir : l'échec ne se voyait nulle part."""
    from integrations import brevo
    from monitoring.models import OperationalIncident

    class EnPanne:
        def send_delivery_email(self, **_: Any) -> Any:
            raise RuntimeError("prestataire indisponible")

    monkeypatch.setattr(brevo, "get_transactional_email_client", EnPanne)
    commande = _commande(porteur, DeliverableType.MARKET_STUDY)

    reponse = _envoyer(commande)

    assert reponse.status_code == 503
    assert OperationalIncident.objects.filter(title="Courriel non envoyé").count() == 1
    # La proposition revient en liste, et le prochain essai garde le même lien.
    suite = SuiteProposee.objects.get(commande=commande)
    assert suite.echouee_le is not None and suite.envoyee_le is None
    jeton = suite.jeton
    assert [s["id"] for s in _admin("").json()["suites"]] == [str(commande.id)]

    boite = _boite_aux_lettres(monkeypatch)
    assert _envoyer(commande).status_code == 200
    suite.refresh_from_db()
    assert suite.jeton == jeton and suite.envoyee_le is not None and suite.echouee_le is None
    assert f"/s/arret/{jeton}/" in boite[0]["corps_html"]


def test_un_echec_peut_etre_ecarte(
    porteur: Customer, monkeypatch: pytest.MonkeyPatch
) -> None:
    from organisations import courriels

    monkeypatch.setattr(courriels, "_envoyer", lambda **_: False)
    commande = _commande(porteur, DeliverableType.MARKET_STUDY)
    assert _envoyer(commande).status_code == 503
    assert _ecarter(commande).status_code == 200
    assert _admin("").json()["suites"] == []


def test_le_lien_de_refus_marche_meme_si_l_envoi_est_interrompu(
    porteur: Customer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Le courriel est parti, puis le processus tombe avant de le noter. Avant,
    la ligne et son jeton étaient annulés avec la transaction : le client
    recevait un lien de refus qui rendait 404."""
    from organisations import courriels

    liens: list[str] = []

    def part_puis_tombe(**kwargs: Any) -> bool:
        liens.append(kwargs["lien_d_arret"])
        raise RuntimeError("processus interrompu")

    monkeypatch.setattr(courriels, "proposer_la_suite", part_puis_tombe)
    commande = _commande(porteur, DeliverableType.MARKET_STUDY)

    assert _envoyer(commande).status_code == 500
    chemin = liens[0].split("://", 1)[-1].split("/", 1)[1]
    assert Client().post(f"/{chemin}").status_code == 200
    assert RefusDesSuggestions.objects.count() == 1
    # On ne sait pas si le courriel est parti : on ne le repropose pas.
    assert _admin("").json()["suites"] == []


def test_un_second_clic_n_envoie_rien(
    porteur: Customer, envoyes: list[dict[str, Any]]
) -> None:
    commande = _commande(porteur, DeliverableType.MARKET_STUDY)
    lue = _apercu(commande)["empreinte"]
    assert _envoyer(commande, lue).status_code == 200
    assert _envoyer(commande, lue).status_code == 409
    assert len(envoyes) == 1


def test_l_envoi_recalcule_avant_de_partir(
    porteur: Customer, envoyes: list[dict[str, Any]]
) -> None:
    """Le client a commandé le business plan entre l'affichage et le clic."""
    commande = _commande(porteur, DeliverableType.MARKET_STUDY)
    lue = _apercu(commande)["empreinte"]
    _commande(
        porteur, DeliverableType.BUSINESS_PLAN,
        livree_il_y_a=None, statut=OrderStatus.PROCESSING,
    )
    # L'aperçu lu proposait le business plan : rien ne part.
    perime = _envoyer(commande, lue)
    assert perime.status_code == 409
    assert "a changé" in perime.json()["error"]
    assert envoyes == []
    assert not SuiteProposee.objects.exists()
    # Relu, il propose la stratégie : c'est elle qui part.
    assert "stratégie" in " ".join(_apercu(commande)["phrases"]).lower()
    assert _envoyer(commande).status_code == 200
    assert (
        SuiteProposee.objects.get(commande=commande).livrable_propose
        == DeliverableType.BUSINESS_STRATEGY
    )


def test_un_envoi_sans_apercu_est_refuse(
    porteur: Customer, envoyes: list[dict[str, Any]]
) -> None:
    commande = _commande(porteur, DeliverableType.MARKET_STUDY)
    assert _admin(f"{commande.id}/envoyer/", "post").status_code == 400
    assert envoyes == []


def test_ecarter_retire_sans_rien_envoyer(
    porteur: Customer, envoyes: list[dict[str, Any]]
) -> None:
    commande = _commande(porteur, DeliverableType.MARKET_STUDY)
    assert _ecarter(commande).status_code == 200
    assert envoyes == []
    assert SuiteProposee.objects.get(commande=commande).ecartee_le is not None
    assert _admin("").json()["suites"] == []


def test_l_ecran_est_reserve_a_l_administration(porteur: Customer) -> None:
    commande = _commande(porteur, DeliverableType.MARKET_STUDY)
    assert Client().get("/api/dashboard/supervision/suites/").status_code in (401, 403)
    assert (
        Client().post(f"/api/dashboard/supervision/suites/{commande.id}/envoyer/")
        .status_code in (401, 403)
    )


def test_un_identifiant_qui_n_est_pas_un_uuid_rend_404() -> None:
    assert _admin("pas-un-uuid/envoyer/", "post").status_code == 404


# ── 7. Le lien de refus ──────────────────────────────────────────────────────


def _suite_envoyee(porteur: Customer) -> SuiteProposee:
    commande = _commande(porteur, DeliverableType.MARKET_STUDY)
    return SuiteProposee.objects.create(
        commande=commande,
        livrable_propose=DeliverableType.BUSINESS_PLAN,
        destinataire=porteur.email,
        envoyee_le=MAINTENANT,
    )


def test_le_lien_de_refus_demande_avant_d_executer(porteur: Customer) -> None:
    """Les antivirus de messagerie ouvrent chaque lien : un GET ne refuse rien."""
    suite = _suite_envoyee(porteur)
    reponse = Client().get(f"/s/arret/{suite.jeton}/")
    assert reponse.status_code == 200
    assert "<form method='post'>" in reponse.content.decode()
    assert not RefusDesSuggestions.objects.exists()


def test_le_refus_tient_pour_toutes_les_commandes_suivantes(porteur: Customer) -> None:
    suite = _suite_envoyee(porteur)
    assert Client().post(f"/s/arret/{suite.jeton}/").status_code == 200
    assert Client().post(f"/s/arret/{suite.jeton}/").status_code == 200  # idempotent
    assert RefusDesSuggestions.objects.count() == 1

    # Un autre projet du même client, livré depuis : plus rien ne lui est proposé.
    autre = Customer.objects.create(email="autre@exemple.fr")
    _commande(autre, DeliverableType.MARKET_STUDY)
    assert [c.destinataire for c in suites.candidates(MAINTENANT)] == [autre.email]
    # Et l'adresse n'est pas gardée en clair.
    assert porteur.email not in json.dumps(
        list(RefusDesSuggestions.objects.values_list("empreinte", flat=True))
    )


def test_un_jeton_inconnu_rend_404() -> None:
    import uuid

    assert Client().get(f"/s/arret/{uuid.uuid4()}/").status_code == 404


def test_la_vue_d_envoi_appelee_directement(
    porteur: Customer, envoyes: list[dict[str, Any]]
) -> None:
    """Même chemin que la relance des paniers : la vue seule, sans le jeton."""
    from dashboard import supervision

    commande = _commande(porteur, DeliverableType.MARKET_STUDY)
    requete = RequestFactory().post(
        "/",
        data=json.dumps({"empreinte": _apercu(commande)["empreinte"]}),
        content_type="application/json",
    )
    reponse = supervision.envoyer_la_suite(requete, commande.id)
    assert reponse.status_code == 200
    assert len(envoyes) == 1


def test_l_envoi_refuse_une_livraison_trop_recente(
    porteur: Customer, envoyes: list[dict[str, Any]]
) -> None:
    """La liste filtre le délai en SQL ; l'envoi, lui, ne passe que par
    `candidate`. Sans ce test, retirer le délai de `candidate` ne cassait rien,
    et un appel direct envoyait le lendemain de la livraison."""
    commande = _commande(porteur, DeliverableType.MARKET_STUDY, livree_il_y_a=timedelta(days=2))
    assert _envoyer(commande, "aperçu-quelconque").status_code == 409
    assert envoyes == []


# ── 8. Les constats de la relecture indépendante ─────────────────────────────


def test_le_message_date_la_livraison(porteur: Customer) -> None:
    """« il y a quelques jours » était faux jusqu'à quatre mois après."""
    from core.dates import date_francaise

    _commande(porteur, DeliverableType.MARKET_STUDY, livree_il_y_a=timedelta(days=90))
    trouvee = suites.candidates(MAINTENANT)[0]
    phrase = suites.message(trouvee).phrases[0]
    assert "quelques jours" not in phrase
    assert date_francaise(timezone.localtime(trouvee.livre_le).date()) in phrase


def test_ecarter_un_apercu_perime_n_ecarte_rien(
    porteur: Customer, envoyes: list[dict[str, Any]]
) -> None:
    """L'écran proposait le business plan ; le projet l'a commandé depuis.
    Écarter retirait pour toujours la stratégie, que personne n'avait vue."""
    commande = _commande(porteur, DeliverableType.MARKET_STUDY)
    lue = _apercu(commande)["empreinte"]
    _commande(
        porteur, DeliverableType.BUSINESS_PLAN,
        livree_il_y_a=None, statut=OrderStatus.PROCESSING,
    )
    assert _ecarter(commande, lue).status_code == 409
    assert not SuiteProposee.objects.exists()
    assert _admin(f"{commande.id}/ecarter/", "post").status_code == 400


def test_sans_racine_publique_rien_ne_part_et_rien_ne_se_bloque(
    porteur: Customer, envoyes: list[dict[str, Any]], settings: Any
) -> None:
    """Un lien de refus impossible levait APRÈS la réservation : une ligne
    sans date restait, la proposition disparaissait sans courriel."""
    commande = _commande(porteur, DeliverableType.MARKET_STUDY)
    lue = _apercu(commande)["empreinte"]
    settings.EVKHA_BASE_URL = ""

    reponse = _envoyer(commande, lue)

    assert reponse.status_code == 503
    assert "EVKHA_BASE_URL" in reponse.json()["error"]
    assert envoyes == []
    assert not SuiteProposee.objects.exists()
    assert [s["id"] for s in _admin("").json()["suites"]] == [str(commande.id)]


def test_un_envoi_interrompu_se_voit_et_se_remet_en_liste(porteur: Customer) -> None:
    commande = _commande(porteur, DeliverableType.MARKET_STUDY)
    suite = SuiteProposee.objects.create(
        commande=commande,
        livrable_propose=DeliverableType.BUSINESS_PLAN,
        destinataire=porteur.email,
    )
    # Tout juste réservé : peut-être en cours d'envoi, rien à dire encore.
    assert _admin("").json()["interrompues"] == []
    assert _admin(f"{commande.id}/reprendre/", "post").status_code == 404
    SuiteProposee.objects.filter(pk=suite.pk).update(
        updated_at=timezone.now() - suites.INTERRUPTION - timedelta(minutes=1)
    )

    liste = _admin("").json()
    assert liste["suites"] == []
    assert [i["id"] for i in liste["interrompues"]] == [str(commande.id)]

    assert _admin(f"{commande.id}/reprendre/", "post").status_code == 200
    liste = _admin("").json()
    assert liste["interrompues"] == []
    assert [s["id"] for s in liste["suites"]] == [str(commande.id)]
    suite.refresh_from_db()
    assert suite.echouee_le is not None  # même ligne, même jeton


def test_une_relance_vers_une_autre_adresse_est_refusee(
    porteur: Customer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Le premier courriel est peut-être parti malgré l'échec, avec un lien de
    refus qui vaut pour l'ancienne adresse : relancer vers la nouvelle le
    rendrait faux."""
    from organisations import courriels

    monkeypatch.setattr(courriels, "_envoyer", lambda **_: False)
    commande = _commande(porteur, DeliverableType.MARKET_STUDY)
    assert _envoyer(commande).status_code == 503
    porteur.email = "nouvelle@exemple.fr"
    porteur.save(update_fields=["email"])

    reponse = _envoyer(commande)

    assert reponse.status_code == 409
    assert "adresse" in reponse.json()["error"]
    # Elle reste écartable.
    assert _ecarter(commande).status_code == 200
