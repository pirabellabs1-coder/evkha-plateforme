"""Tags des contacts et statistiques de la lettre (demande du 01/12/2026 :
« comme sur Systeme.io » — tags, ouvertures, clics, qui a cliqué sur quel
lien, rebonds, désinscriptions).

Aucun courriel réel : le client de messagerie est remplacé par un témoin.
"""

from __future__ import annotations

import html
import json
import re
from datetime import timedelta
from typing import Any

import pytest
from django.test import Client
from django.utils import timezone
from lettre import envoi as pompe
from lettre import suivi
from lettre.models import Envoi, Lettre, StatutLettre, Suivi

from audience.models import Contact, Tag
from integrations.brevo import EmailSendResult

pytestmark = pytest.mark.django_db


class Temoin:
    def __init__(self) -> None:
        self.envoyes: list[dict[str, Any]] = []

    def send_delivery_email(self, **kwargs: Any) -> EmailSendResult:
        self.envoyes.append(kwargs)
        return EmailSendResult(provider_message_id=f"id-{len(self.envoyes)}")

    def a(self, adresse: str) -> list[dict[str, Any]]:
        return [e for e in self.envoyes if e["recipient_email"] == adresse]


@pytest.fixture
def temoin(monkeypatch: pytest.MonkeyPatch) -> Temoin:
    t = Temoin()
    monkeypatch.setattr(pompe, "get_transactional_email_client", lambda: t)
    return t


def _inscrit(email: str) -> Contact:
    return Contact.objects.create(email=email, lettre_le=timezone.now())


def _partir(corps: str = "<p>Bonjour</p>", tags: list[Tag] | None = None) -> Lettre:
    lettre = Lettre.objects.create(
        objet="Nouvelles",
        corps_html=corps,
        statut=StatutLettre.PROGRAMMEE,
        programmee_pour=timezone.now(),
    )
    if tags:
        lettre.tags.set(tags)
    pompe.pomper(pause_s=0)
    return lettre


def _chemin(url: str) -> str:
    """Le chemin d'une adresse absolue ou relative (la base peut être vide)."""
    return re.sub(r"^https?://[^/]+", "", url)


def _liens(html_corps: str, prefixe: str) -> list[str]:
    return [
        _chemin(html.unescape(m))
        for m in re.findall(r'(?:href|src)="([^"]+)"', html_corps)
        if prefixe in m
    ]


def _json(client: Any, methode: str, adresse: str, charge: Any = None) -> Any:
    return getattr(client, methode)(
        adresse, data=json.dumps(charge or {}), content_type="application/json"
    )


# ── À l'envoi ────────────────────────────────────────────────────────────────


def test_les_liens_sont_suivis_et_mailto_reste(temoin: Temoin) -> None:
    _inscrit("lea@exemple.fr")
    _partir(
        '<p><a href="https://evkha.fr/offres?a=1&amp;b=2">Offres</a> '
        '<a href="mailto:contact@evkha.fr">Écrire</a></p>'
    )

    corps = temoin.envoyes[0]["html_body"]
    assert "https://evkha.fr/offres" not in corps
    assert 'href="mailto:contact@evkha.fr"' in corps
    assert len(_liens(corps, "/l/c/")) == 1
    assert len(_liens(corps, "/l/o/")) == 1
    envoi = Envoi.objects.get()
    assert f"?e={envoi.pk}" in temoin.envoyes[0]["headers"]["List-Unsubscribe"]


def test_un_clic_redirige_vers_le_lien_exact_et_se_compte(temoin: Temoin) -> None:
    _inscrit("lea@exemple.fr")
    lettre = _partir('<p><a href="https://evkha.fr/offres?a=1&amp;b=2">Offres</a></p>')
    (clic,) = _liens(temoin.envoyes[0]["html_body"], "/l/c/")

    reponse = Client().get(clic)
    Client().get(clic)

    assert reponse.status_code == 302
    assert reponse["Location"] == "https://evkha.fr/offres?a=1&b=2"
    stats = suivi.statistiques(lettre.envois.all())
    assert stats["clics"] == 2
    assert stats["clics_uniques"] == 1
    # Cliquer vaut ouverture, comptée une fois seulement.
    assert stats["ouvertures_uniques"] == 1
    assert stats["ouvertures"] == 1


