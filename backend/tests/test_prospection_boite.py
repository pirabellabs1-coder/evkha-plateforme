"""La boîte de la prospection (01/12/2026) : relever les réponses des
prospects, les rattacher, arrêter les relances, proposer la suite en
brouillon — et faire partir cette suite hors de la séquence.

Aucune vraie boîte ni aucun vrai modèle : le serveur IMAP et le client
structuré sont des doublures.
"""
from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from typing import Any

import pytest
from django.utils import timezone
from prospection import agents, boite, services
from prospection.file import place
from prospection.models import (
    Campagne,
    CategorieReponse,
    Message,
    Prospect,
    Reponse,
    StatutMessage,
    StatutProspect,
)

from integrations.brevo import EmailSendResult
from integrations.claude import StructuredResult

pytestmark = pytest.mark.django_db

BOITE = "prospection@evkha.fr"


@pytest.fixture
def boite_reglee(settings: Any) -> None:
    settings.EVKHA_PROSPECTION_EMAIL = BOITE
    settings.EVKHA_PROSPECTION_IMAP_PASSWORD = "secret-de-test"


def _courriel(
    expediteur: str = "Marie Alpha <marie@alpha.fr>",
    objet: str = "Re: Votre business plan",
    texte: str = "Bonjour,\nOui, cela m'intéresse. Quand pouvez-vous m'appeler ?\n",
    message_id: str = "<r1@alpha.fr>",
    entetes: dict[str, str] | None = None,
) -> bytes:
    m = EmailMessage()
    m["From"] = expediteur
    m["To"] = BOITE
    m["Subject"] = objet
    m["Message-ID"] = message_id
    m["Date"] = "Mon, 01 Dec 2026 10:00:00 +0100"
    for cle, valeur in (entetes or {}).items():
        m[cle] = valeur
    m.set_content(texte)
    return bytes(m)


class _ImapFaux:
    """Un serveur IMAP minimal : rend les courriels qu'on lui confie."""

    def __init__(self, courriels: list[bytes]) -> None:
        self.courriels = courriels
        self.lecture_seule: bool | None = None
        self.criteres: tuple[str, ...] = ()
        self.telecharges = 0

    def login(self, *_: Any) -> None: ...

    def logout(self) -> None: ...

    def select(self, boite: str, readonly: bool = False) -> tuple[str, list[bytes]]:
        self.lecture_seule = readonly
        # Pas de dossier « Spam » sur ce serveur : le relevé doit s'en passer.
        return ("OK", [b"1"]) if boite == "INBOX" else ("NO", [b"inconnu"])

    def uid(self, commande: str, *args: Any) -> tuple[str, list[Any]]:
        if commande == "search":
            self.criteres = args
            return "OK", [b" ".join(str(i + 1).encode() for i in range(len(self.courriels)))]
        uid, partie = int(args[0]), args[1]
        brut = self.courriels[uid - 1]
        assert "PEEK" in partie  # ne marque rien comme lu
        if "HEADER.FIELDS" in partie:
            entete = brut.split(b"\n\n", 1)[0]
            return "OK", [(f"1 (RFC822.SIZE {len(brut)} BODY[HEADER]".encode(), entete), b")"]
        self.telecharges += 1
        return "OK", [(b"1 (BODY[] {1}", brut), b")"]


def _brancher(monkeypatch: pytest.MonkeyPatch, courriels: list[bytes]) -> _ImapFaux:
    faux = _ImapFaux(courriels)
    monkeypatch.setattr(boite, "_connexion", lambda: faux)
    return faux


def _prospect_contacte() -> tuple[Prospect, Message, Message]:
    campagne = Campagne.objects.create(nom="C", secteur="RH")
    prospect = Prospect.objects.create(
        campagne=campagne, raison_sociale="Alpha", email="marie@alpha.fr",
        statut=StatutProspect.CONTACTE,
    )
    parti = Message.objects.create(
        prospect=prospect, campagne=campagne, objet="Votre business plan", corps="<p>x</p>",
        statut=StatutMessage.ENVOYE, etape=0, envoye_le=timezone.now() - timedelta(days=2),
        destinataire="marie@alpha.fr",
    )
    relance = Message.objects.create(
        prospect=prospect, campagne=campagne, objet="Relance", corps="<p>y</p>",
        statut=StatutMessage.VALIDE, etape=1,
    )
    return prospect, parti, relance


