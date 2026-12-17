"""Le seul endroit qui parle a Stripe, et qui refuse de le faire sans cle.

La cle n'est jamais lue ailleurs. Elle n'est pas non plus posee sur le module
`stripe` global (`stripe.api_key = ...`) : cette affectation est un etat
partage par tout le processus, qui survit a un test, traverse une requete, et
rend impossible de dire en lisant un appel avec quelle cle il part. Elle est
donc passee explicitement a chaque appel.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

import stripe
from django.conf import settings

from organisations.models import Formule, Organisation

_log = logging.getLogger(__name__)


class PaiementIndisponible(RuntimeError):
    """Stripe n'est pas configure, ou refuse la demande.

    Volontairement une seule exception pour les deux cas. L'appelant n'a rien
    de different a faire : dans les deux cas il ne peut pas encaisser, et dans
    les deux cas la personne en face doit lire une phrase qui ne parle ni de
    cle d'API ni de code HTTP.
    """


def cle_secrete() -> str:
    """La cle, ou une erreur. Jamais une chaine vide rendue silencieusement.

    Regle 1 : un controle qui n'a rien a comparer echoue bruyamment. Rendre
    `""` ici aurait laisse partir un appel Stripe anonyme, dont l'echec se
    serait manifeste trois couches plus loin sous une forme incomprehensible.
    """
    cle = str(getattr(settings, "STRIPE_SECRET_KEY", "") or "")
    if not cle:
        raise PaiementIndisponible(
            "Le paiement n'est pas encore configuré sur cette plateforme."
        )
    return cle


def secret_de_signature() -> str:
    """Le secret du point de terminaison, ou une erreur.

    Meme raisonnement, avec une consequence plus grave : sans lui on ne peut
    pas distinguer un evenement venu de Stripe d'un POST fabrique. Voir
    `vues.webhook`, qui refuse plutot que de faire confiance.
    """
    secret = str(getattr(settings, "STRIPE_WEBHOOK_SECRET", "") or "")
    if not secret:
        raise PaiementIndisponible(
            "La vérification des événements de paiement n'est pas configurée."
        )
    return secret


def configure() -> bool:
    """Stripe est-il utilisable ? Pour l'affichage seulement.

    Ne sert jamais a autoriser quoi que ce soit — seulement a dire a
    l'interface s'il faut proposer un bouton de paiement ou une explication.
    """
    return bool(
        str(getattr(settings, "STRIPE_SECRET_KEY", "") or "")
        and str(getattr(settings, "STRIPE_WEBHOOK_SECRET", "") or "")
    )


def _adresse_de_retour(chemin: str) -> str:
    """Une URL absolue vers l'espace client, batie sur EVKHA_APP_URL.

    Le meme reglage sert deja aux liens d'invitation et de mot de passe
    (`organisations/identifiants.py`). En introduire un second pour Stripe
    aurait cree deux adresses du meme site, qui divergent le jour d'un
    changement de domaine (regle 5).
    """
    base = str(getattr(settings, "EVKHA_APP_URL", "") or "").rstrip("/")
    if not base:
        raise PaiementIndisponible(
            "L'adresse de l'espace client n'est pas configurée."
        )
    return f"{base}{chemin}"


@dataclass(frozen=True)
class SessionOuverte:
    """Une session Checkout, telle que Stripe vient de la creer.

    L'adresse seule ne suffisait plus : sans l'IDENTIFIANT, une tentative de
    paiement ouverte ne peut pas etre retrouvee au retour du webhook, et un
    panier abandonne reste invisible pour toujours.
    """

    identifiant: str
    adresse: str


def creer_session_de_paiement(
    organisation: Organisation, formule: Formule, *, email: str
) -> SessionOuverte:
    """Ouvre une session Checkout et rend l'adresse ou envoyer la personne.

    `mode="subscription"` et non `payment` : c'est Stripe qui portera ensuite
    le prelevement mensuel, ses echecs et ses relances. Reconduire nous-memes
    un abonnement mensuel reviendrait a reecrire une facturation recurrente,
    et a en heriter les cas tordus (carte expiree, contestation, proratisation
    d'un changement de formule en cours de mois).

    L'identifiant de l'organisation voyage a DEUX endroits, et ce n'est pas
    une redondance inutile :

    - `client_reference_id` sur la session, lu a `checkout.session.completed` ;
    - `subscription_data.metadata`, qui se retrouve sur l'abonnement Stripe
      lui-meme, donc sur CHAQUE facture mensuelle ulterieure.

    Sans le second, la premiere echeance saurait a qui doter, et aucune des
    suivantes : un evenement `invoice.paid` du mois prochain n'a pas de
    session Checkout derriere lui.
    """
    tarif = str(formule.reference_paiement or "").strip()
    if not tarif:
        raise PaiementIndisponible(
            f"La formule « {formule.libelle} » n'a pas encore de tarif Stripe. "
            "Renseignez sa référence de paiement en administration."
        )

    # L'adresse est OMISE quand on ne l'a pas, jamais envoyee a vide : Stripe
    # attend une adresse valable, et `customer_email=None` n'est pas la meme
    # chose que « ne pas preciser ». C'est aussi ce que dit son typage, qui
    # refuse `str | None` — le contourner par un `type: ignore` aurait cache un
    # appel que Stripe rejette.
    facultatifs: dict[str, Any] = {}
    if email:
        facultatifs["customer_email"] = email

    try:
        session: Any = stripe.checkout.Session.create(
            api_key=cle_secrete(),
            # Nom et adresse de facturation : la facture EVKHA les reprend.
            billing_address_collection="required",
            mode="subscription",
            line_items=[{"price": tarif, "quantity": 1}],
            # Le champ « code promo » de la page Stripe. Ouvert ici et sur les
            # études à l'unité, nulle part ailleurs (demande de la cliente du
            # 17/12/2026 : « sur les études et abonnements »). Le code, son
            # taux, sa date de fin et sa durée sur un abonnement se règlent
            # chez Stripe, seule source de ces faits (règle 5).
            allow_promotion_codes=True,
            client_reference_id=str(organisation.id),
            # `?paiement=ok` n'est PAS une preuve de paiement : c'est le
            # navigateur qui revient, et n'importe qui peut taper cette adresse.
            # L'interface s'en sert seulement pour savoir qu'il faut attendre le
            # webhook, jamais pour ouvrir l'espace (voir `vues_espace.moi`).
            success_url=_adresse_de_retour("/espace/souscription?paiement=ok"),
            cancel_url=_adresse_de_retour("/espace/souscription?paiement=abandon"),
            subscription_data={
                "metadata": {
                    "organisation_id": str(organisation.id),
                    "formule_code": formule.code,
                },
            },
            metadata={
                "organisation_id": str(organisation.id),
                "formule_code": formule.code,
            },
            **facultatifs,
        )
    except stripe.StripeError as exc:
        # Le message de Stripe part dans le journal, jamais a l'ecran : il cite
        # volontiers l'identifiant du tarif et le mode de la cle.
        _log.error(
            "Stripe a refuse la creation de session (organisation=%s, formule=%s) : %s",
            organisation.id, formule.code, exc,
        )
        raise PaiementIndisponible(
            "Le paiement est momentanément indisponible. Réessayez dans "
            "quelques minutes."
        ) from exc

    adresse = str(session.get("url") or "")
    if not adresse:
        raise PaiementIndisponible(
            "Le paiement est momentanément indisponible. Réessayez dans "
            "quelques minutes."
        )
    return SessionOuverte(
        identifiant=str(session.get("id") or ""), adresse=adresse
    )


def creer_paiement_de_credits(
    *,
    organisation: Any,
    formule: Any,
    quantite: int,
    email: str = "",
) -> SessionOuverte:
    """Ouvre un paiement PONCTUEL pour des credits supplementaires.

    `mode="payment"` et non `subscription` : c'est un achat unique, pas un
    engagement. Le confondre avec l'abonnement creerait un second prelevement
    mensuel a cote du premier — le client paierait deux fois par mois pour
    avoir achete des credits une fois.

    Le montant est transmis A LA VOLEE (`price_data`) plutot que par un tarif
    Stripe preenregistre. Un tarif par formule ferait quatre produits de plus a
    creer et a tenir a jour, et le prix du credit supplementaire vit deja dans
    la formule, en administration : le dupliquer chez Stripe ferait deux
    verites pour un meme tarif (regle 5), et celle de Stripe gagnerait sans que
    personne ne l'ait decide.

    La QUANTITE voyage dans les metadonnees. La relire depuis le montant paye
    serait une division, donc une occasion de se tromper d'un credit le jour
    ou une remise ou un arrondi s'en mele.
    """
    prix_unitaire = int(getattr(formule, "prix_credit_supplementaire_cents", 0) or 0)
    if prix_unitaire <= 0:
        raise PaiementIndisponible(
            f"La formule « {formule.libelle} » ne propose pas de credit "
            "supplementaire. Renseignez son tarif en administration."
        )

    facultatifs: dict[str, Any] = {}
    if email:
        facultatifs["customer_email"] = email

    libelle = (
        f"{quantite} credit supplementaire"
        if quantite == 1
        else f"{quantite} credits supplementaires"
    )

    try:
        session: Any = stripe.checkout.Session.create(
            api_key=cle_secrete(),
            # Nom et adresse de facturation : la facture EVKHA les reprend.
            billing_address_collection="required",
            mode="payment",
            line_items=[{
                "price_data": {
                    "currency": str(getattr(formule, "devise", "EUR") or "EUR").lower(),
                    "unit_amount": prix_unitaire,
                    "product_data": {"name": f"EVKHA — {libelle}"},
                },
                "quantity": quantite,
            }],
            client_reference_id=str(organisation.id),
            success_url=_adresse_de_retour("/espace/credits?achat=ok"),
            cancel_url=_adresse_de_retour("/espace/credits?achat=abandon"),
            metadata={
                "organisation_id": str(organisation.id),
                "formule_code": formule.code,
                # Ce qui distingue cet achat d'une souscription au webhook.
                "achat": "credits",
                "quantite": str(quantite),
            },
            **facultatifs,
        )
    except stripe.StripeError as exc:
        _log.error(
            "Stripe a refuse l'achat de credits (organisation=%s, quantite=%s) : %s",
            organisation.id, quantite, exc,
        )
        raise PaiementIndisponible(
            "Le paiement est momentanément indisponible. Réessayez dans "
            "quelques minutes."
        ) from exc

    adresse = str(session.get("url") or "")
    if not adresse:
        raise PaiementIndisponible(
            "Le paiement est momentanément indisponible. Réessayez dans "
            "quelques minutes."
        )
    return SessionOuverte(
        identifiant=str(session.get("id") or ""), adresse=adresse
    )


def creer_paiement_de_livrable(
    *, offre: Any, email: str = "", organisation: Any = None
) -> SessionOuverte:
    """Ouvre un paiement PONCTUEL pour UN livrable, sans compte prealable.

    C'est la porte d'entree du public direct : quelqu'un lit une page de vente,
    clique, paie, et se retrouve dans son espace avec de quoi lancer son etude.
    Il n'a ni organisation, ni formule, ni mot de passe — rien n'existe encore
    de lui au moment ou cette session s'ouvre.

    D'ou les deux differences avec `creer_paiement_de_credits`, qui part d'une
    organisation deja connue :

    - **Aucun `client_reference_id`.** Il n'y a personne a referencer. Ce qui
      identifie l'achat, c'est le slug de l'offre dans les metadonnees, et
      l'adresse que Stripe collecte lui-meme.
    - **L'adresse est OBLIGATOIRE cote Stripe** (`customer_creation`), parce
      que c'est le seul lien entre le paiement et la personne. Sans elle, un
      paiement encaisse ne pourrait etre rattache a aucun compte, et l'argent
      serait pris sans que rien ne puisse etre livre.

    Le montant vient de `offre.prix_unitaire_cents`, transmis a la volee. Un
    tarif Stripe preenregistre par livrable ferait quatre produits de plus a
    tenir a jour a cote du catalogue, et la modification d'un prix en
    administration cesserait d'avoir le moindre effet (regle 5).

    ## `organisation` : le rachat depuis l'espace

    Quand la personne est DEJA connectee — elle rachete une etude depuis son
    tableau de bord —, son organisation voyage dans les metadonnees, et c'est
    elle qui sera creditee.

    Sans cela, le rattachement se ferait par l'adresse collectee par Stripe.
    Or Stripe la laisse modifier sur sa propre page : quelqu'un qui la corrige,
    ou qui paie avec l'adresse de sa societe, se verrait ouvrir un SECOND
    espace. Il aurait paye, tout serait en regle, et son credit l'attendrait
    dans un compte ou il ne se connectera jamais.
    """
    prix = int(getattr(offre, "prix_unitaire_cents", 0) or 0)
    if prix <= 0:
        raise PaiementIndisponible(
            f"L'offre « {getattr(offre, 'name', '')} » n'a pas de tarif à "
            "l'unité. Renseignez-le en administration."
        )

    facultatifs: dict[str, Any] = {}
    if email:
        facultatifs["customer_email"] = email

    try:
        session: Any = stripe.checkout.Session.create(
            api_key=cle_secrete(),
            # Nom et adresse de facturation : la facture EVKHA les reprend.
            billing_address_collection="required",
            mode="payment",
            line_items=[{
                "price_data": {
                    "currency": "eur",
                    "unit_amount": prix,
                    "product_data": {"name": f"EVKHA — {offre.name}"},
                },
                "quantity": 1,
            }],
            # Voir `creer_session_de_paiement`. Celui qui ouvre ce champ doit
            # passer `remise_admise=True` à `achats.exiger_ce_qui_a_ete_ouvert`,
            # sans quoi l'acheteur paie et n'est pas livré.
            allow_promotion_codes=True,
            # Stripe rend l'identifiant de session dans l'adresse de retour :
            # c'est lui qui permet a la page d'arrivee de reconnaitre l'achat
            # et d'ouvrir la session, sans attendre le webhook.
            success_url=_adresse_de_retour(
                "/acheter/retour?session={CHECKOUT_SESSION_ID}"
            ),
            cancel_url=_adresse_de_retour(f"/acheter/{offre.slug}?paiement=abandon"),
            metadata={
                # Ce qui distingue cet achat d'une souscription et d'un achat
                # de credits au webhook.
                "achat": "livrable",
                "offre_slug": offre.slug,
                **(
                    {"organisation_id": str(organisation.id)}
                    if organisation is not None
                    else {}
                ),
            },
            **facultatifs,
        )
    except stripe.StripeError as exc:
        # Le TYPE de l'erreur, pas son message, qui cite volontiers l'adresse
        # saisie par un visiteur anonyme (meme regle que les formations).
        _log.error(
            "Stripe a refuse l'achat du livrable %s : %s",
            offre.slug, type(exc).__name__,
        )
        raise PaiementIndisponible(
            "Le paiement est momentanément indisponible. Réessayez dans "
            "quelques minutes."
        ) from exc

    adresse = str(session.get("url") or "")
    if not adresse:
        raise PaiementIndisponible(
            "Le paiement est momentanément indisponible. Réessayez dans "
            "quelques minutes."
        )
    return SessionOuverte(
        identifiant=str(session.get("id") or ""), adresse=adresse
    )


def creer_paiement_de_produit(
    *, produit: Any, email: str = "", organisation: Any = None
) -> SessionOuverte:
    """Ouvre un paiement PONCTUEL pour un produit de boutique.

    Un produit de boutique est une etude DEJA REDIGEE : le paiement ne
    declenche aucune production, il ouvre un acces a un fichier. La session
    porte donc `achat="produit"`, que le webhook et la page de retour
    distinguent de l'achat d'un livrable a produire.

    **Rien de ce que le navigateur envoie ne fixe le prix.** Le montant est lu
    sur le produit, et transmis a la volee. Un tarif preenregistre chez le
    prestataire ferait deux verites pour un meme prix, et celle du prestataire
    l'emporterait sans que personne ne l'ait decide.

    `organisation` est fournie quand l'achat part de l'espace client. Le
    rattachement se fait alors sur elle, et non sur l'adresse : le prestataire
    laisse modifier cette adresse sur sa propre page, et un acheteur connecte
    qui la corrige se verrait sinon ouvrir un second espace.
    """
    prix = int(getattr(produit, "prix_cents", 0) or 0)
    if prix <= 0 or not getattr(produit, "fichier", None):
        raise PaiementIndisponible(
            "Cette étude n'est pas disponible à la vente pour le moment."
        )

    facultatifs: dict[str, Any] = {}
    if email:
        facultatifs["customer_email"] = email

    try:
        session: Any = stripe.checkout.Session.create(
            api_key=cle_secrete(),
            # Nom et adresse de facturation : la facture EVKHA les reprend.
            billing_address_collection="required",
            mode="payment",
            line_items=[{
                "price_data": {
                    "currency": str(getattr(produit, "devise", "EUR") or "EUR").lower(),
                    "unit_amount": prix,
                    "product_data": {"name": str(produit.titre)},
                },
                "quantity": 1,
            }],
            success_url=_adresse_de_retour(
                "/boutique/retour?session={CHECKOUT_SESSION_ID}"
            ),
            cancel_url=_adresse_de_retour(
                f"/boutique/{produit.slug}?paiement=abandon"
            ),
            metadata={
                # Ce qui distingue cet achat d'une souscription, d'un achat de
                # credits et d'un livrable a produire.
                "achat": "produit",
                "produit_slug": str(produit.slug),
                **(
                    {"organisation_id": str(organisation.id)}
                    if organisation is not None
                    else {}
                ),
            },
            **facultatifs,
        )
    except stripe.StripeError as exc:
        # Le TYPE de l'erreur, pas son message (meme regle que les formations).
        _log.error(
            "Stripe a refuse l'achat du produit %s : %s",
            produit.slug, type(exc).__name__,
        )
        raise PaiementIndisponible(
            "Le paiement est momentanément indisponible. Réessayez dans "
            "quelques minutes."
        ) from exc

    adresse = str(session.get("url") or "")
    if not adresse:
        raise PaiementIndisponible(
            "Le paiement est momentanément indisponible. Réessayez dans "
            "quelques minutes."
        )
    return SessionOuverte(
        identifiant=str(session.get("id") or ""), adresse=adresse
    )


def creer_paiement_de_formation(
    *, formation: Any, email: str = "", organisation: Any = None
) -> SessionOuverte:
    """Ouvre un paiement PONCTUEL pour une formation en ligne.

    Décision de la cliente du 20/11/2026 : une formation ne se vend ni par un
    lien de paiement extérieur ni par courriel. Elle se paie ici, et l'acheteur
    la retrouve dans son espace. La session porte `achat="formation"`, que le
    webhook et la page de retour distinguent des trois autres achats.

    **Rien de ce que le navigateur envoie ne fixe le prix.** Montant et devise
    sont lus sur la formation et transmis à la volée, pour la raison écrite
    dans `creer_paiement_de_produit`.

    **On n'encaisse pas pour rien.** Une formation sans prix ou sans leçon
    présente est refusée ICI aussi, avec la règle de `catalog.formations` et
    non une copie : les vues passent déjà par `a_vendre`, mais c'est cette
    fonction qui parle au prestataire, et un troisième appelant ne doit pas
    pouvoir vendre un espace vide.

    `organisation` est fournie quand l'achat part de l'espace client : le
    rattachement se fait alors sur elle, et non sur l'adresse collectée.
    """
    from catalog import formations as regles  # noqa: PLC0415 — évite un cycle

    prix = int(getattr(formation, "prix_cents", 0) or 0)
    if prix <= 0 or not regles.a_un_programme(formation):
        raise PaiementIndisponible(
            "Cette formation n'est pas disponible à la vente pour le moment."
        )

    facultatifs: dict[str, Any] = {}
    if email:
        facultatifs["customer_email"] = email

    try:
        session: Any = stripe.checkout.Session.create(
            api_key=cle_secrete(),
            # Nom et adresse de facturation : la facture EVKHA les reprend.
            billing_address_collection="required",
            mode="payment",
            line_items=[{
                "price_data": {
                    "currency": str(
                        getattr(formation, "devise", "EUR") or "EUR"
                    ).lower(),
                    "unit_amount": prix,
                    "product_data": {"name": f"Formation — {formation.titre}"},
                },
                "quantity": 1,
            }],
            success_url=_adresse_de_retour(
                "/formations/retour?session={CHECKOUT_SESSION_ID}"
            ),
            cancel_url=_adresse_de_retour("/formations?paiement=abandon"),
            metadata={
                # Ce qui distingue cet achat d'une souscription, d'un achat de
                # crédits, d'un livrable à produire et d'une étude de boutique.
                "achat": "formation",
                "formation_slug": str(formation.slug),
                **(
                    {"organisation_id": str(organisation.id)}
                    if organisation is not None
                    else {}
                ),
            },
            **facultatifs,
        )
    except stripe.StripeError as exc:
        # Le TYPE de l'erreur, pas son message : celui de Stripe cite
        # volontiers la cle, un identifiant de requete, ou l'adresse que le
        # visiteur vient de saisir (audit de securite du 20/11/2026).
        _log.error(
            "Stripe a refuse l'achat de la formation %s : %s",
            formation.slug, type(exc).__name__,
        )
        raise PaiementIndisponible(
            "Le paiement est momentanément indisponible. Réessayez dans "
            "quelques minutes."
        ) from exc

    adresse = str(session.get("url") or "")
    if not adresse:
        raise PaiementIndisponible(
            "Le paiement est momentanément indisponible. Réessayez dans "
            "quelques minutes."
        )
    return SessionOuverte(
        identifiant=str(session.get("id") or ""), adresse=adresse
    )


def relire_la_session(identifiant: str) -> dict[str, Any]:
    """Relit une session Checkout chez Stripe, pour la page de retour.

    **Le navigateur ne prouve rien.** L'identifiant de session arrive par
    l'adresse de retour, donc de l'exterieur : le croire sur parole
    reviendrait a livrer une etude a quiconque devine une chaine commencant
    par `cs_`. C'est Stripe qui dit si elle est payee, et lui seul.
    """
    try:
        session: Any = stripe.checkout.Session.retrieve(
            identifiant, api_key=cle_secrete()
        )
    except stripe.StripeError as exc:
        # Reference abregee et TYPE de l'erreur seulement : l'identifiant
        # entier ouvre la premiere session du compte ne de ce paiement, et le
        # message de Stripe le repete (audit de securite du 20/11/2026).
        from .achats import reference_abregee  # noqa: PLC0415 — evite un cycle

        _log.warning(
            "Session Stripe %s illisible : %s",
            reference_abregee(identifiant), type(exc).__name__,
        )
        raise PaiementIndisponible(
            "Ce paiement n'a pas pu être vérifié. Réessayez dans quelques "
            "minutes, ou écrivez-nous."
        ) from exc
    return dict(session)


def arreter_le_renouvellement(reference_stripe: str) -> str:
    """Demande à Stripe de ne plus reconduire cet abonnement.

    **`cancel_at_period_end` et non une résiliation immédiate.** Le mois en
    cours est payé : le couper à l'instant du clic reprendrait ce que le client
    vient de régler. Il garde donc son accès et ses crédits jusqu'au terme, et
    rien n'est prélevé ensuite.

    C'est aussi ce qui rend le geste réversible sans repasser par une carte —
    voir `reprendre_le_renouvellement`. Une annulation sèche
    (`Subscription.cancel`) obligerait à ressaisir un moyen de paiement pour
    revenir, ce qui transforme une hésitation en départ définitif.

    Retourne la date de fin, en texte ISO, ou une chaîne vide si Stripe ne la
    donne pas — l'appelant l'affiche, il ne s'en sert pas pour décider.
    """
    try:
        abonnement: Any = stripe.Subscription.modify(
            reference_stripe, api_key=cle_secrete(), cancel_at_period_end=True
        )
    except stripe.InvalidRequestError as exc:
        if getattr(exc, "code", "") == "resource_missing":
            # L'abonnement n'existe plus chez Stripe (déjà annulé depuis son
            # tableau de bord) : il n'y a plus rien à arrêter, et refuser ici
            # rendrait la résiliation locale impossible pour toujours.
            _log.info("Abonnement Stripe %s déjà absent : rien à arrêter.", reference_stripe)
            return ""
        _log.error("Stripe refuse l'arret du renouvellement %s : %s", reference_stripe, exc)
        raise PaiementIndisponible(
            "L'arrêt de l'abonnement n'a pas pu être enregistré. Réessayez dans "
            "quelques minutes ; rien n'a été modifié."
        ) from exc
    except stripe.StripeError as exc:
        _log.error("Stripe refuse l'arret du renouvellement %s : %s", reference_stripe, exc)
        raise PaiementIndisponible(
            "L'arrêt de l'abonnement n'a pas pu être enregistré. Réessayez dans "
            "quelques minutes ; rien n'a été modifié."
        ) from exc
    return _fin_de_periode(abonnement)


def reprendre_le_renouvellement(reference_stripe: str) -> None:
    """Annule l'arrêt : l'abonnement se reconduira de nouveau.

    Tant que le terme n'est pas atteint, revenir sur sa décision ne doit rien
    coûter — ni un nouveau paiement, ni une nouvelle saisie de carte.
    """
    try:
        stripe.Subscription.modify(
            reference_stripe, api_key=cle_secrete(), cancel_at_period_end=False
        )
    except stripe.StripeError as exc:
        _log.error("Stripe refuse la reprise de %s : %s", reference_stripe, exc)
        raise PaiementIndisponible(
            "La reprise de l'abonnement n'a pas pu être enregistrée. Réessayez "
            "dans quelques minutes."
        ) from exc


def changer_de_formule(reference_stripe: str, formule: Formule) -> None:
    """Bascule un abonnement Stripe sur le tarif d'une autre formule.

    `proration_behavior="create_prorations"` : Stripe calcule lui-même ce qui
    reste dû ou ce qui est rendu sur le mois en cours. Écrire ce calcul ici en
    donnerait deux versions — la sienne, qui facture, et la nôtre, qui affiche
    (règle 5).

    On modifie la LIGNE existante au lieu d'en ajouter une : ajouter reviendrait
    à facturer les deux formules ensemble, ce qui est précisément le défaut
    qu'un abonné remarque sur son relevé et pas sur notre écran.
    """
    tarif = str(formule.reference_paiement or "").strip()
    if not tarif:
        raise PaiementIndisponible(
            f"La formule « {formule.libelle} » n'a pas encore de tarif Stripe. "
            "Renseignez sa référence de paiement en administration."
        )
    try:
        actuel: Any = stripe.Subscription.retrieve(
            reference_stripe, api_key=cle_secrete()
        )
        lignes = (actuel.get("items") or {}).get("data") or []
        if not lignes:
            raise PaiementIndisponible(
                "Cet abonnement n'a aucune ligne de facturation chez Stripe."
            )
        stripe.Subscription.modify(
            reference_stripe,
            api_key=cle_secrete(),
            items=[{"id": lignes[0]["id"], "price": tarif}],
            proration_behavior="create_prorations",
        )
    except stripe.StripeError as exc:
        _log.error(
            "Stripe refuse le changement de formule %s -> %s : %s",
            reference_stripe, formule.code, exc,
        )
        raise PaiementIndisponible(
            "Le changement de formule n'a pas pu être enregistré. Réessayez "
            "dans quelques minutes ; votre formule actuelle est inchangée."
        ) from exc


def _fin_de_periode(abonnement: dict[str, Any]) -> str:
    """La fin de la période en cours, en ISO, depuis un abonnement Stripe.

    Stripe l'expose au niveau de l'abonnement dans les versions anciennes, et
    au niveau de la ligne de facturation depuis 2025. Lire les deux coûte cinq
    lignes ; n'en lire qu'une donne une date vide en production et une date
    juste en recette.
    """
    from datetime import UTC, datetime

    horodatage = abonnement.get("current_period_end")
    if not horodatage:
        for ligne in (abonnement.get("items") or {}).get("data") or []:
            if ligne.get("current_period_end"):
                horodatage = ligne["current_period_end"]
                break
    if not horodatage:
        return ""
    return datetime.fromtimestamp(int(horodatage), tz=UTC).isoformat()