def test_une_verification_head_ne_compte_pas_de_clic(temoin: Temoin) -> None:
    _inscrit("lea@exemple.fr")
    _partir('<p><a href="https://evkha.fr/">Site</a></p>')
    (clic,) = _liens(temoin.envoyes[0]["html_body"], "/l/c/")

    assert Client().head(clic).status_code == 302
    assert not Suivi.objects.exists()


def test_un_jeton_de_clic_fabrique_ne_redirige_pas(temoin: Temoin) -> None:
    _inscrit("lea@exemple.fr")
    _partir()
    envoi = Envoi.objects.get()
    jeton = suivi.jeton_de_clic(envoi.pk, "https://evkha.fr/")
    falsifie = jeton[:-3] + ("aaa" if not jeton.endswith("aaa") else "bbb")
    reponse = Client().get(f"/l/c/{falsifie}/")
    assert reponse.status_code == 404
    # Un jeton signé ne mène jamais hors du web, même fabriqué par nous.
    dangereux = suivi.jeton_de_clic(envoi.pk, "javascript:alert(1)")
    assert Client().get(f"/l/c/{dangereux}/").status_code == 404
    assert not Suivi.objects.exists()


def test_l_image_compte_les_ouvertures_totales_et_uniques(temoin: Temoin) -> None:
    _inscrit("lea@exemple.fr")
    _inscrit("paul@exemple.fr")
    lettre = _partir()
    (pixel,) = _liens(temoin.a("lea@exemple.fr")[0]["html_body"], "/l/o/")

    for _ in range(3):
        reponse = Client().get(pixel)
    assert reponse.status_code == 200
    assert reponse["Content-Type"] == "image/gif"

    stats = suivi.statistiques(lettre.envois.all())
    assert stats["ouvertures"] == 3
    assert stats["ouvertures_uniques"] == 1
    assert stats["delivres"] == 2
    assert stats["taux_ouverture"] == 50.0
    assert Suivi.objects.count() == 1


def test_une_image_au_jeton_faux_reste_une_image_et_ne_compte_rien() -> None:
    reponse = Client().get("/l/o/faux/")
    assert reponse.status_code == 200
    assert reponse["Content-Type"] == "image/gif"
    assert not Suivi.objects.exists()


def test_aucun_taux_sur_zero_message() -> None:
    lettre = Lettre.objects.create(objet="Vide")
    stats = suivi.statistiques(lettre.envois.all())
    assert stats["taux_ouverture"] is None
    assert stats["taux_clic"] is None


def test_l_apercu_et_l_essai_ne_portent_aucun_suivi(
    client_admin: Any, temoin: Temoin
) -> None:
    contenu = {"objet": "Essai", "corps_html": '<p><a href="https://evkha.fr/">Site</a></p>'}
    apercu = _json(client_admin, "post", "/api/dashboard/lettre/apercu/", contenu).json()["html"]
    essai = {**contenu, "email": "moi@exemple.fr"}
    _json(client_admin, "post", "/api/dashboard/lettre/essai/", essai)

    for corps in (apercu, temoin.envoyes[0]["html_body"]):
        assert "/l/c/" not in corps
        assert "/l/o/" not in corps
        assert 'href="https://evkha.fr/"' in corps


# ── Désinscriptions, rebonds, plaintes ──────────────────────────────────────


def test_une_desinscription_confirmee_se_compte_sur_sa_lettre(temoin: Temoin) -> None:
    lea = _inscrit("lea@exemple.fr")
    lettre = _partir()
    envoi = Envoi.objects.get()

    lien = f"/l/desinscription/{lea.jeton}/?e={envoi.pk}"
    Client().get(lien)
    assert not Suivi.objects.exists()  # la visite ne désinscrit pas
    Client().post(lien)
    Client().post(lien)  # déjà partie : pas un second départ

    stats = suivi.statistiques(lettre.envois.all())
    assert stats["desinscriptions"] == 1
    lea.refresh_from_db()
    assert not lea.inscrit_a_la_lettre


def test_l_envoi_d_un_autre_n_est_pas_credite(temoin: Temoin) -> None:
    _inscrit("lea@exemple.fr")
    paul = _inscrit("paul@exemple.fr")
    _partir()
    envoi_de_lea = Envoi.objects.get(contact__email="lea@exemple.fr")

    Client().post(f"/l/desinscription/{paul.jeton}/?e={envoi_de_lea.pk}")

    assert not Suivi.objects.exists()


def _resend(evenement: dict[str, Any]) -> Any:
    return Client().post(
        "/webhooks/resend/prospection/", data=json.dumps(evenement), content_type="application/json"
    )