# ── Relever ─────────────────────────────────────────────────────────────────


def test_une_reponse_relevee_se_rattache_et_arrete_les_relances(
    boite_reglee: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    prospect, parti, relance = _prospect_contacte()
    faux = _brancher(monkeypatch, [_courriel()])

    bilan = boite.relever()

    assert bilan == {
        **bilan, "lus": 1, "nouvelles": 1, "rattachees": 1, "en_erreur": 0, "erreur": ""
    }
    assert faux.lecture_seule is True
    reponse = Reponse.objects.get()
    assert reponse.prospect == prospect
    assert reponse.message == parti
    assert reponse.nom_expediteur == "Marie Alpha"
    prospect.refresh_from_db()
    relance.refresh_from_db()
    assert prospect.statut == StatutProspect.A_REPONDU
    assert relance.statut == StatutMessage.ANNULE


def test_le_mois_de_la_recherche_est_en_anglais(
    boite_reglee: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    faux = _brancher(monkeypatch, [])
    boite.relever(maintenant=datetime(2026, 12, 9, 12, tzinfo=UTC))
    assert faux.criteres == ("SINCE", "01-Dec-2026")


def test_un_courriel_releve_deux_fois_ne_compte_qu_une_fois(
    boite_reglee: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _prospect_contacte()
    _brancher(monkeypatch, [_courriel(), _courriel()])
    boite.relever()
    boite.relever()
    assert Reponse.objects.count() == 1


def test_une_absence_n_arrete_pas_les_relances(
    boite_reglee: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    prospect, _, relance = _prospect_contacte()
    _brancher(
        monkeypatch,
        [
            _courriel(
                texte="Je suis absente jusqu'au 8.", entetes={"Auto-Submitted": "auto-replied"}
            )
        ],
    )

    boite.relever()

    reponse = Reponse.objects.get()
    assert reponse.automatique
    assert reponse.traitee_le is not None
    prospect.refresh_from_db()
    relance.refresh_from_db()
    assert prospect.statut == StatutProspect.CONTACTE
    assert relance.statut == StatutMessage.VALIDE


def test_une_adresse_inconnue_reste_a_rattacher(
    boite_reglee: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _brancher(monkeypatch, [_courriel(expediteur="inconnu@ailleurs.fr")])
    boite.relever()
    assert Reponse.objects.get().prospect is None


def test_la_citation_de_notre_message_est_retiree() -> None:
    texte = (
        "Merci, je suis disponible jeudi.\n\n"
        "Le lun. 1 déc. 2026 à 10:00, EVKHA <prospection@evkha.fr> a écrit :\n"
        "> Bonjour Marie,\n> je me permets de vous écrire…\n"
    )
    assert boite.texte_ecrit(texte) == "Merci, je suis disponible jeudi."
    # Contre-épreuve : une réponse écrite sous la citation n'est pas perdue.
    assert boite.texte_ecrit("> notre message\n") == "> notre message"


def test_une_boite_non_reglee_ne_fait_rien(monkeypatch: pytest.MonkeyPatch) -> None:
    def interdit() -> None:
        raise AssertionError("aucune connexion sans réglage")

    monkeypatch.setattr(boite, "_connexion", interdit)
    assert boite.relever() == {"configuree": False}


def test_une_panne_imap_se_dit_sans_lever(
    boite_reglee: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    import imaplib

    def panne() -> None:
        raise imaplib.IMAP4.error("LOGIN failed")

    monkeypatch.setattr(boite, "_connexion", panne)
    bilan = boite.relever()
    assert "LOGIN failed" in str(bilan["erreur"])
    dernier = boite.etat()["dernier_releve"]
    assert isinstance(dernier, dict)
    assert dernier["erreur"] == bilan["erreur"]


# ── Proposer la suite ───────────────────────────────────────────────────────


class _ClientFaux:
    def __init__(self, charge: dict[str, Any]) -> None:
        self.charge = charge
        self.prompts: list[str] = []

    def complete_structured(self, *, prompt: str = "", **_: Any) -> StructuredResult:
        self.prompts.append(prompt)
        return StructuredResult(payload=dict(self.charge), input_tokens=1, output_tokens=1,
                                model="claude-opus")


def _reponse(**champs: Any) -> Reponse:
    prospect, parti, _ = _prospect_contacte()
    services.classer_prospect(prospect, StatutProspect.A_REPONDU)
    valeurs = {
        "id_courriel": "<r1@alpha.fr>", "prospect": prospect, "message": parti,
        "expediteur": "marie@alpha.fr", "objet": "Re: Votre business plan",
        "texte": "Oui, appelez-moi jeudi.", "recue_le": timezone.now(),
    }
    valeurs.update(champs)
    return Reponse.objects.create(**valeurs)


def test_la_suite_proposee_est_un_brouillon_qui_part_hors_sequence(settings: Any) -> None:
    settings.EVKHA_PROSPECTION_EMAIL = BOITE
    reponse = _reponse()
    client = _ClientFaux({
        "categorie": "interesse",
        "resume": "Veut un appel jeudi.",
        "proposition": {"objet": "Re: Votre business plan", "corps": "<p>Jeudi 10 h ?</p>"},
    })

    brouillon = agents.proposer_la_suite(reponse, client=client)

    assert brouillon is not None
    assert brouillon.statut == StatutMessage.BROUILLON
    assert brouillon.en_reponse_a == reponse
    assert "Oui, appelez-moi jeudi." in client.prompts[0]
    reponse.refresh_from_db()
    assert reponse.categorie == CategorieReponse.INTERESSE
    assert reponse.resume == "Veut un appel jeudi."
    assert place(brouillon).libelle == "Réponse"

    # Rien ne part sans validation…
    with pytest.raises(services.EnvoiRefuseError):
        services.envoyer_message(brouillon)
    services.valider_message(brouillon, par="Evangéline")

    envoye: dict[str, Any] = {}

    class _Espion:
        def send_delivery_email(self, **kwargs: Any) -> EmailSendResult:
            envoye.update(kwargs)
            return EmailSendResult(provider_message_id="id-1")

    # … et, validé, il part au prospect qui a répondu, depuis la boîte, dans le fil.
    services.envoyer_message(brouillon, client=_Espion())
    assert envoye["recipient_email"] == "marie@alpha.fr"
    assert envoye["expediteur"] == BOITE
    assert envoye["repondre_a"] == BOITE
    assert envoye["headers"] == {"In-Reply-To": "<r1@alpha.fr>", "References": "<r1@alpha.fr>"}


def test_une_relance_reste_bloquee_apres_une_reponse() -> None:
    reponse = _reponse()
    assert reponse.prospect is not None
    relance = Message.objects.create(
        prospect=reponse.prospect, objet="Relance", corps="<p>z</p>",
        statut=StatutMessage.VALIDE, etape=1,
    )
    with pytest.raises(services.EnvoiRefuseError, match="a répondu"):
        services.envoyer_message(relance)


def test_une_demande_de_ne_plus_etre_contacte_desinscrit() -> None:
    reponse = _reponse(texte="Merci de ne plus m'écrire.")
    client = _ClientFaux({"categorie": "desinscription", "resume": "Refuse.", "proposition": None})

    assert agents.proposer_la_suite(reponse, client=client) is None

    assert reponse.prospect is not None
    reponse.prospect.refresh_from_db()
    assert reponse.prospect.statut == StatutProspect.DESINSCRIT


def test_pas_de_proposition_pour_un_refus_meme_si_le_modele_en_ecrit_une() -> None:
    reponse = _reponse()
    client = _ClientFaux({
        "categorie": "pas_interesse", "resume": "Non merci.",
        "proposition": {"objet": "Re", "corps": "<p>Dommage</p>"},
    })
    assert agents.proposer_la_suite(reponse, client=client) is None
    assert not Message.objects.filter(en_reponse_a=reponse).exists()


def test_une_nouvelle_proposition_annule_l_ancienne() -> None:
    reponse = _reponse()
    charge = {
        "categorie": "question", "resume": "Demande un prix.",
        "proposition": {"objet": "Re", "corps": "<p>Voici</p>"},
    }
    premier = agents.proposer_la_suite(reponse, client=_ClientFaux(charge))
    second = agents.proposer_la_suite(reponse, client=_ClientFaux(charge))
    assert premier is not None and second is not None
    premier.refresh_from_db()
    assert premier.statut == StatutMessage.ANNULE
    assert second.statut == StatutMessage.BROUILLON


def test_une_reponse_vide_du_modele_ne_modifie_rien() -> None:
    reponse = _reponse()
    with pytest.raises(agents.ReponseInexploitableError):
        agents.proposer_la_suite(reponse, client=_ClientFaux({}))
    reponse.refresh_from_db()
    assert reponse.analysee_le is None


# ── L'écran ─────────────────────────────────────────────────────────────────


def _poster(client: Any, chemin: str, corps: dict[str, Any]) -> Any:
    return client.post(chemin, data=json.dumps(corps), content_type="application/json")


def test_la_liste_des_reponses_et_la_boite(client_admin: Any, boite_reglee: None) -> None:
    _reponse()
    corps = client_admin.get("/api/dashboard/prospection/reponses/").json()
    assert corps["a_traiter"] == 1
    assert corps["reponses"][0]["prospect_nom"] == "Alpha"
    assert corps["boite"]["configuree"] is True
    assert corps["boite"]["adresse"] == BOITE


def test_proposer_exige_une_confirmation(client_admin: Any) -> None:
    reponse = _reponse()
    sans = _poster(client_admin, f"/api/dashboard/prospection/reponses/{reponse.pk}/proposer/", {})
    assert sans.status_code == 400
    assert sans.json()["confirmation_requise"] is True


def test_traiter_puis_rattacher(client_admin: Any) -> None:
    orpheline = Reponse.objects.create(
        id_courriel="<x@perso.fr>", expediteur="marie.perso@gmail.com",
        texte="C'est Marie, depuis mon adresse perso.", recue_le=timezone.now(),
    )
    prospect, _, relance = _prospect_contacte()
    vue = _poster(
        client_admin,
        f"/api/dashboard/prospection/reponses/{orpheline.pk}/rattacher/",
        {"prospect_id": str(prospect.pk)},
    ).json()
    assert vue["prospect_nom"] == "Alpha"
    relance.refresh_from_db()
    assert relance.statut == StatutMessage.ANNULE
    traitee = _poster(
        client_admin, f"/api/dashboard/prospection/reponses/{orpheline.pk}/traiter/", {}
    ).json()
    assert traitee["traitee_le"] is not None
    assert client_admin.get("/api/dashboard/prospection/reponses/").json()["a_traiter"] == 0


def test_relever_maintenant_passe_par_la_file(
    client_admin: Any, boite_reglee: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from prospection import tasks

    lances: list[bool] = []
    monkeypatch.setattr(tasks.relever_la_boite, "delay", lambda: lances.append(True))
    reponse = _poster(client_admin, "/api/dashboard/prospection/boite/relever/", {})
    assert reponse.status_code == 202
    assert lances == [True]


def test_relever_sans_boite_reglee_le_dit(client_admin: Any) -> None:
    reponse = _poster(client_admin, "/api/dashboard/prospection/boite/relever/", {})
    assert reponse.status_code == 409
    assert "pas encore réglée" in reponse.json()["erreur"]
