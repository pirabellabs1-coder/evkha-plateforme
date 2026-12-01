"""La boîte de la prospection, ce que les deux relectures du 01/12/2026 ont
trouvé : un courriel piégé qui bloquait le relevé, une réponse qui
n'arrêtait qu'une fiche sur deux, l'usurpation d'expéditeur, le certificat
IMAP non vérifié, un brouillon qui pouvait cacher un lien, et des appels
payés pour rien. Chaque test échoue sur le code d'avant ces correctifs.
"""
from __future__ import annotations

from typing import Any

import pytest
from django.utils import timezone
from prospection import agents, boite, services
from prospection.models import (
    Campagne,
    CategorieReponse,
    Message,
    Prospect,
    Reponse,
    StatutMessage,
    StatutProspect,
)

from integrations.claude import StructuredResult

from .test_prospection_boite import (
    _brancher,
    _ClientFaux,
    _courriel,
    _poster,
    _prospect_contacte,
    _reponse,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def boite_reglee(settings: Any) -> None:
    settings.EVKHA_PROSPECTION_EMAIL = "prospection@evkha.fr"
    settings.EVKHA_PROSPECTION_IMAP_PASSWORD = "secret-de-test"


# ── Relever ─────────────────────────────────────────────────────────────────


def test_un_courriel_piege_ne_bloque_pas_les_suivants(
    boite_reglee: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    prospect, _, _ = _prospect_contacte()
    piege = _courriel(expediteur="x@spam.fr", message_id="<p@spam.fr>", texte="a")
    _brancher(monkeypatch, [piege, _courriel()])
    reel = boite.enregistrer

    def enregistrer(courriel: boite.Courriel) -> Reponse | None:
        if courriel.expediteur == "x@spam.fr":
            raise ValueError("A string literal cannot contain NUL (0x00) characters.")
        return reel(courriel)

    monkeypatch.setattr(boite, "enregistrer", enregistrer)
    bilan = boite.relever()

    assert bilan["en_erreur"] == 1
    assert bilan["nouvelles"] == 1
    prospect.refresh_from_db()
    assert prospect.statut == StatutProspect.A_REPONDU


def test_l_octet_nul_et_l_adresse_demesuree_sont_neutralises() -> None:
    nul = boite.lire(_courriel(texte="oui\x00merci"))
    assert nul is not None
    assert "\x00" not in nul.texte
    assert boite.lire(_courriel(expediteur=("a" * 300) + "@x.fr")) is None


def test_un_courriel_deja_connu_n_est_pas_retelecharge(
    boite_reglee: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _prospect_contacte()
    faux = _brancher(monkeypatch, [_courriel()])
    boite.relever()
    boite.relever()
    assert faux.telecharges == 1


def test_une_reponse_arrete_les_relances_de_toutes_les_fiches_a_cette_adresse(
    boite_reglee: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, relance_a = _prospect_contacte()
    autre = Campagne.objects.create(nom="B")
    fiche_b = Prospect.objects.create(
        campagne=autre, raison_sociale="Alpha (B)", email=" Marie@Alpha.fr ",
        statut=StatutProspect.CONTACTE,
    )
    relance_b = Message.objects.create(
        prospect=fiche_b, campagne=autre, objet="R", corps="<p>r</p>",
        statut=StatutMessage.VALIDE, etape=1,
    )
    _brancher(monkeypatch, [_courriel()])

    boite.relever()

    for relance in (relance_a, relance_b):
        relance.refresh_from_db()
        assert relance.statut == StatutMessage.ANNULE


def test_un_expediteur_declare_usurpe_n_arrete_rien(
    boite_reglee: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    prospect, _, relance = _prospect_contacte()
    _brancher(
        monkeypatch,
        [_courriel(entetes={"Authentication-Results": "mx.ionos.fr; spf=fail; dmarc=fail"})],
    )

    boite.relever()

    assert Reponse.objects.get().authentifiee is False
    prospect.refresh_from_db()
    relance.refresh_from_db()
    assert prospect.statut == StatutProspect.CONTACTE
    assert relance.statut == StatutMessage.VALIDE


@pytest.mark.parametrize(
    ("entetes", "objet"),
    [
        ({"X-Auto-Response-Suppress": "All"}, "Re: Votre business plan"),
        ({}, "Réponse automatique : absente"),
        ({}, "Out of Office: Marie"),
        ({"Precedence": "list"}, "Re: Votre business plan"),
    ],
)
def test_les_repondeurs_sans_en_tete_normalise_sont_reconnus(
    entetes: dict[str, str], objet: str
) -> None:
    lu = boite.lire(_courriel(objet=objet, entetes=entetes))
    assert lu is not None
    assert lu.automatique


def test_contre_epreuve_une_vraie_reponse_n_est_pas_automatique() -> None:
    lu = boite.lire(_courriel(objet="Re: absence de devis, pouvez-vous m'en envoyer un ?"))
    assert lu is not None
    assert not lu.automatique


def test_nos_propres_copies_ne_sont_pas_des_reponses(
    boite_reglee: None, settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings.EVKHA_SENDER_EMAIL = "contact@evkha.fr"
    _brancher(monkeypatch, [_courriel(expediteur="EVKHA <contact@evkha.fr>")])
    boite.relever()
    assert not Reponse.objects.exists()


def test_un_message_id_piege_n_entre_pas_dans_nos_en_tetes() -> None:
    lu = boite.lire(_courriel(message_id="=?utf-8?q?a=0D=0AX-Evil:_b?="))
    assert lu is not None
    assert lu.identifiant.startswith("sha256:")
    assert not boite.id_recopiable(lu.identifiant)


def test_la_connexion_verifie_le_certificat(
    boite_reglee: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    import imaplib
    import ssl

    vus: dict[str, Any] = {}

    class _Ssl:
        def __init__(self, *_: Any, ssl_context: ssl.SSLContext | None = None, **__: Any) -> None:
            vus["contexte"] = ssl_context

        def login(self, *_: Any) -> None: ...

    monkeypatch.setattr(imaplib, "IMAP4_SSL", _Ssl)
    boite._connexion()
    contexte = vus["contexte"]
    assert contexte is not None
    assert contexte.verify_mode == ssl.CERT_REQUIRED
    assert contexte.check_hostname


# ── Proposer la suite ───────────────────────────────────────────────────────


def _charge(categorie: str = "question", corps: str = "<p>Voici</p>") -> dict[str, Any]:
    return {"categorie": categorie, "resume": "?", "proposition": {"objet": "Re", "corps": corps}}


def test_une_nouvelle_proposition_annule_aussi_l_ancienne_validee() -> None:
    reponse = _reponse()
    premier = agents.proposer_la_suite(reponse, client=_ClientFaux(_charge()))
    assert premier is not None
    services.valider_message(premier, par="Evangéline")
    agents.proposer_la_suite(reponse, client=_ClientFaux(_charge()))
    premier.refresh_from_db()
    assert premier.statut == StatutMessage.ANNULE


def test_la_proposition_ne_garde_ni_lien_ni_image_ni_style() -> None:
    reponse = _reponse()
    corps = (
        '<p style="display:none">caché</p><p>Bonjour <a href="https://mal.example">ici</a>'
        '<img src="https://mal.example/t.gif"></p>'
    )
    brouillon = agents.proposer_la_suite(
        reponse, client=_ClientFaux(_charge("interesse", corps))
    )
    assert brouillon is not None
    assert "href" not in brouillon.corps
    assert "<img" not in brouillon.corps
    assert "style" not in brouillon.corps
    assert "ici" in brouillon.corps
    # L'objet reste celui du fil, pas celui que le modèle a écrit.
    assert brouillon.objet == "Re: Votre business plan"


def test_aucun_appel_paye_pour_un_prospect_desinscrit(client_admin: Any) -> None:
    reponse = _reponse()
    assert reponse.prospect is not None
    services.desinscrire(reponse.prospect)

    class _Interdit:
        def complete_structured(self, **_: Any) -> StructuredResult:
            raise AssertionError("aucun appel au modèle")

    with pytest.raises(agents.RedactionRefuseeError):
        agents.proposer_la_suite(reponse, client=_Interdit())
    vue = _poster(
        client_admin,
        f"/api/dashboard/prospection/reponses/{reponse.pk}/proposer/",
        {"confirmer": True},
    )
    assert vue.status_code == 409


def test_une_reponse_automatique_rend_409_et_pas_502(client_admin: Any) -> None:
    reponse = _reponse(automatique=True)
    vue = _poster(
        client_admin,
        f"/api/dashboard/prospection/reponses/{reponse.pk}/proposer/",
        {"confirmer": True},
    )
    assert vue.status_code == 409


def test_une_desinscription_venue_d_une_autre_adresse_ne_desinscrit_pas_la_fiche() -> None:
    reponse = _reponse(expediteur="collegue@alpha.fr", texte="Retirez-moi de vos listes.")
    agents.proposer_la_suite(
        reponse,
        client=_ClientFaux(
            {"categorie": "desinscription", "resume": "Refuse.", "proposition": None}
        ),
    )
    assert reponse.prospect is not None
    reponse.prospect.refresh_from_db()
    assert reponse.prospect.statut != StatutProspect.DESINSCRIT
    reponse.refresh_from_db()
    assert reponse.categorie == CategorieReponse.DESINSCRIPTION


def test_reclasser_a_repondu_garde_la_reponse_en_relecture() -> None:
    reponse = _reponse()
    brouillon = agents.proposer_la_suite(reponse, client=_ClientFaux(_charge("interesse")))
    assert brouillon is not None
    assert reponse.prospect is not None
    services.classer_prospect(reponse.prospect, StatutProspect.A_REPONDU)
    brouillon.refresh_from_db()
    assert brouillon.statut == StatutMessage.BROUILLON


def test_les_reponses_envoyees_ne_faussent_pas_le_taux_de_reponse(client_admin: Any) -> None:
    reponse = _reponse()
    assert reponse.prospect is not None
    Message.objects.create(
        prospect=reponse.prospect, objet="Re", corps="<p>r</p>", statut=StatutMessage.ENVOYE,
        envoye_le=timezone.now(), en_reponse_a=reponse,
    )
    corps = client_admin.get("/api/dashboard/prospection/metriques/").json()
    assert corps["envoyes"] == 1