def test_un_rebond_definitif_rend_l_adresse_injoignable(temoin: Temoin) -> None:
    lea = _inscrit("lea@exemple.fr")
    _partir()
    envoi = Envoi.objects.get()

    _resend(
        {
            "type": "email.bounced",
            "data": {"email_id": envoi.message_id, "bounce": {"type": "Permanent"}},
        }
    )

    lea.refresh_from_db()
    assert lea.rebond_le is not None
    assert lea.inscrit_a_la_lettre  # le consentement n'est pas retiré
    assert suivi.statistiques(Envoi.objects.all())["rebonds"] == 1
    temoin.envoyes.clear()
    _partir()
    assert not temoin.a("lea@exemple.fr")


def test_un_rebond_transitoire_ne_change_rien(temoin: Temoin) -> None:
    lea = _inscrit("lea@exemple.fr")
    _partir()
    envoi = Envoi.objects.get()

    _resend(
        {
            "type": "email.bounced",
            "data": {"email_id": envoi.message_id, "bounce": {"type": "Transient"}},
        }
    )

    lea.refresh_from_db()
    assert lea.rebond_le is None
    assert not Suivi.objects.exists()


def test_une_plainte_desinscrit(temoin: Temoin) -> None:
    lea = _inscrit("lea@exemple.fr")
    _partir()
    envoi = Envoi.objects.get()

    _resend({"type": "email.complained", "data": {"email_id": envoi.message_id}})

    lea.refresh_from_db()
    assert not lea.inscrit_a_la_lettre
    assert suivi.statistiques(Envoi.objects.all())["plaintes"] == 1


def test_les_ouvertures_de_resend_ne_doublent_pas_les_notres(temoin: Temoin) -> None:
    _inscrit("lea@exemple.fr")
    _partir()
    envoi = Envoi.objects.get()
    _resend({"type": "email.opened", "data": {"email_id": envoi.message_id}})
    assert not Suivi.objects.exists()


# ── Tags et ciblage ─────────────────────────────────────────────────────────


def test_une_lettre_qui_vise_un_tag_ne_part_qu_a_ses_porteurs(temoin: Temoin) -> None:
    formation = Tag.objects.create(nom="formation")
    autre = Tag.objects.create(nom="autre")
    lea = _inscrit("lea@exemple.fr")
    lea.tags.add(formation)
    paul = _inscrit("paul@exemple.fr")
    paul.tags.add(formation, autre)  # deux tags visés : un seul message
    _inscrit("zoe@exemple.fr")
    sans_consentement = Contact.objects.create(email="tel@exemple.fr")
    sans_consentement.tags.add(formation)

    _partir(tags=[formation, autre])

    assert sorted(e["recipient_email"] for e in temoin.envoyes) == [
        "lea@exemple.fr",
        "paul@exemple.fr",
    ]


def test_programmer_un_tag_sans_inscrit_est_refuse(client_admin: Any) -> None:
    vide = Tag.objects.create(nom="vide")
    _inscrit("lea@exemple.fr")
    lettre = Lettre.objects.create(objet="Nouvelles", corps_html="<p>Bonjour</p>")
    lettre.tags.add(vide)

    reponse = _json(client_admin, "post", f"/api/dashboard/lettre/lettres/{lettre.pk}/programmer/")

    assert reponse.status_code == 409
    assert "tags choisis" in reponse.json()["erreur"]


def test_les_tags_d_une_lettre_s_enregistrent_et_se_comptent(client_admin: Any) -> None:
    formation = Tag.objects.create(nom="formation")
    _inscrit("lea@exemple.fr").tags.add(formation)
    _inscrit("paul@exemple.fr")

    cree = _json(
        client_admin,
        "post",
        "/api/dashboard/lettre/lettres/",
        {"objet": "Pour la formation", "corps_html": "<p>x</p>", "tags": [str(formation.pk)]},
    ).json()
    assert [t["nom"] for t in cree["tags"]] == ["formation"]
    assert cree["destinataires"] == 1

    # Un PUT sans « tags » n'y touche pas ; avec une liste vide, toute la liste.
    garde = _json(
        client_admin,
        "put",
        f"/api/dashboard/lettre/lettres/{cree['id']}/",
        {"objet": "Pour la formation", "corps_html": "<p>y</p>"},
    ).json()
    assert garde["destinataires"] == 1
    tous = _json(
        client_admin,
        "put",
        f"/api/dashboard/lettre/lettres/{cree['id']}/",
        {"objet": "Pour tous", "corps_html": "<p>y</p>", "tags": []},
    ).json()
    assert tous["destinataires"] == 2

    compte = client_admin.get(f"/api/dashboard/lettre/destinataires/?tags={formation.pk}").json()
    assert compte["destinataires"] == 1


