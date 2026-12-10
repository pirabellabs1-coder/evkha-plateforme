"""Proposer le livrable suivant au client d'une commande livrée.

## Le besoin

Stratégie commerciale du 19/11/2026 : un même projet a besoin des quatre
documents, et « aujourd'hui, rien dans la plateforme ne propose le livrable
suivant ». Le geste qu'elle recommandait, sans développement de prix : un
courriel une semaine après chaque livraison, qui nomme le livrable suivant.

## Ce que ce module décide, et ce qu'il ne décide pas

Il dit QUELLES commandes attendent une proposition, et ce que le message
dirait. Il n'envoie rien de lui-même : la gérante relit l'aperçu, puis envoie
ou écarte (`dashboard.supervision`). C'est le modèle de la relance des paniers
abandonnés, et pour la même raison : ces personnes sont des clientes, un
message de trop coûte plus qu'un message de moins.

## Les règles

- **Le parcours** : concurrence, marché, business plan, stratégie. On propose
  le premier livrable qui VIENT APRÈS celui livré et que le projet n'a pas
  déjà commandé. On ne propose jamais de revenir en arrière.
- **Le délai** : entre 7 et 120 jours après l'envoi du document. Avant, le
  client n'a pas eu le temps de le lire ; après, la proposition n'a plus de
  lien avec ce qu'il a reçu.
- **Une proposition par projet à la fois** : seule la livraison la plus
  récente du projet est candidate, et un type déjà proposé au projet ne l'est
  plus. Sans cela, un projet qui a reçu la concurrence puis le marché
  recevrait deux fois la proposition du business plan.
- **Jamais à qui a dit non** : refus de ces suggestions, désinscription de la
  newsletter, opposition (effacement), adresse en rebond.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from typing import Any

from django.db.models import Max, Q, QuerySet

from catalog.models import DeliverableType
from delivery.models import DeliveryStatus

from .models import Order, OrderStatus, RefusDesSuggestions, SuiteProposee

#: L'ordre dans lequel un projet a besoin des documents. L'étude de la
#: concurrence est la porte d'entrée la moins chère ; l'étude de marché amène
#: le business plan, que la banque attend ; la stratégie vient ensuite.
PARCOURS: tuple[str, ...] = (
    DeliverableType.COMPETITOR_STUDY.value,
    DeliverableType.MARKET_STUDY.value,
    DeliverableType.BUSINESS_PLAN.value,
    DeliverableType.BUSINESS_STRATEGY.value,
)

DELAI_MINIMUM = timedelta(days=7)
DELAI_MAXIMUM = timedelta(days=120)
#: Un envoi réservé (ligne sans aucune date) depuis plus longtemps que ça
#: s'est arrêté en route : on ne sait pas si le courriel est parti.
INTERRUPTION = timedelta(minutes=15)


class LienImpossible(RuntimeError):
    """La racine des liens publics n'est pas configurée : un lien de refus
    relatif ne mènerait nulle part depuis une messagerie."""

#: Une commande annulée ou en échec n'a pas été reçue : le projet n'a pas ce
#: document, et il reste à proposer.
_STATUTS_SANS_DOCUMENT = (OrderStatus.CANCELLED, OrderStatus.FAILED)


@dataclass
class Message:
    """Ce que le client lirait. UNE source pour l'aperçu et pour l'envoi
    (règle 5) : la gérante valide exactement ce qui part."""

    sujet: str
    titre: str
    phrases: list[str] = field(default_factory=list)
    bouton: str = ""
    lien: str = ""


@dataclass
class Candidate:
    commande: Order
    livre: str
    livre_le: datetime
    propose: str
    destinataire: str


def _libelle(type_document: str) -> str:
    from organisations.commandes import LIBELLES  # noqa: PLC0415

    return LIBELLES.get(type_document, type_document)


def _en_minuscule(libelle: str) -> str:
    """« Étude de marché » → « étude de marché » ; « Business plan » reste lisible."""
    return libelle[:1].lower() + libelle[1:]


def _meme_projet(commande: Order) -> QuerySet[Order]:
    """Les commandes du même projet. Sans projet, celles du même client et de
    la même organisation qui n'ont pas de projet non plus : c'est le cas d'un
    porteur qui achète pour lui-même."""
    if commande.projet_id is not None:
        return Order.objects.filter(projet_id=commande.projet_id)
    commandes = Order.objects.filter(
        customer_id=commande.customer_id, projet__isnull=True
    )
    if commande.organisation_id is None:
        return commandes.filter(organisation__isnull=True)
    return commandes.filter(organisation_id=commande.organisation_id)


def livrable_suivant(commande: Order) -> str:
    """Le premier livrable du parcours, après celui-ci, que le projet n'a pas.

    Chaîne vide quand il n'y en a pas : livrable hors parcours, ou projet qui
    a déjà tout ce qui vient après.
    """
    livre = commande.offer.deliverable_type
    if livre not in PARCOURS:
        return ""
    deja = set(
        _meme_projet(commande)
        .exclude(status__in=_STATUTS_SANS_DOCUMENT)
        .values_list("offer__deliverable_type", flat=True)
    )
    for suivant in PARCOURS[PARCOURS.index(livre) + 1 :]:
        if suivant not in deja:
            return suivant
    return ""


def adresse_refusee(adresse: str) -> bool:
    """Vrai si l'adresse ne doit recevoir AUCUN message commercial.

    Les quatre manières de l'avoir dit, ou de ne plus pouvoir recevoir : le
    refus de ces suggestions, la désinscription de la newsletter, l'effacement
    (opposition), le rebond.
    """
    from audience.adresses import adresse_normalisee, empreinte  # noqa: PLC0415
    from audience.models import Contact, Opposition  # noqa: PLC0415

    normalisee = adresse_normalisee(adresse)
    if normalisee is None:
        return True
    trace = empreinte(normalisee)
    if RefusDesSuggestions.objects.filter(empreinte=trace).exists():
        return True
    if Opposition.objects.filter(empreinte=trace).exists():
        return True
    contact = Contact.objects.filter(email__iexact=normalisee).first()
    if contact is None:
        return False
    if contact.rebond_le is not None:
        return True
    # Désinscrit, et pas revenu depuis : `inscrit_a_la_lettre` dit l'inverse
    # dès qu'une réinscription est postérieure.
    return contact.desinscrit_le is not None and not contact.inscrit_a_la_lettre


def _livrees_le(commandes: QuerySet[Order]) -> QuerySet[Any]:
    """Les commandes, avec `livre_le` : le dernier envoi RÉUSSI du document.
    Typé `Any` : l'annotation n'est pas un champ du modèle."""
    return commandes.annotate(
        livre_le=Max(
            "delivery_batches__sent_at",
            filter=Q(delivery_batches__status=DeliveryStatus.SENT),
        )
    )


def _tranchees() -> QuerySet[SuiteProposee]:
    """Les propositions qui comptent : toutes, sauf celles dont l'envoi a
    échoué (`echouee_le`), qui restent à faire."""
    return SuiteProposee.objects.filter(echouee_le__isnull=True)


def candidate(commande: Order, maintenant: datetime) -> Candidate | None:
    """La proposition qu'appelle cette commande, ou `None`.

    Appelée pour LISTER et de nouveau juste avant d'ENVOYER : entre les deux,
    le client a pu commander, se désinscrire, ou une autre livraison du projet
    a pu arriver. Une seule fonction pour les deux moments, sinon l'écran
    montrerait une proposition que l'envoi refuserait (ou l'inverse).
    """
    if commande.status != OrderStatus.DELIVERED:
        return None
    # Une proposition déjà tranchée — envoyée, écartée, ou dont l'envoi est en
    # cours ou a été interrompu — ne revient pas. Seul l'échec la remet en
    # liste : rien n'est parti.
    if _tranchees().filter(commande=commande).exists():
        return None
    livre_le = (
        _livrees_le(Order.objects.filter(pk=commande.pk))
        .values_list("livre_le", flat=True)
        .first()
    )
    if livre_le is None:
        return None
    age = maintenant - livre_le
    if age < DELAI_MINIMUM or age > DELAI_MAXIMUM:
        return None

    projet = _meme_projet(commande)
    # Seule la DERNIÈRE livraison du projet est candidate.
    plus_recente = (
        _livrees_le(projet.filter(status=OrderStatus.DELIVERED))
        .filter(livre_le__isnull=False)
        .order_by("-livre_le")
        .values_list("pk", flat=True)
        .first()
    )
    if plus_recente != commande.pk:
        return None

    propose = livrable_suivant(commande)
    if not propose:
        return None
    if _tranchees().filter(commande__in=projet, livrable_propose=propose).exists():
        return None

    destinataire = str(commande.customer.email or "").strip()
    if not destinataire or adresse_refusee(destinataire):
        return None
    return Candidate(
        commande=commande,
        livre=commande.offer.deliverable_type,
        livre_le=livre_le,
        propose=propose,
        destinataire=destinataire,
    )


def candidates(maintenant: datetime, limite: int = 200) -> list[Candidate]:
    """Les commandes qui attendent une proposition, la plus ancienne livraison
    d'abord : c'est celle dont le délai court le plus."""
    debut = maintenant - DELAI_MAXIMUM
    fin = maintenant - DELAI_MINIMUM
    commandes = (
        _livrees_le(
            Order.objects.filter(
                status=OrderStatus.DELIVERED,
                offer__deliverable_type__in=PARCOURS[:-1],
            )
            .filter(
                Q(suite_proposee__isnull=True)
                | Q(suite_proposee__echouee_le__isnull=False)
            )
            .select_related("customer", "offer", "organisation", "projet")
        )
        .filter(livre_le__gte=debut, livre_le__lte=fin)
        .order_by("livre_le")
    )
    resultat: list[Candidate] = []
    for commande in commandes:
        trouvee = candidate(commande, maintenant)
        if trouvee is not None:
            resultat.append(trouvee)
            if len(resultat) >= limite:
                break
    return resultat


def _lien_de_commande(commande: Order) -> str:
    """L'espace pour qui en a un ; sinon la page publique des études, d'où
    un porteur commande sans compte."""
    from django.conf import settings  # noqa: PLC0415

    base = str(getattr(settings, "EVKHA_APP_URL", "") or "").rstrip("/") or (
        "https://evkha.fr"
    )
    if commande.organisation_id is not None:
        return f"{base}/espace/commander"
    return f"{base}/etudes"


def message(trouvee: Candidate) -> Message:
    """Le courriel, en mots simples et au vous. Un avis au conditionnel, pas
    une injonction : le client a peut-être déjà ce qu'il lui faut.

    AUCUN mot ne s'accorde avec le livrable : « étude » est féminin, « business
    plan » masculin, et un accord calculé finirait par se tromper sur l'un
    d'eux. On ne dit donc ni « remis », ni « il », ni « le commander » : le
    sujet des phrases est « nous », « ce document » ou « l'étape suivante ».
    """
    from django.utils import timezone  # noqa: PLC0415

    from core.dates import date_francaise  # noqa: PLC0415
    from organisations.commandes import DESCRIPTIONS  # noqa: PLC0415

    livre = _en_minuscule(_libelle(trouvee.livre))
    # La date, pas « il y a quelques jours » : la proposition peut partir
    # jusqu'à quatre mois après l'envoi du document.
    remis_le = date_francaise(timezone.localtime(trouvee.livre_le).date())
    propose = _libelle(trouvee.propose)
    projet = trouvee.commande.projet
    pour = f" pour « {projet.nom} »" if projet is not None and projet.nom else ""
    contenu = DESCRIPTIONS.get(trouvee.propose, "")
    phrases = [
        f"Nous vous avons remis votre {livre}{pour} le {remis_le}. "
        "Nous espérons que ce document vous est utile.",
        f"L'étape suivante serait souvent : {_en_minuscule(propose)}.",
    ]
    if contenu:
        phrases.append(f"{propose} : {contenu}")
    phrases.extend([
        "Vous pouvez passer commande quand vous le souhaitez, ou pas du tout : "
        "ce message n'engage à rien.",
        "Une question sur votre projet ? Répondez simplement à ce message.",
    ])
    return Message(
        sujet=f"La suite de votre projet : {_en_minuscule(propose)}",
        titre=f"Après votre {livre}, {_en_minuscule(propose)} ?",
        phrases=phrases,
        bouton="Commander l'étape suivante",
        lien=_lien_de_commande(trouvee.commande),
    )


def empreinte_du_message(texte: Message, destinataire: str) -> str:
    """Ce que la gérante a lu, réduit à une empreinte.

    L'aperçu la porte, l'envoi la renvoie, le serveur la recalcule juste
    avant d'envoyer : si le message ou le destinataire a changé entre les
    deux (projet renommé, adresse corrigée, livrable commandé entre-temps),
    rien ne part. Ce qui part est exactement ce qui a été relu.
    """
    contenu = json.dumps(
        {"destinataire": destinataire, **asdict(texte)},
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(contenu.encode("utf-8")).hexdigest()


def lien_d_arret(suite: SuiteProposee) -> str:
    """Le lien « ne plus recevoir ces suggestions » : absolu, jeton opaque,
    aucune donnée personnelle dans l'adresse.

    Lève `LienImpossible` sans racine configurée (règle 1) : mieux vaut ne
    rien envoyer qu'un message commercial dont le refus ne marche pas.
    """
    from django.urls import reverse  # noqa: PLC0415
    from lettre.gabarit import adresse_publique  # noqa: PLC0415

    racine = adresse_publique()
    if not racine.startswith(("https://", "http://")):
        msg = "EVKHA_BASE_URL n'est pas configurée : le lien de refus serait relatif."
        raise LienImpossible(msg)
    return racine + reverse("suites-arret", kwargs={"jeton": suite.jeton})


def interrompues(maintenant: datetime) -> QuerySet[SuiteProposee]:
    """Les envois réservés puis arrêtés en route : aucune date, et plus
    vieux que `INTERRUPTION`. Ils ne reviennent pas seuls en liste — le
    courriel est peut-être parti — mais l'écran les montre (règle 1), et
    la gérante décide de les remettre en liste."""
    return SuiteProposee.objects.filter(
        envoyee_le__isnull=True,
        ecartee_le__isnull=True,
        echouee_le__isnull=True,
        # `updated_at` : une ligne en échec reprise repart de zéro.
        updated_at__lt=maintenant - INTERRUPTION,
    ).select_related("commande__customer", "commande__organisation", "commande__projet")