def test_un_tag_ne_se_double_pas_par_la_casse(client_admin: Any) -> None:
    un = _json(client_admin, "post", "/api/dashboard/audience/tags/", {"nom": " Formation "}).json()
    deux = _json(client_admin, "post", "/api/dashboard/audience/tags/", {"nom": "formation"}).json()
    assert un["id"] == deux["id"]
    assert Tag.objects.count() == 1


def test_renommer_vers_un_nom_pris_est_refuse(client_admin: Any) -> None:
    a = Tag.objects.create(nom="a")
    Tag.objects.create(nom="b")
    reponse = _json(client_admin, "put", f"/api/dashboard/audience/tags/{a.pk}/", {"nom": "B"})
    assert reponse.status_code == 409


def test_supprimer_un_tag_garde_les_contacts(client_admin: Any) -> None:
    t = Tag.objects.create(nom="a")
    _inscrit("lea@exemple.fr").tags.add(t)
    _json(client_admin, "delete", f"/api/dashboard/audience/tags/{t.pk}/")
    assert Contact.objects.filter(email="lea@exemple.fr").exists()
    assert not Tag.objects.exists()


def test_poser_un_tag_par_liste_n_inscrit_personne(client_admin: Any) -> None:
    t = Tag.objects.create(nom="legalplace")
    _inscrit("lea@exemple.fr")
    reponse = _json(
        client_admin,
        "post",
        f"/api/dashboard/audience/tags/{t.pk}/adresses/",
        {"texte": "LEA@exemple.fr\ninconnue@exemple.fr"},
    ).json()
    assert reponse == {"contacts": 1, "inconnues": 1, "invalides_total": 0}
    assert not Contact.objects.filter(email="inconnue@exemple.fr").exists()
    liste = client_admin.get("/api/dashboard/audience/tags/").json()["tags"]
    assert liste == [{"id": str(t.pk), "nom": "legalplace", "contacts": 1, "inscrits": 1}]

    _json(
        client_admin,
        "post",
        f"/api/dashboard/audience/tags/{t.pk}/adresses/",
        {"texte": "lea@exemple.fr", "retirer": True},
    )
    assert not t.contacts.exists()


def test_les_tags_d_un_contact_se_remplacent(client_admin: Any) -> None:
    a = Tag.objects.create(nom="a")
    b = Tag.objects.create(nom="b")
    lea = _inscrit("lea@exemple.fr")
    lea.tags.add(a)
    vue = _json(
        client_admin, "put", f"/api/dashboard/audience/{lea.pk}/tags/", {"tags": [str(b.pk)]}
    ).json()["contact"]
    assert [t["nom"] for t in vue["tags"]] == ["b"]


def test_l_import_pose_ses_tags_sur_toutes_les_adresses_lues(client_admin: Any) -> None:
    _inscrit("deja@exemple.fr")
    corps = _json(
        client_admin,
        "post",
        "/api/dashboard/lettre/abonnes/",
        {
            "texte": "deja@exemple.fr\nneuve@exemple.fr",
            "provenance": "Systeme.io",
            "consentement": True,
            "tags": ["Formation", "formation", "LegalPlace"],
        },
    ).json()
    assert corps["tagues"] == 2
    assert sorted(Tag.objects.values_list("nom", flat=True)) == ["Formation", "LegalPlace"]
    for email in ("deja@exemple.fr", "neuve@exemple.fr"):
        assert Contact.objects.get(email=email).tags.count() == 2


def test_le_detail_dit_qui_a_clique_sur_quel_lien(
    client_admin: Any, temoin: Temoin
) -> None:
    _inscrit("lea@exemple.fr")
    _inscrit("paul@exemple.fr")
    lettre = _partir(
        '<p><a href="https://evkha.fr/a">A</a> <a href="https://evkha.fr/b">B</a></p>'
    )
    clics_de_lea = _liens(temoin.a("lea@exemple.fr")[0]["html_body"], "/l/c/")
    clics_de_paul = _liens(temoin.a("paul@exemple.fr")[0]["html_body"], "/l/c/")
    Client().get(clics_de_lea[0])
    Client().get(clics_de_paul[0])
    Client().get(clics_de_paul[1])

    detail = client_admin.get(f"/api/dashboard/lettre/lettres/{lettre.pk}/statistiques/").json()

    par_lien = {lien["url"]: lien for lien in detail["liens"]}
    assert sorted(p["email"] for p in par_lien["https://evkha.fr/a"]["personnes"]) == [
        "lea@exemple.fr",
        "paul@exemple.fr",
    ]
    assert [p["email"] for p in par_lien["https://evkha.fr/b"]["personnes"]] == ["paul@exemple.fr"]
    assert detail["statistiques"]["clics_uniques"] == 2
    assert detail["statistiques"]["taux_clic"] == 100.0


def test_une_panne_de_la_base_n_empeche_pas_la_redirection(
    temoin: Temoin, monkeypatch: pytest.MonkeyPatch
) -> None:
    from django.db import DatabaseError

    _inscrit("lea@exemple.fr")
    _partir('<p><a href="https://evkha.fr/">Site</a></p>')
    (clic,) = _liens(temoin.envoyes[0]["html_body"], "/l/c/")

    def panne(*_: Any, **__: Any) -> bool:
        raise DatabaseError("index trop long")

    monkeypatch.setattr(suivi, "noter", panne)
    reponse = Client().get(clic)
    assert reponse.status_code == 302
    assert reponse["Location"] == "https://evkha.fr/"


def test_une_adresse_trop_lourde_en_octets_n_est_pas_suivie() -> None:
    assert suivi.suivable("https://evkha.fr/" + "a" * 1900)
    assert not suivi.suivable("https://evkha.fr/" + "é" * 1000)


# ── Relecture du 01/12/2026 ─────────────────────────────────────────────────


def test_un_tag_vise_par_une_lettre_programmee_ne_se_supprime_pas(
    client_admin: Any, temoin: Temoin
) -> None:
    legal = Tag.objects.create(nom="LegalPlace")
    _inscrit("lea@exemple.fr").tags.add(legal)
    _inscrit("paul@exemple.fr")
    lettre = Lettre.objects.create(
        objet="Pour LegalPlace",
        corps_html="<p>x</p>",
        statut=StatutLettre.PROGRAMMEE,
        programmee_pour=timezone.now() + timedelta(days=1),
    )
    lettre.tags.add(legal)

    reponse = _json(client_admin, "delete", f"/api/dashboard/audience/tags/{legal.pk}/")

    assert reponse.status_code == 409
    assert "Pour LegalPlace" in reponse.json()["erreur"]
    Lettre.objects.filter(pk=lettre.pk).update(programmee_pour=timezone.now())
    pompe.pomper(pause_s=0)
    assert [e["recipient_email"] for e in temoin.envoyes] == ["lea@exemple.fr"]


def test_se_reinscrire_apres_un_rebond_fait_de_nouveau_recevoir(temoin: Temoin) -> None:
    lea = Contact.objects.create(
        email="lea@exemple.fr",
        lettre_le=timezone.now() - timedelta(days=9),
        desinscrit_le=timezone.now() - timedelta(days=5),
        rebond_le=timezone.now() - timedelta(days=6),
        confirmation_demandee_le=timezone.now(),
    )
    lea.confirmer(timezone.now())
    _partir()
    assert temoin.a("lea@exemple.fr")


def test_un_rebond_indetermine_ne_retire_rien(temoin: Temoin) -> None:
    lea = _inscrit("lea@exemple.fr")
    lettre = _partir()
    envoi = Envoi.objects.get()

    _resend(
        {
            "type": "email.bounced",
            "data": {"email_id": envoi.message_id, "bounce": {"type": "Undetermined"}},
        }
    )

    lea.refresh_from_db()
    assert lea.rebond_le is None
    stats = suivi.statistiques(lettre.envois.all())
    assert stats["rebonds"] == 0
    assert stats["delivres"] == 1


def test_un_envoi_en_file_vers_une_adresse_en_rebond_ne_part_pas(temoin: Temoin) -> None:
    lea = _inscrit("lea@exemple.fr")
    lettre = Lettre.objects.create(objet="x", corps_html="<p>x</p>")
    pompe.lancer(lettre)
    Contact.objects.filter(pk=lea.pk).update(rebond_le=timezone.now())
    pompe.pomper(pause_s=0)
    assert not temoin.envoyes
