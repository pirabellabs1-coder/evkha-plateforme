"""API de l'espace client (lot 4, §9).

Toutes les vues sont **cloisonnées par organisation**. C'est la propriété la
plus importante du module : une agence ne doit jamais voir le portefeuille, les
clients finaux ou les livrables d'une autre. Le cloisonnement ne repose pas sur
un filtre que chaque vue devrait penser à écrire, mais sur un décorateur qui
résout l'organisation depuis le jeton et la passe en argument. Une vue ne peut
donc pas *oublier* de filtrer : elle n'a jamais accès à autre chose.

Les droits du §12 sont vérifiés par le même décorateur, contre la table unique
de `services.DROITS`.
"""
from __future__ import annotations

import json
import logging
import unicodedata
from collections.abc import Callable
from datetime import datetime, timedelta
from functools import wraps
from typing import Any

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.validators import validate_email
from django.db import DataError
from django.db.models import Field, Sum
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods
from paiement import stripe_api as paiement_stripe

from customers.models import Customer
from evkha import retention
from generation.models import GenerationJob, JobStatus
from generation.rendu_word.palette import est_une_couleur
from generation.rendu_word.palette import normaliser as normaliser_couleur

from . import (
    accord_assistance,
    commandes,
    courriels,
    credits,
    fichiers,
    formulaires,
    identifiants,
    liaison,
    limitation,
    projets,
    services,
    suivi,
)
from .authentification import (
    AuthentificationRefuseeError,
    compte_du_jeton,
    fermer_session,
    ouvrir_session,
    revoquer_tous_les_jetons,
    session_du_jeton,
)
from .models import (
    AbonnementOrganisation,  # noqa: F401 — type de retour de `abonnement_actif`
    CategorieFichier,
    ClientFinal,
    DemandeCommerciale,
    Formule,
    MembreOrganisation,
    MouvementCredit,
    ObjetTentative,
    Organisation,
    PieceJointe,
    Projet,
    RoleOrganisation,
    Signalement,
    StatutAbonnement,
    StatutDemande,
    StatutSignalement,
    SujetSignalement,
    TentativePaiement,
    TypeDeCompte,
    TypeDemande,
    TypeMouvement,
)

_log = logging.getLogger(__name__)


def _jeton(request: HttpRequest) -> str:
    entete = request.headers.get("Authorization", "")
    return entete[7:].strip() if entete.lower().startswith("bearer ") else ""


def _refus(message: str, code: str, statut: int) -> JsonResponse:
    return JsonResponse({"error": message, "code": code}, status=statut)


#: Méthodes qui MODIFIENT quelque chose. Liste fermée, et volontairement pas
#: son complément : un verbe exotique inconnu doit compter comme une écriture,
#: pas passer pour une lecture (règle 1).
METHODES_SURES = frozenset({"GET", "HEAD", "OPTIONS"})


#: Durée d'engagement minimale, en mois.
#:
#: Ce n'est pas une invention technique : la page publique l'annonce depuis
#: toujours (« Engagement minimum de 3 mois, puis sans engagement »), et la
#: cliente l'a confirmée le 07/08/2026 comme une regle deja en vigueur sur ses
#: autres pages de vente. Rien ne l'appliquait cote code : un abonne pouvait
#: resilier le lendemain de sa souscription.
#:
#: Le nombre vit ICI et nulle part ailleurs. Le recopier dans le texte de la
#: page ferait deux verites pour une meme regle, et le jour ou l'engagement
#: passe a six mois, l'une des deux resterait a trois (regle 5).
MOIS_ENGAGEMENT = 3


def fin_de_l_engagement(
    abonnement: AbonnementOrganisation,
) -> datetime | None:
    """La date de fin d'engagement si elle est A VENIR, sinon `None`.

    Rendre `None` quand l'engagement est echu plutot qu'une date passee : le
    seul usage est de savoir s'il faut refuser, et une date passee obligerait
    chaque appelant a refaire la comparaison — donc a pouvoir se tromper.

    Le calcul part de `debut_le`, la date de souscription. Trois mois se
    comptent en mois calendaires, pas en 90 jours : un abonnement du 31 janvier
    finit son engagement le 30 avril, ce qu'un client comprend, la ou le
    1er mai le surprendrait.
    """
    debut = abonnement.debut_le
    if debut is None:
        return None

    mois = debut.month - 1 + MOIS_ENGAGEMENT
    annee = debut.year + mois // 12
    mois = mois % 12 + 1
    # Le meme quantieme, ramene au dernier jour du mois s'il n'existe pas —
    # 31 janvier + 3 mois donne le 30 avril, et non le 1er mai.
    import calendar  # noqa: PLC0415

    jour = min(debut.day, calendar.monthrange(annee, mois)[1])
    fin = debut.replace(year=annee, month=mois, day=jour)

    return fin if fin > timezone.now() else None


def abonnement_actif(organisation: Organisation) -> AbonnementOrganisation | None:
    """L'abonnement actif de cette organisation, s'il y en a un.

    Une seule fonction pour la garde ET pour l'affichage (`moi`, `formules`) :
    deux facons de repondre a « cette organisation a-t-elle un abonnement ? »
    finiraient par ne pas etre d'accord, et le desaccord se lirait comme un
    espace ferme qui s'annonce ouvert (regle 5).
    """
    return (
        organisation.abonnements.select_related("formule")
        .filter(statut=StatutAbonnement.ACTIF)
        .first()
    )


def acces_ouvert(organisation: Organisation) -> bool:
    """Cette organisation a-t-elle droit à son espace ?

    **Ce n'est pas « a-t-elle un abonnement actif ».** J'ai commencé par écrire
    cela, et 90 tests l'ont démenti d'un coup — à raison. Deux cas légitimes
    tombaient :

    - une organisation **résiliée** qui a encore des crédits ACHETÉS. Ceux-là
      sont pérennes par construction (`credits.detail_solde`), et lui fermer la
      porte reviendrait à encaisser un achat puis à en interdire l'usage ;
    - une organisation **dotée à la main** depuis l'administration — geste
      commercial, dépannage, compte de démonstration — qui n'a jamais eu de
      formule.

    Le critère juste n'est pas l'abonnement du jour, c'est : **quelqu'un a-t-il
    décidé que cette organisation reçoive quelque chose ?** Or un crédit n'entre
    dans un portefeuille que par deux portes, toutes deux volontaires : une
    souscription payée, ou un geste d'administration. Un mouvement, quel qu'il
    soit, prouve donc qu'une décision a été prise.

    Restent les deux clauses ci-dessous, et elles posent deux questions
    différentes — « paie-t-elle aujourd'hui ? » et « a-t-elle jamais reçu
    quelque chose ? ». La première seule fermerait la porte aux résiliés ; la
    seconde seule la fermerait à un abonné dont la formule ne dote rien
    (`credits_par_echeance = 0`) ou dont la première échéance n'est pas encore
    tombée.

    Ce qu'aucune des deux ne laisse passer, c'est exactement le cas visé : un
    compte créé par le formulaire public, qui n'a rien payé et à qui personne
    n'a rien accordé.
    """
    if abonnement_actif(organisation) is not None:
        return True
    return MouvementCredit.objects.filter(
        portefeuille__organisation=organisation
    ).exists()


def espace(
    action: str = "",
    *,
    ecriture: str = "",
    exige_abonnement: bool = False,
    reserve_aux_abonnes: bool = False,
    interdit_en_assistance: bool = False,
) -> Callable[..., Any]:
    """Résout le membre et son organisation depuis le jeton, puis vérifie le droit.

    La vue décorée reçoit `(request, membre, organisation, ...)`. Elle n'a aucun
    moyen d'accéder à une autre organisation : c'est ce qui rend le cloisonnement
    structurel plutôt que déclaratif.

    **`ecriture` existe parce que le droit était vérifié sans regarder la
    méthode HTTP.** Quatre vues servent GET *et* POST sous un seul décorateur :
    `marque`, `demandes`, `clients_finaux` et `pieces_jointes`. Elles ne
    pouvaient donc déclarer qu'un seul droit — et déclaraient le plus faible,
    c'est-à-dire aucun.

    Conséquence vérifiée : un compte « Lecture seule » pouvait réécrire la
    charte graphique de l'agence, qui part sur **chaque document livré** chez
    les clients de l'abonné. Il pouvait aussi ouvrir une demande commerciale et
    téléverser des fichiers.

    Le défaut n'était pas quatre oublis, c'était que le décorateur ne savait
    pas distinguer une lecture d'une écriture (règle 4). `test_droits_par_methode`
    verrouille désormais la propriété : aucune vue de l'espace n'accepte
    d'écriture sans droit d'écriture.

    **`exige_abonnement` protège la COMMANDE, pas la vue.**

    J'avais d'abord fermé l'espace entier : sans abonnement, toutes les pages
    répondaient 402 et l'interface les remplaçait par un écran de paiement. La
    cliente l'a corrigé le jour même, et elle a raison sur les deux points.

    D'abord parce que c'est faux du point de vue de qui a déjà payé : quelqu'un
    dont l'abonnement s'arrête doit continuer à voir les documents qu'il a
    commandés. Les lui cacher, c'est reprendre ce qui est livré.

    Ensuite parce que la barrière ne protégeait rien de plus que le solde. Ce
    qui coûte de l'argent à EVKHA, c'est **produire une étude** — et cela est
    déjà tenu par le portefeuille, sous verrou de ligne, avec une clé
    d'idempotence en base. Fermer la lecture ajoutait de la gêne sans ajouter de
    sûreté.

    Le défaut d'origine reste réel : le formulaire public délivrait une session
    immédiate, et rien ne distinguait « a payé » de « n'a pas payé ». La réponse
    juste n'était pas de fermer les yeux du client, c'était de fermer sa main.

    Le prédicat est `acces_ouvert` et non « abonnement actif », pour la même
    raison : un résilié qui a ACHETÉ des crédits doit pouvoir les dépenser.

    La déclaration reste **au point d'usage** : une liste centrale s'oublie au
    moment où l'on ajoute une route. `test_barriere_de_paiement` vérifie
    qu'exactement les vues qui engagent une production la portent.

    **`reserve_aux_abonnes` ferme ce qui n'a aucun sens sans formule.**

    Un acheteur à l'unité paie un livrable sur `evkha.fr` et n'a pas d'abonnement
    — il n'en a même pas la notion. Souscrire, changer de formule, arrêter,
    reprendre, acheter des crédits : cinq gestes qui supposent tous une formule,
    donc un tarif. Sans elle, il n'y a rien à appliquer, et en inventer un par
    défaut ferait payer à quelqu'un un prix que personne ne lui a annoncé.

    Le drapeau est porté par le DÉCORATEUR et non recopié dans cinq vues, pour
    la raison de toujours : un correctif qui énumère des cas est incomplet
    (règle 4). Et il vit ici, pas dans le menu de l'interface — masquer une
    entrée de navigation n'empêche personne de taper l'adresse. Un menu n'est
    pas un contrôle.

    **`interdit_en_assistance` interdit à EVKHA de dépenser l'argent d'autrui.**

    La console d'administration peut ouvrir une session sur l'espace d'un client
    pour voir son problème de près (`ouvrir_une_assistance`). Cette session est
    une vraie session : sans garde, elle pourrait ouvrir un paiement Stripe au
    nom de la personne, avec sa carte au bout. C'est la seule chose qu'un agent
    d'EVKHA ne doit jamais pouvoir faire, et la cliente l'a posée comme une
    limite, pas comme une préférence.

    La ligne de partage est **l'argent et les droits d'accès, pas l'écriture**.
    Assister sans pouvoir rien changer ne servirait à rien : relancer une
    génération, corriger une charte, dépenser des crédits DÉJÀ acquis restent
    possibles — ce sont des gestes de réparation, et les crédits sont déjà
    payés.

    Sont refusés :

    - **tout ce qui parle d'argent au prestataire de paiement** : souscrire,
      acheter une étude, acheter des crédits, acheter une étude de boutique,
      acheter une formation, reprendre un abonnement, changer de formule. Les deux dernières ne sont
      pas des achats et déplacent pourtant de l'argent — l'une rallume un
      prélèvement mensuel, l'autre en change le montant ;
    - **l'octroi et le retrait d'accès** : inviter, révoquer. L'assistance
      s'exécute sur le compte du propriétaire, donc avec `gerer_membres`. Une
      invitation créée depuis une session d'assistance SURVIT à sa fermeture,
      à l'expiration du jeton et à une rotation du jeton d'administration : ce
      serait le seul geste d'ici qui laisse une porte ouverte derrière lui.
      Un agent qui doit vraiment ajouter un collaborateur le fait depuis la
      console, sous la trace de la console.

    403 et non 402 : ce n'est pas un paiement à faire, c'est un geste que cette
    session n'aura jamais le droit de faire. L'interface doit dire « sortez de
    l'assistance », pas « payez ».

    `test_assistance_et_signalements` verrouille la propriété par la STRUCTURE
    et non par une liste : il instrumente le module de paiement et regarde
    quelles vues le touchent réellement. La première version cherchait la
    chaîne `paiement_stripe.` dans le source — elle ratait `acheter_un_produit`,
    qui importe `stripe_api` en local. Le contrôle se donnait raison tout seul
    (règle 1) et énumérait des cas (règle 4).
    """

    def decorateur(vue: Callable[..., HttpResponse]) -> Callable[..., HttpResponse]:
        @wraps(vue)
        def enveloppe(request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
            session = session_du_jeton(_jeton(request))
            if session is None:
                return _refus("Authentification requise.", "unauthorized", 401)
            compte = session.compte
            # Posé sur la requête pour que `moi` puisse le dire à l'interface,
            # qui doit afficher le bandeau d'assistance. C'est un fait de la
            # session, pas un droit : rien ne s'ouvre en le lisant.
            request.assistance = session.assistance  # type: ignore[attr-defined]

            if session.assistance and interdit_en_assistance:
                return _refus(
                    "Une session d'assistance ne peut engager aucune dépense "
                    "au nom du client. Quittez l'assistance pour agir depuis "
                    "votre propre compte.",
                    "assistance_sans_depense",
                    403,
                )

            membre = (
                MembreOrganisation.objects.select_related("organisation", "customer")
                .filter(customer=compte.customer, revoque_le__isnull=True)
                .first()
            )
            if membre is None:
                return _refus(
                    "Aucune organisation active pour ce compte.", "sans_organisation", 403
                )
            if session.assistance and not accord_assistance.est_accorde(
                membre.organisation
            ):
                # L'accord se juge à l'USAGE, pas seulement à l'ouverture : une
                # session ouverte avant le retrait, avant la mise en ligne de
                # l'accord, ou sur un compte passé depuis dans une autre
                # organisation, n'a plus de titre à être ici. Elle est fermée,
                # pas seulement refusée.
                session.revoque_le = timezone.now()
                session.save(update_fields=["revoque_le"])
                return _refus(
                    "Ce client n'a pas autorisé l'accès à son espace : la "
                    "session d'assistance est fermée.",
                    "accord_manquant",
                    403,
                )

            exige = action
            if request.method not in METHODES_SURES and ecriture:
                exige = ecriture
            if exige and not services.peut(membre, exige):
                return _refus(
                    f"Votre rôle ne permet pas l'action « {exige} ».", "interdit", 403
                )

            # 402 « Payment Required » et non 403 : le refus n'est pas un
            # manque de droit, c'est un abonnement à activer. L'interface
            # distingue les deux — un 403 la ferait écrire « votre rôle ne
            # permet pas », ce qui enverrait chercher un administrateur au lieu
            # du paiement.
            if exige_abonnement and not acces_ouvert(membre.organisation):
                return _refus(
                    "Votre abonnement n'est pas actif. Activez-le pour "
                    "commander un document.",
                    "souscription_requise",
                    402,
                )

            # 409 et non 403 : ce n'est ni un droit manquant ni un paiement à
            # faire, c'est un geste qui n'existe pas pour ce compte. Le message
            # ne propose donc pas de souscrire — il dit où racheter une étude.
            if (
                reserve_aux_abonnes
                and membre.organisation.type_de_compte == TypeDeCompte.A_L_UNITE
            ):
                return _refus(
                    "Votre compte fonctionne à l'étude, sans abonnement. Pour "
                    "une nouvelle étude, repassez par la page de commande.",
                    "compte_a_l_unite",
                    409,
                )
            return vue(request, membre, membre.organisation, *args, **kwargs)

        enveloppe.action_lecture = action  # type: ignore[attr-defined]
        enveloppe.action_ecriture = ecriture  # type: ignore[attr-defined]
        enveloppe.exige_abonnement = exige_abonnement  # type: ignore[attr-defined]
        enveloppe.reserve_aux_abonnes = reserve_aux_abonnes  # type: ignore[attr-defined]
        enveloppe.interdit_en_assistance = interdit_en_assistance  # type: ignore[attr-defined]
        return enveloppe

    return decorateur


def _corps(request: HttpRequest) -> dict[str, Any]:
    """Charge JSON de la requête, ou dictionnaire vide si elle est illisible.

    `UnicodeDecodeError` est attrapée au même titre que `JSONDecodeError` : un
    corps envoyé dans un encodage autre qu'UTF-8 la lève, et elle remontait en
    erreur 500. Un client mal configuré doit recevoir un refus explicite, pas
    une page d'erreur serveur — constaté en envoyant un questionnaire accentué
    depuis un terminal Windows.

    `RecursionError` aussi (audit du 20/11/2026) : un corps imbriqué à l'excès
    (`[[[[…`) la lève dans l'analyseur, et elle n'est PAS une `ValueError` —
    elle remontait en erreur 500 sur toute route de l'espace. `ValueError`
    couvre les deux erreurs déjà attrapées.
    """
    try:
        charge = json.loads(request.body or b"{}")
    except (ValueError, RecursionError):
        return {}
    return charge if isinstance(charge, dict) else {}


# ── Session ──────────────────────────────────────────────────────────────────

#: Échecs tolérés sur un même compte depuis une même adresse, par quart d'heure.
#:
#: Assez haut pour que quelqu'un cherche son mot de passe sans être arrêté —
#: c'est le cas légitime, et il est fréquent. Trop bas pour qu'un dictionnaire
#: serve à quoi que ce soit : 10 essais par quart d'heure, c'est 960 par jour,
#: là où une attaque en réclame des millions.
CONNEXIONS_PAR_COMPTE = limitation.Plafond("connexion-compte", maximum=10, fenetre_s=900)

#: Échecs tolérés depuis une même adresse, tous comptes confondus.
#:
#: Vise le balayage : un mot de passe courant essayé sur beaucoup d'adresses
#: e-mail. Le plafond par compte ne le voit pas, chaque compte n'étant essayé
#: qu'une seule fois. La marge tient compte des bureaux partageant une sortie
#: unique, où plusieurs personnes se trompent le même matin.
CONNEXIONS_PAR_ADRESSE = limitation.Plafond(
    "connexion-adresse", maximum=30, fenetre_s=900
)


@csrf_exempt
@require_http_methods(["POST"])
def connexion(request: HttpRequest) -> HttpResponse:
    """Ouvre une session et renvoie le jeton. Le jeton n'est lisible qu'ici.

    Cette vue n'avait **aucun plafond de tentatives** : un mot de passe pouvait
    être essayé aussi vite que le réseau le permettait. L'inscription publique
    en avait un depuis le début ; la porte réellement intéressante pour un
    attaquant, elle, était grande ouverte.

    Deux plafonds, et le second n'est pas redondant :

    - par **compte et adresse**, contre l'essai méthodique d'un mot de passe ;
    - par **adresse seule**, contre le balayage d'un même mot de passe sur
      quantité d'adresses e-mail, que le premier plafond ne verrait jamais
      puisque chaque compte n'est essayé qu'une fois.

    Le premier est volontairement lié à l'adresse d'origine et pas au seul
    e-mail : un plafond par e-mail permettrait à n'importe qui de bloquer le
    compte d'autrui en se trompant exprès. La protection deviendrait l'attaque.

    Un succès efface le compteur : quelqu'un qui cherche son mot de passe, le
    trouve, puis revient le lendemain ne doit pas payer ses hésitations de la
    veille.
    """
    charge = _corps(request)
    email = str(charge.get("email", "")).strip().lower()
    adresse = limitation.adresse_client(request)
    par_compte = f"{email}|{adresse}"

    if limitation.depasse(CONNEXIONS_PAR_COMPTE, par_compte) or limitation.depasse(
        CONNEXIONS_PAR_ADRESSE, adresse
    ):
        # Réponse identique que le compte existe ou non : sinon ce refus
        # deviendrait un moyen de savoir quelles adresses sont enregistrées.
        return _refus(
            "Trop de tentatives de connexion. Réessayez dans un quart d'heure, "
            "ou écrivez-nous à contact@evkha.fr.",
            "trop_de_tentatives",
            429,
        )

    try:
        jeton, objet = ouvrir_session(email, str(charge.get("mot_de_passe", "")))
    except AuthentificationRefuseeError as refus:
        limitation.enregistrer(CONNEXIONS_PAR_COMPTE, par_compte)
        limitation.enregistrer(CONNEXIONS_PAR_ADRESSE, adresse)
        return _refus(str(refus), "identifiants_invalides", 401)

    limitation.oublier(CONNEXIONS_PAR_COMPTE, par_compte)
    return JsonResponse({"jeton": jeton, "expire_le": objet.expire_le.isoformat()})


@csrf_exempt
@require_http_methods(["POST"])
def deconnexion(request: HttpRequest) -> HttpResponse:
    """Révoque le jeton courant. Renvoie 204 même si le jeton était déjà mort.

    Une déconnexion doit toujours réussir du point de vue de l'appelant :
    signaler « ce jeton n'existait pas » n'aiderait personne et renseignerait
    un attaquant.
    """
    fermer_session(_jeton(request))
    return HttpResponse(status=204)


@csrf_exempt
@require_http_methods(["POST"])
@espace()
def changer_mot_de_passe(
    request: HttpRequest, membre: MembreOrganisation, organisation: Organisation
) -> HttpResponse:
    """Change son mot de passe et **ferme toutes les sessions**, y compris celle-ci.

    Aucune route de ce genre n'existait : `set_password` n'apparaissait qu'une
    fois dans tout le dépôt, à la création du compte. Un abonné dont le mot de
    passe fuit ne pouvait rien faire pendant les quatorze jours de validité de
    ses jetons.

    Le mot de passe ACTUEL est exigé. Sans lui, un jeton volé — la situation
    même dont on cherche à sortir — suffirait à changer le mot de passe et à
    verrouiller le titulaire hors de son propre compte.

    Toutes les sessions tombent, celle qui vient de faire la demande comprise :
    c'est ce qu'on veut, puisqu'on ne sait pas laquelle est l'intruse. Un jeton
    neuf est rendu pour que la personne ne soit pas déconnectée de l'écran où
    elle se trouve.
    """
    charge = _corps(request)
    compte = compte_du_jeton(_jeton(request))
    if compte is None:  # pragma: no cover — le decorateur l'a deja verifie
        return _refus("Authentification requise.", "unauthorized", 401)

    if not compte.user.check_password(str(charge.get("mot_de_passe_actuel", ""))):
        return _refus(
            "Le mot de passe actuel est incorrect.", "mot_de_passe_actuel", 403
        )

    try:
        fermees = identifiants.definir_mot_de_passe(
            compte, str(charge.get("nouveau_mot_de_passe", ""))
        )
    except identifiants.MotDePasseRefuseError as refus:
        return _refus(str(refus), "mot_de_passe_faible", 400)

    return JsonResponse({
        "sessions_fermees": fermees,
        "jeton": authentification_ouvrir(compte),
    })


def authentification_ouvrir(compte: Any) -> str:
    """Délivre un jeton neuf après un changement de mot de passe réussi.

    Nommé à part pour que l'import paresseux reste lisible : le module
    d'authentification importe déjà celui-ci.
    """
    from .authentification import ouvrir_session_sans_mot_de_passe  # noqa: PLC0415

    return str(ouvrir_session_sans_mot_de_passe(compte))


# ── Compte et organisation ───────────────────────────────────────────────────


@require_http_methods(["GET"])
@espace()
def moi(
    request: HttpRequest, membre: MembreOrganisation, organisation: Organisation
) -> HttpResponse:
    """Tout ce dont l'interface a besoin au chargement : identité, rôle, solde, formule."""
    abonnement = abonnement_actif(organisation)
    # Formule choisie sur la page partenaires, pas encore payee. Sans elle,
    # quelqu'un qui vient de s'inscrire lit « Contactez EVKHA pour souscrire » —
    # exactement ce qu'il vient de faire — et croit son inscription perdue
    # (regle 1 : le systeme sait, il doit le dire).
    #
    # C'etait une `DemandeCommerciale` ouverte a l'inscription. Elle atterrissait
    # dans la file « A traiter » de l'administration alors qu'elle n'attendait
    # rien de personne : depuis Stripe, le visiteur paie lui-meme.
    pressentie = organisation.formule_pressentie
    disponible = credits.solde(organisation)
    return JsonResponse({
        # LA décision de la garde, telle quelle. L'interface ne la rejoue pas :
        # elle en déduirait « pas d'abonnement, donc payer », ce qui afficherait
        # un mur de paiement à un résilié qui a encore des crédits ACHETÉS — et
        # que le serveur, lui, laisse entrer. Deux réponses à la même question
        # finissent toujours par diverger (règle 5) ; celle-ci décide de ce que
        # le client voit, donc elle vient d'un seul endroit.
        "acces_ouvert": acces_ouvert(organisation),
        # Vrai quand EVKHA est entrée pour porter secours, et non la personne
        # elle-même. L'interface s'en sert pour poser un bandeau qu'on ne peut
        # pas manquer : un agent qui oublie où il est finit par écrire à la
        # place du client. Ce n'est PAS ce qui protège — le serveur refuse déjà
        # les dépenses (`espace(interdit_en_assistance=True)`).
        "assistance": bool(getattr(request, "assistance", False)),
        "utilisateur": {
            "email": membre.customer.email,
            "prenom": membre.customer.first_name,
            "nom": membre.customer.last_name,
            "role": membre.role,
            "droits": sorted(services.DROITS.get(str(membre.role), frozenset())),
        },
        "organisation": {
            "id": str(organisation.id),
            "raison_sociale": organisation.raison_sociale,
            "statut": organisation.statut,
            "marque_blanche": organisation.marque_blanche,
            "marque_par_fiche_client": organisation.marque_par_fiche_client,
            "validation_socle_par_client": organisation.validation_socle_par_client,
            # Abonné ou acheteur à l'unité. L'interface s'en sert pour ne pas
            # proposer un abonnement à qui n'en a pas — mais c'est le
            # décorateur `espace(reserve_aux_abonnes=True)` qui REFUSE. Ce
            # champ ne fait qu'éviter d'afficher une porte qui se ferme.
            "type_de_compte": organisation.type_de_compte,
            # L'accord d'accès pour l'assistance : donné, quand — et par qui,
            # pour ceux qui gèrent les accès seulement.
            "acces_assistance": accord_assistance.en_dict(
                organisation, avec_auteur=services.peut(membre, "gerer_membres"),
            ),
        },
        "credits": {
            "solde": disponible,
            "seuil_alerte": organisation.seuil_alerte_credits,
            "alerte": disponible <= organisation.seuil_alerte_credits,
        },
        "abonnement": None if abonnement is None else {
            "formule": abonnement.formule.libelle,
            "code": abonnement.formule.code,
            "credits_par_echeance": abonnement.formule.credits_par_echeance,
            "prix_mensuel_cents": abonnement.formule.prix_mensuel_cents,
            "devise": abonnement.formule.devise,
            "debut_le": abonnement.debut_le.isoformat(),
            "derniere_periode_dotee": abonnement.derniere_periode_dotee,
            # L'abonnement se reconduit-il ? Et jusqu'à quand est-il payé ?
            # Sans ces deux-là, l'interface ne peut ni proposer d'arrêter, ni
            # dire à quelqu'un qui vient d'arrêter jusqu'à quand il garde son
            # accès — elle écrirait « actif » à quelqu'un qui a résilié.
            "renouvellement_actif": abonnement.renouvellement_actif,
            "fin_de_periode_le": (
                abonnement.fin_de_periode_le.isoformat()
                if abonnement.fin_de_periode_le
                else ""
            ),
            # Un abonnement ouvert à la main n'a pas de prélèvement derrière
            # lui : les boutons d'arrêt et de changement n'ont rien à piloter.
            "pilote_par_carte": bool(str(abonnement.reference_paiement or "").strip()),
            # Tarif du credit supplementaire, pour que l'espace puisse le
            # proposer a l'achat. Il vient de la FORMULE : le recopier dans
            # le React en ferait une seconde verite, et la page publique
            # finirait par annoncer un prix que la caisse ne pratique pas.
            "prix_credit_supplementaire_cents": (
                abonnement.formule.prix_credit_supplementaire_cents
            ),
            # La regle de report N'ETAIT PAS exposee, et l'interface ecrivait
            # « Aucun » en dur : elle affirmait donc au client ce qu'il advient
            # de ses credits sans jamais l'avoir lu. Une formule a report
            # plafonne aurait affiche le contraire de la verite.
            "report_credits": abonnement.formule.report_credits,
            "plafond_report": abonnement.formule.plafond_report,
        },
        "souscription_en_attente": None if pressentie is None else {
            "formule": pressentie.libelle,
            "code": pressentie.code,
            # La date de creation de l'organisation : c'est le moment ou la
            # formule a ete choisie, l'inscription et le choix etant le meme
            # geste sur la page partenaires.
            "demandee_le": organisation.created_at.isoformat(),
        },
    })


# ── Crédits ──────────────────────────────────────────────────────────────────


#: Profondeur de l'historique de consommation, en mois. Douze : c'est la durée
#: sur laquelle un abonné juge si sa formule est la bonne. Au-delà, la courbe
#: écrase les mois récents, qui sont ceux qui décident.
MOIS_HISTORIQUE = 12


@require_http_methods(["GET"])
@espace("consulter_livrables")
def consommation(
    request: HttpRequest, membre: MembreOrganisation, organisation: Organisation
) -> HttpResponse:
    """Crédits reçus et consommés, mois par mois.

    C'est la question que se pose un abonné : **ma formule est-elle la bonne ?**
    Le journal ligne à ligne y répond mal — il faut additionner de tête, sur
    des dizaines de lignes.

    L'agrégation se fait ICI, jamais dans l'interface. Deux additions du même
    journal finiraient par ne pas dire la même chose, et c'est déjà la raison
    pour laquelle le solde est recalculé côté serveur (règle 5).

    Les natures viennent de `credits.ENTREES` / `credits.SORTIES` : réécrire la
    liste ici la ferait diverger de celle qui calcule le solde, et le graphique
    contredirait le compteur affiché juste à côté.
    """
    from django.db.models.functions import TruncMonth  # noqa: PLC0415

    # `localtime` et non `now` : `TruncMonth` groupe dans le fuseau du projet
    # (Europe/Paris), pas en UTC. Un mouvement du 31 juillet a 22 h 33 UTC tombe
    # le 1er aout a Paris. Batir le calendrier en UTC et grouper en local, c'est
    # mesurer les deux cotes differemment — le defaut de la regle 2 : les
    # colonnes du graphique se decalent d'un mois pendant les deux dernieres
    # heures de chaque mois, et personne ne le voit.
    maintenant = timezone.localtime()
    debut = (maintenant - timedelta(days=31 * MOIS_HISTORIQUE)).replace(
        day=1, hour=0, minute=0, second=0, microsecond=0
    )
    lignes = (
        credits.portefeuille_de(organisation)
        .mouvements.filter(created_at__gte=debut)
        .annotate(mois=TruncMonth("created_at"))
        .values("mois", "type")
        .annotate(total=Sum("quantite"))
    )

    # SIGNES DU JOURNAL — ils ne sont pas uniformes, et s'y tromper inverse le
    # graphique :
    #
    # - une ENTREE est stockee POSITIVE (dotation, achat, geste) ;
    # - un DEBIT et une EXPIRATION sont stockes NEGATIFS — c'est ce qui permet
    #   au solde d'etre une simple somme du journal ;
    # - un REMBOURSEMENT est stocke POSITIF tout en figurant dans les SORTIES :
    #   il REND des credits.
    #
    # La consommation affichee est donc « ce qui est sorti, moins ce qui a ete
    # rendu ». Compter le remboursement comme une sortie accuserait le client
    # de ce qu'on vient justement de lui rembourser.
    # UN CREDIT EXPIRE N'A PAS ETE CONSOMME — il a ete PERDU.
    #
    # Les deux etaient additionnes sous « consommes », parce que tous deux
    # figurent dans `credits.SORTIES` et sont negatifs au journal. Consequence
    # mesuree le 06/08/2026 sur un compte reel : « 40 consommes » affiche en
    # face de « 22 documents produits ». Le client lisait qu'il avait utilise
    # presque deux fois ce qu'il avait recu.
    #
    # Et le defaut ne s'arretait pas a l'affichage : `_rythme` somme cette
    # colonne pour projeter une date d'epuisement. Elle annoncait donc
    # « 23 credits/mois » et « epuisement le 19 aout » a quelqu'un qui en
    # consomme reellement bien moins — une alarme fondee sur des credits que le
    # client n'a PAS utilises. Or l'expiration est la consequence d'une
    # non-consommation : la compter comme de la consommation predit d'autant
    # plus de depenses qu'on depense moins.
    #
    # Les deux chiffres restent rendus, separement. Celui des expirations n'est
    # pas cache : il est le vrai argument d'un changement de formule, et le
    # taire reviendrait a masquer au client ce qu'il perd (regle 1).
    par_mois: dict[str, dict[str, int]] = {}
    for ligne in lignes:
        cle = ligne["mois"].strftime("%Y-%m")
        seau = par_mois.setdefault(
            cle, {"recus": 0, "consommes": 0, "expires": 0}
        )
        quantite = int(ligne["total"] or 0)
        if ligne["type"] in credits.ENTREES:
            seau["recus"] += quantite
        elif ligne["type"] == TypeMouvement.REMBOURSEMENT:
            # Positif au journal, et il REND un credit : il reduit la
            # consommation nette du mois.
            seau["consommes"] -= quantite
        elif ligne["type"] == TypeMouvement.EXPIRATION:
            # Deja negatif au journal : on le repasse en positif pour l'axe.
            seau["expires"] -= quantite
        elif ligne["type"] in credits.SORTIES:
            seau["consommes"] -= quantite

    # Les mois SANS mouvement doivent apparaitre a zero : un graphique qui les
    # saute laisse croire a une consommation continue alors qu'il y a eu des
    # mois blancs.
    # On recule de mois CALENDAIRES, jamais par pas de trente jours : un pas
    # fixe retombe deux fois dans le meme mois et en saute d'autres, si bien
    # qu'on n'obtient ni douze entrees ni douze mois distincts.
    mois: list[dict[str, str | int]] = []
    total_recu = 0
    total_consomme = 0
    total_expire = 0
    annee, numero = maintenant.year, maintenant.month
    calendrier: list[tuple[int, int]] = []
    for _ in range(MOIS_HISTORIQUE):
        calendrier.append((annee, numero))
        numero -= 1
        if numero == 0:
            annee, numero = annee - 1, 12
    for annee_mois, numero_mois in reversed(calendrier):
        cle = f"{annee_mois:04d}-{numero_mois:02d}"
        seau = par_mois.get(cle, {"recus": 0, "consommes": 0, "expires": 0})
        total_recu += seau["recus"]
        total_consomme += seau["consommes"]
        total_expire += seau["expires"]
        mois.append({
            "mois": cle,
            "libelle": _MOIS_COURTS[numero_mois - 1],
            "recus": seau["recus"],
            "consommes": seau["consommes"],
            "expires": seau["expires"],
        })

    return JsonResponse({
        "mois": mois,
        "total_consomme": total_consomme,
        # Rendu meme a zero : l'interface doit pouvoir dire « rien de perdu »,
        # ce qui n'est pas la meme chose que ne rien dire.
        "total_expire": total_expire,
        "total_recu": total_recu,
        "rythme": _rythme(organisation, mois, maintenant),
    })


def _rythme(
    organisation: Organisation,
    mois: list[dict[str, str | int]],
    maintenant: Any,
) -> dict[str, Any]:
    """Rythme de consommation et date d'épuisement — ou le refus de les donner.

    C'est la question qu'un abonné se pose vraiment : « ma formule tient-elle ? ».
    Le journal ligne à ligne n'y répond pas, et le graphique demande de faire la
    moyenne de tête.

    **Deux pièges, et ils donnent tous les deux un chiffre faux plutôt qu'une
    absence de chiffre** — c'est-à-dire le pire des cas (règles 1 et 2) :

    1. *Diviser par douze.* Un compte ouvert il y a deux mois qui a consommé
       6 crédits ne consomme pas 0,5 crédit par mois : il en consomme 3. La
       moyenne ne porte donc que sur les mois réellement écoulés depuis le
       premier mouvement.

    2. *Compter le mois en cours.* Le 3 du mois, la consommation partielle
       tirerait la moyenne vers le bas et promettrait une autonomie qui
       n'existe pas. Le mois courant est exclu du calcul.

    3. *Compter les crédits EXPIRÉS comme de la consommation.* C'était le cas :
       `consommes` additionnait débits et expirations. Un compte qui laissait
       expirer huit crédits par mois se voyait donc annoncer un rythme de huit
       crédits par mois et une date d'épuisement imminente — alors qu'il ne
       consommait presque rien. Le piège est retors parce qu'il s'inverse :
       moins on consomme, plus il expire, donc plus la projection annonce une
       consommation forte. Seuls les débits comptent désormais.

    Quand l'historique ne permet pas de conclure, on ne conclut pas : `motif`
    dit pourquoi, et l'interface affiche cette raison au lieu d'une date
    inventée.
    """
    solde = credits.solde(organisation)
    courant = f"{maintenant.year:04d}-{maintenant.month:02d}"

    premier = (
        credits.portefeuille_de(organisation)
        .mouvements.order_by("created_at")
        .values_list("created_at", flat=True)
        .first()
    )
    if premier is None:
        return _sans_rythme(solde, "aucun_mouvement")

    debut_local = timezone.localtime(premier)
    depuis = f"{debut_local.year:04d}-{debut_local.month:02d}"

    # Mois révolus : après l'ouverture du compte, et avant le mois en cours.
    revolus = [
        ligne
        for ligne in mois
        if depuis <= str(ligne["mois"]) < courant
    ]
    if not revolus:
        # Compte ouvert ce mois-ci : rien n'est encore mesurable. Le dire vaut
        # mieux qu'extrapoler quelques jours sur un an.
        return _sans_rythme(solde, "pas_assez_d_historique")

    consomme = sum(int(ligne["consommes"]) for ligne in revolus)
    mensuel = consomme / len(revolus)
    if mensuel <= 0:
        return _sans_rythme(solde, "aucune_consommation", mois_observes=len(revolus))

    mois_restants = solde / mensuel
    jours_restants = int(mois_restants * 30.44)  # durée moyenne d'un mois
    return {
        "mensuel": round(mensuel, 1),
        "mois_observes": len(revolus),
        "solde": solde,
        "jours_restants": jours_restants,
        "epuisement_le": (maintenant + timedelta(days=jours_restants)).date().isoformat(),
        "motif": "",
    }


def _sans_rythme(solde: int, motif: str, *, mois_observes: int = 0) -> dict[str, Any]:
    """Forme unique du refus : l'interface n'a qu'un seul cas à traiter."""
    return {
        "mensuel": 0.0,
        "mois_observes": mois_observes,
        "solde": solde,
        "jours_restants": None,
        "epuisement_le": None,
        "motif": motif,
    }


#: Libellés courts, pour un axe qui doit tenir en largeur.
_MOIS_COURTS = (
    "janv.", "févr.", "mars", "avr.", "mai", "juin",
    "juil.", "août", "sept.", "oct.", "nov.", "déc.",
)


@require_http_methods(["GET"])
@espace("consulter_livrables")
def journal_credits(
    request: HttpRequest, membre: MembreOrganisation, organisation: Organisation
) -> HttpResponse:
    """Consommation ligne par ligne (§9.6). Le solde courant accompagne le journal.

    Le solde est recalculé ici plutôt que déduit côté interface : deux additions
    du même journal finiraient par ne pas dire la même chose (règle 5).
    """
    limite = min(int(request.GET.get("limite", 100) or 100), 500)
    mouvements = (
        credits.portefeuille_de(organisation)
        .mouvements.all()
        .order_by("-created_at")[:limite]
    )
    return JsonResponse({
        "solde": credits.solde(organisation),
        "mouvements": [
            {
                "id": str(m.id),
                "date": m.created_at.isoformat(),
                "type": m.type,
                "quantite": m.quantite,
                "motif": m.motif,
                "reference": _reference_lisible(m),
                "auteur": m.auteur,
            }
            for m in mouvements
        ],
    })


#: Les mouvements dont la référence désigne un DOSSIER de l'abonnée.
_MOUVEMENTS_D_UN_DOSSIER = (TypeMouvement.DEBIT, TypeMouvement.REMBOURSEMENT)


def _reference_lisible(mouvement: MouvementCredit) -> str:
    """La référence d'un mouvement, telle qu'un membre a le droit de la lire.

    Pour une entrée d'argent — achat, dotation — la référence est l'identifiant
    que le prestataire de paiement donne à l'opération. Elle servait de clé au
    retour de paiement : avant l'audit du 19/11/2026, la rejouer rendait une
    session sur le compte de l'acheteuse, et ce journal la remettait à tout
    membre autorisé à consulter. Le retour de paiement ne s'ouvre plus ainsi,
    mais un identifiant qui a valu clé n'a rien à faire dans une réponse que
    personne ne lit : l'écran ne l'affiche pas.

    Un débit et son remboursement gardent la leur : c'est le dossier concerné.
    """
    return mouvement.reference if mouvement.type in _MOUVEMENTS_D_UN_DOSSIER else ""


# ── Clients finaux ───────────────────────────────────────────────────────────


#: Les deux catégories de fichier qu'une adresse de logo a le droit de désigner.
CATEGORIES_DE_LOGO = (CategorieFichier.LOGO, CategorieFichier.LOGO_CLIENT)


def _logo_depose_ici(organisation_id: Any, reference: str) -> bool:
    """Vrai si la référence désigne un logo que CETTE organisation a déposé."""
    return PieceJointe.objects.filter(
        organisation_id=organisation_id,
        categorie__in=CATEGORIES_DE_LOGO,
        fichier=_nom_du_fichier(reference),
    ).exists()


def _refus_de_logo(
    organisation: Organisation, valeur: str, actuelle: str, libelle: str
) -> JsonResponse | None:
    """Une adresse de logo ÉCRITE par l'abonnée : externe, ou un logo déposé ici.

    Audit du 19/11/2026. `logo_url` figure dans les champs qu'une charge JSON
    peut écrire — sur « Ma marque » comme sur la fiche d'un client — et rien ne
    regardait sa valeur. Or l'aperçu de la fiche SIGNE le chemin qu'elle porte :
    écrire `/media/livrables/<identifiant d'un dossier>.docx` dans ce champ,
    puis relire la fiche, rendait un lien signé vers ce livrable — quel qu'en
    soit le propriétaire. Le chemin d'un fichier n'est pas un secret (il figure
    dans chaque lien envoyé par courriel) ; c'est la signature qui garde
    l'accès, et l'API la donnait à qui la demandait.

    Le champ ne s'écrit normalement pas à la main : les deux écrans déposent un
    fichier, et c'est le dépôt qui pose l'adresse. Une valeur inchangée passe —
    renvoyer la fiche telle qu'on l'a lue n'est pas une écriture.
    """
    if not valeur or valeur == actuelle:
        return None
    if valeur.startswith(("http://", "https://")):
        return None
    if _logo_depose_ici(organisation.id, valeur):
        return None
    return _refus(
        f"{libelle} : déposez le fichier du logo, ou donnez une adresse complète "
        "commençant par https://.",
        "logo_invalide",
        400,
    )


def _apercu_du_logo(client: ClientFinal) -> str:
    """Le lien d'aperçu du logo d'une fiche — signé seulement s'il est à elle.

    La garde est ICI aussi, pas seulement à l'écriture : une signature se
    décide au moment où on la donne, sur ce que la base contient ce jour-là —
    y compris une valeur écrite avant que l'écriture soit gardée.
    """
    logo_url = client.logo_url
    if not logo_url:
        return ""
    if logo_url.startswith(("http://", "https://")):
        return logo_url
    if not _logo_depose_ici(client.organisation_id, logo_url):
        return ""
    from evkha import signatures  # noqa: PLC0415 — évite un cycle à l'import

    return signatures.lien_absolu(_nom_du_fichier(logo_url))


def _client_final_en_dict(client: ClientFinal) -> dict[str, Any]:
    return {
        "id": str(client.id),
        "raison_sociale": client.raison_sociale,
        "secteur": client.secteur,
        "pays": client.pays,
        "region": client.region,
        "ville": client.ville,
        "contact_email": client.contact_email,
        "logo_url": client.logo_url,
        # Lien signé et ABSOLU pour l'aperçu : un `/media/…` relatif rend la
        # page d'accueil du front, jamais l'image.
        "logo_apercu": _apercu_du_logo(client),
        "couleur_principale": client.couleur_principale,
        "couleur_secondaire": client.couleur_secondaire,
        "couleur_fond": client.couleur_fond,
        "archive": client.archive,
    }


#: Ce qu'une abonnée peut corriger sur la fiche d'un client. Liste fermée, comme
#: `CHAMPS_MARQUE` : une charge JSON ne réécrit pas `organisation`.
CHAMPS_CLIENT = ("raison_sociale", "secteur", "pays", "region", "ville", "contact_email")


def _texte_de_la_charge(
    charge: dict[str, Any], champ: str, modele: Any, libelle: str
) -> tuple[str, JsonResponse | None]:
    """La valeur d'un champ texte, ou le refus qui dit pourquoi.

    Même défaut que celui que `_refus_de_marque` a corrigé le 29/09/2026 : une
    valeur plus longue que sa colonne passait sous SQLite et tombait en 500
    sous PostgreSQL. Et `null` devenait le texte « None ».
    """
    brut = charge.get(champ)
    if brut is None:
        return "", None
    if not isinstance(brut, str):
        return "", _refus(f"{libelle} : un texte est attendu.", "type_invalide", 400)
    valeur = _texte_propre(brut)
    longueur_max = modele._meta.get_field(champ).max_length
    if longueur_max is not None and len(valeur) > longueur_max:
        return "", _refus(
            f"{libelle} : {longueur_max} caractères au plus "
            f"(votre texte en compte {len(valeur)}).",
            "trop_long",
            400,
        )
    if champ == "contact_email" and valeur:
        try:
            validate_email(valeur)
        except ValidationError:
            return "", _refus(f"{libelle} : adresse invalide.", "email_invalide", 400)
    return valeur, None


LIBELLES_CLIENT = {
    "raison_sociale": "Nom du client",
    "secteur": "Secteur d'activité",
    "pays": "Pays",
    "region": "Région",
    "ville": "Ville ou zone",
    "contact_email": "Adresse e-mail du contact",
    "logo_url": "Adresse du logo",
    "couleur_principale": "Couleur principale",
    "couleur_secondaire": "Couleur secondaire",
    "couleur_fond": "Couleur de fond",
}

#: La charte du client, posée à la création de sa fiche : elle habillera ses
#: documents. Bornée comme le reste — une couleur tient en 7 caractères.
CHAMPS_CHARTE_CLIENT = ("logo_url", "couleur_principale", "couleur_secondaire", "couleur_fond")


def _projet_en_dict(projet: Projet, nb_dossiers: int) -> dict[str, Any]:
    return {
        "id": str(projet.id),
        "nom": projet.nom,
        "archive": projet.archive,
        "nb_dossiers": nb_dossiers,
        "cree_le": projet.created_at.isoformat(),
    }


@csrf_exempt
@require_http_methods(["GET", "POST"])
@espace("consulter_livrables", ecriture="gerer_clients_finaux")
def clients_finaux(
    request: HttpRequest, membre: MembreOrganisation, organisation: Organisation
) -> HttpResponse:
    if request.method == "GET":
        requete = projets.clients_avec_comptes(
            organisation, archives=request.GET.get("archives") == "1"
        )
        return JsonResponse({
            "clients": [
                {
                    **_client_final_en_dict(c),
                    "nb_projets": c.nb_projets,
                    "nb_dossiers": c.nb_dossiers,
                }
                for c in requete
            ]
        })

    charge = _corps(request)
    if not isinstance(charge, dict):
        return _refus("Corps de requête invalide.", "corps_invalide", 400)
    # La CRÉATION passe par la même garde que la correction de fiche. Elle ne
    # le faisait pas : le 04/11/2026, « Ajouter un client » rendait deux fois
    # « Erreur 500 » en production — une valeur plus longue que sa colonne
    # passe sous SQLite et tombe sous PostgreSQL.
    valeurs: dict[str, str] = {}
    for champ in (*CHAMPS_CLIENT, *CHAMPS_CHARTE_CLIENT):
        valeur, refus = _texte_de_la_charge(
            charge, champ, ClientFinal, LIBELLES_CLIENT.get(champ, champ)
        )
        if refus is not None:
            return refus
        valeurs[champ] = valeur
    refus = _refus_de_logo(organisation, valeurs["logo_url"], "", LIBELLES_CLIENT["logo_url"])
    if refus is not None:
        return refus
    # Les couleurs se saisissent désormais dès « Ajouter un client » (30/11/2026) :
    # même contrôle qu'à la correction de la fiche — un hexadécimal que le
    # rendu sait lire, ou rien.
    for couleur in COULEURS_CLIENT:
        valeurs[couleur], refus = _couleur_de_la_charge(charge, couleur)
        if refus is not None:
            return refus
    if not valeurs["raison_sociale"]:
        return _refus("Le nom du client est obligatoire.", "champ_manquant", 400)
    raison_sociale = valeurs["raison_sociale"]
    if organisation.clients_finaux.filter(raison_sociale=raison_sociale).exists():
        return _refus(
            f"Une fiche « {raison_sociale} » existe déjà.", "doublon", 409
        )

    from django.db import IntegrityError, transaction  # noqa: PLC0415

    try:
        with transaction.atomic():
            client = ClientFinal.objects.create(organisation=organisation, **valeurs)
    except IntegrityError:
        # Deux clics rapprochés : le second trouve la fiche créée par le premier.
        return _refus(f"Une fiche « {raison_sociale} » existe déjà.", "doublon", 409)
    return JsonResponse(_client_final_en_dict(client), status=201)


COULEURS_CLIENT = ("couleur_principale", "couleur_secondaire", "couleur_fond")


def _couleur_de_la_charge(
    charge: dict[str, Any], champ: str
) -> tuple[str, JsonResponse | None]:
    """Une couleur de la charte du client : vide, ou un hexadécimal que le rendu sait lire."""
    brut = charge.get(champ)
    if brut is None or brut == "":
        return "", None
    if not isinstance(brut, str) or not est_une_couleur(brut):
        return "", _refus(
            f"{LIBELLES_CLIENT[champ]} : une couleur s'écrit comme #1B3A8C.",
            "couleur_invalide",
            400,
        )
    return normaliser_couleur(brut), None


@csrf_exempt
@require_http_methods(["POST"])
@espace("gerer_clients_finaux")
def logo_client(
    request: HttpRequest,
    membre: MembreOrganisation,
    organisation: Organisation,
    client_id: str,
) -> HttpResponse:
    """Dépose (ou retire, sans fichier et avec `retirer=1`) le logo d'un client.

    Stratégie `d319a9e5` (13/11/2026) : la fiche client ne portait ni logo ni
    couleurs, et le document prenait ceux de « Ma marque » — la charte d'un
    autre client. Le logo vit sur la fiche ; un nouveau remplace l'ancien.
    """
    client = projets.par_identifiant(ClientFinal, client_id, organisation=organisation)
    if client is None:
        return _refus("Fiche introuvable.", "introuvable", 404)

    anciens = organisation.pieces_jointes.filter(
        categorie=CategorieFichier.LOGO_CLIENT, fichier=_nom_du_fichier(client.logo_url)
    ) if client.logo_url else organisation.pieces_jointes.none()

    envoye = request.FILES.get("fichier")
    if envoye is None:
        if request.POST.get("retirer") != "1":
            return _refus("Aucun fichier reçu.", "fichier_manquant", 400)
        anciens.delete()
        client.logo_url = ""
        client.save(update_fields=["logo_url", "updated_at"])
        return JsonResponse(_client_final_en_dict(client))

    contenu = envoye.read()
    nom_envoye = envoye.name or "logo"
    try:
        format_trouve = fichiers.valider_logo(contenu, nom_envoye)
    except fichiers.FichierRefuseError as refus:
        return _refus(str(refus), "fichier_refuse", 400)
    nom = fichiers.nom_sur(nom_envoye, format_trouve)
    piece = PieceJointe(
        organisation=organisation,
        categorie=CategorieFichier.LOGO_CLIENT,
        nom_original=nom,
        type_mime=format_trouve.type_mime,
        taille_octets=len(contenu),
        depose_par=membre.customer,
    )
    piece.fichier.save(nom, ContentFile(contenu), save=False)
    piece.save()
    anciens.exclude(pk=piece.pk).delete()
    client.logo_url = piece.fichier.url
    client.save(update_fields=["logo_url", "updated_at"])
    return JsonResponse(_client_final_en_dict(client), status=201)


def _nom_du_fichier(url: str) -> str:
    """Le chemin de stockage d'un fichier, depuis son adresse `/media/…`."""
    prefixe = str(settings.MEDIA_URL)
    chemin = url[len(prefixe):] if url.startswith(prefixe) else url.lstrip("/")
    from urllib.parse import unquote  # noqa: PLC0415

    return unquote(chemin)


@csrf_exempt
@require_http_methods(["POST"])
@espace("gerer_clients_finaux")
def archiver_client_final(
    request: HttpRequest,
    membre: MembreOrganisation,
    organisation: Organisation,
    client_id: str,
) -> HttpResponse:
    """Archive une fiche. Les documents déjà produits restent intacts (§9.2)."""
    client = organisation.clients_finaux.filter(id=client_id).first()
    if client is None:
        return _refus("Fiche introuvable.", "introuvable", 404)
    services.archiver_client_final(client)
    return JsonResponse(_client_final_en_dict(client))


@csrf_exempt
@require_http_methods(["GET", "POST"])
@espace("consulter_livrables", ecriture="gerer_clients_finaux")
def fiche_client(
    request: HttpRequest,
    membre: MembreOrganisation,
    organisation: Organisation,
    client_id: str,
) -> HttpResponse:
    """La fiche d'un client : ses projets, et tout ce qui a été produit pour lui.

    POST corrige la fiche (`CHAMPS_CLIENT`). Les dossiers sont ceux dont la
    commande porte un projet de ce client — y compris ceux d'un projet archivé :
    archiver range, ne retire rien.
    """
    client = projets.par_identifiant(ClientFinal, client_id, organisation=organisation)
    if client is None:
        return _refus("Fiche introuvable.", "introuvable", 404)

    if request.method == "POST":
        charge = _corps(request)
        for champ in CHAMPS_CLIENT:
            if champ in charge:
                valeur, refus = _texte_de_la_charge(
                    charge, champ, ClientFinal, LIBELLES_CLIENT[champ]
                )
                if refus is not None:
                    return refus
                setattr(client, champ, valeur)
        for champ in COULEURS_CLIENT:
            if champ in charge:
                valeur, refus = _couleur_de_la_charge(charge, champ)
                if refus is not None:
                    return refus
                setattr(client, champ, valeur)
        if not client.raison_sociale:
            return _refus("Le nom du client est obligatoire.", "champ_manquant", 400)
        doublon = organisation.clients_finaux.filter(
            raison_sociale=client.raison_sociale
        ).exclude(id=client.id)
        if doublon.exists():
            return _refus(
                f"Une fiche « {client.raison_sociale} » existe déjà.", "doublon", 409
            )
        client.save()

    jobs = (
        GenerationJob.objects.filter(
            order__organisation=organisation, order__projet__client=client
        )
        .select_related("order", "order__offer", "order__projet__client")
        .order_by("-created_at")[:200]
    )
    dossiers = [_livrable_en_dict(job) for job in jobs]
    par_projet: dict[str, int] = {}
    for dossier in dossiers:
        cle = dossier["projet"]["id"] if dossier["projet"] else ""
        par_projet[cle] = par_projet.get(cle, 0) + 1

    return JsonResponse({
        "client": _client_final_en_dict(client),
        "projets": [
            _projet_en_dict(p, par_projet.get(str(p.id), 0))
            for p in client.projets.order_by("archive_le", "nom")
        ],
        "dossiers": dossiers,
        "conservation_jours": retention.jours_par_defaut(),
    })


@csrf_exempt
@require_http_methods(["POST"])
@espace("gerer_clients_finaux")
def creer_projet(
    request: HttpRequest,
    membre: MembreOrganisation,
    organisation: Organisation,
    client_id: str,
) -> HttpResponse:
    """Ajoute une marque ou un projet à la fiche d'un client."""
    client = projets.par_identifiant(ClientFinal, client_id, organisation=organisation)
    if client is None:
        return _refus("Fiche introuvable.", "introuvable", 404)
    if client.archive:
        return _refus("Cette fiche est archivée.", "archive", 400)
    nom, refus = _texte_de_la_charge(
        _corps(request), "nom", Projet, "Nom de la marque ou du projet"
    )
    if refus is not None:
        return refus
    if not nom:
        return _refus(
            "Le nom de la marque ou du projet est obligatoire.", "champ_manquant", 400
        )
    try:
        projet, rattaches = projets.creer_projet(client, nom)
    except projets.ProjetRefuseError as refus:
        return _refus(str(refus), "doublon", 409)
    return JsonResponse(
        {**_projet_en_dict(projet, rattaches), "dossiers_rattaches": rattaches},
        status=201,
    )


@require_http_methods(["GET"])
@espace("consulter_livrables")
def reponses_du_projet(
    request: HttpRequest,
    membre: MembreOrganisation,
    organisation: Organisation,
    projet_id: str,
    type_document: str,
) -> HttpResponse:
    """Le questionnaire pré-rempli pour ce projet : ce que l'abonnée a déjà dit.

    Rend aussi le projet et son client, pour que l'écran de commande dise POUR
    QUI il commande — une étude lancée sur la mauvaise fiche coûte un crédit.
    """
    projet = projets.projet_de(organisation, projet_id)
    if projet is None:
        return _refus("Projet introuvable.", "introuvable", 404)
    if formulaires.formulaire(type_document) is None:
        return _refus(
            f"Aucun questionnaire pour « {type_document} ».", "introuvable", 404
        )
    return JsonResponse({
        "projet": {
            "id": str(projet.id),
            "nom": projet.nom,
            "archive": projet.archive or projet.client.archive,
        },
        "client": {"id": str(projet.client.id), "nom": projet.client.raison_sociale},
        "reponses": projets.reponses_connues(projet, type_document),
    })


# ── Ma marque ────────────────────────────────────────────────────────────────
# L'espace client est celui d'UN abonné qui gère SES études : un seul profil de
# marque, pas une liste. Ce sont ces valeurs qui habillent ses documents.


#: Champs modifiables par le client. Liste fermée : sans elle, une charge JSON
#: contenant `statut` ou `seuil_alerte_credits` laisserait un abonné se
#: réactiver lui-même ou changer ses propres plafonds.
CHAMPS_MARQUE = (
    "raison_sociale",
    "secteur",
    "pays",
    "region",
    "ville",
    "logo_url",
    "couleur_principale",
    "couleur_secondaire",
    "couleur_fond",
    "mention_confidentialite",
)


def _marque_en_dict(organisation: Organisation) -> dict[str, Any]:
    return {champ: getattr(organisation, champ) for champ in CHAMPS_MARQUE}


#: Les noms que le client lit à l'écran : un refus doit nommer le champ tel
#: qu'il le voit, pas tel que la base le connaît.
LIBELLES_MARQUE = {
    "raison_sociale": "Raison sociale",
    "secteur": "Secteur d'activité",
    "pays": "Pays",
    "region": "Région",
    "ville": "Ville",
    "logo_url": "Logo",
    "couleur_principale": "Couleur principale",
    "couleur_secondaire": "Couleur secondaire",
    "couleur_fond": "Couleur de fond",
    "mention_confidentialite": "Mention de confidentialité",
}

CHAMPS_COULEUR = ("couleur_principale", "couleur_secondaire", "couleur_fond")


def _texte_propre(brut: object) -> str:
    """La valeur saisie, sans espaces de bord ni caractères INVISIBLES.

    Une couleur copiée depuis un outil de design ou une page web porte parfois
    un caractère de mise en forme invisible (espace de largeur nulle, marque
    d'ordre des octets) : « #3D568A » faisait alors huit caractères pour une
    colonne de sept, et PostgreSQL refusait l'enregistrement en erreur 500 —
    alors que SQLite, en local, l'acceptait sans rien dire.
    """
    texte = "".join(c for c in str(brut) if unicodedata.category(c) != "Cf")
    return texte.strip()


def _refus_de_marque(champ: str, valeur: str) -> JsonResponse | None:
    """Le refus explicite d'une valeur qui ne tiendrait pas dans sa colonne.

    Le 29/09/2026, la cliente préparait un business plan et changeait la marque
    pour celle de son client : trois enregistrements de suite en « Erreur 500 »,
    sans un mot sur le champ en cause. La base refusait une valeur plus longue
    que sa colonne ; la vue n'avait rien vérifié avant d'écrire. Chaque champ
    est désormais jugé AVANT l'écriture, à la longueur que la base impose
    réellement (lue sur le modèle, pas recopiée ici — règle 5).
    """
    libelle = LIBELLES_MARQUE.get(champ, champ)
    if champ in CHAMPS_COULEUR and valeur and not est_une_couleur(valeur):
        # La règle du RENDU (`palette.normaliser`), pas une seconde : une
        # couleur que le document ignorerait en silence — il retombe alors sur
        # la palette EVKHA — est refusée ici, à la saisie (règle 5).
        return _refus(
            f"{libelle} : écrivez-la au format #RRGGBB, par exemple #3D568A "
            f"(reçu : « {valeur[:20]} »).",
            "couleur_invalide",
            400,
        )
    champ_modele = Organisation._meta.get_field(champ)
    longueur_max = champ_modele.max_length if isinstance(champ_modele, Field) else None
    if longueur_max is not None and len(valeur) > longueur_max:
        return _refus(
            f"{libelle} : {longueur_max} caractères au plus "
            f"(votre texte en compte {len(valeur)}).",
            "trop_long",
            400,
        )
    return None


@csrf_exempt
@require_http_methods(["GET", "POST"])
@espace("consulter_livrables", ecriture="gerer_marque")
def marque(
    request: HttpRequest, membre: MembreOrganisation, organisation: Organisation
) -> HttpResponse:
    """Profil et charte de l'abonné (§9.2, adapté à un abonné unique)."""
    if request.method == "GET":
        return JsonResponse(_marque_en_dict(organisation))

    charge = _corps(request)
    inconnus = sorted(set(charge) - set(CHAMPS_MARQUE))
    if inconnus:
        # Refuser plutôt qu'ignorer : un champ silencieusement ignoré fait
        # croire à l'appelant que sa modification a été prise en compte.
        return _refus(
            f"Champs non modifiables : {', '.join(inconnus)}.", "champ_interdit", 400
        )

    raison = _texte_propre(charge.get("raison_sociale", organisation.raison_sociale))
    if not raison:
        return _refus("La raison sociale est obligatoire.", "champ_manquant", 400)

    valeurs: dict[str, str] = {}
    for champ in CHAMPS_MARQUE:
        if champ not in charge:
            continue
        valeur = _texte_propre(charge[champ])
        refus = _refus_de_marque(champ, valeur)
        if refus is None and champ == "logo_url":
            refus = _refus_de_logo(
                organisation, valeur, organisation.logo_url, LIBELLES_MARQUE[champ]
            )
        if refus is not None:
            return refus
        # « 3d568a » ou « 3D568A » : la forme que le rendu lit, `#3D568A`.
        if champ in CHAMPS_COULEUR and valeur:
            valeur = normaliser_couleur(valeur)
        valeurs[champ] = valeur
    refus = _refus_de_marque("raison_sociale", raison)
    if refus is not None:
        return refus

    for champ, valeur in valeurs.items():
        setattr(organisation, champ, valeur)
    organisation.raison_sociale = raison
    try:
        organisation.save(update_fields=[*CHAMPS_MARQUE, "updated_at"])
    except DataError:
        # Filet : tout ce que la base refuse encore se dit, sans erreur 500.
        _log.exception("Marque refusée par la base (organisation %s)", organisation.id)
        return _refus(
            "Une des valeurs saisies ne peut pas être enregistrée telle quelle. "
            "Vérifiez les couleurs (#RRGGBB) et la longueur des textes.",
            "valeur_invalide",
            400,
        )
    return JsonResponse(_marque_en_dict(organisation))


# ── Livrables ────────────────────────────────────────────────────────────────


def _livrable_en_dict(job: GenerationJob) -> dict[str, Any]:
    """Une ligne de bibliothèque. La même pour la liste et pour la fiche client.

    Les fichiers suivent le MÊME prédicat que la page de suivi : cette liste
    offrait auparavant tous les DOCX/PDF sans regarder leur statut ni celui du
    job, si bien qu'un document retenu par le contrôle qualité restait
    téléchargeable.
    """
    fichiers = suivi.fichiers_du_client(job)
    projet = job.order.projet
    return {
        "id": str(job.id),
        "type": job.deliverable_type,
        "statut": job.status,
        "offre": job.order.offer.name,
        "chapitres_faits": job.chapters.filter(status="done").count(),
        "cree_le": job.created_at.isoformat(),
        "termine_le": job.completed_at.isoformat() if job.completed_at else None,
        "fichiers": fichiers,
        "fichiers_etat": suivi.etat_des_fichiers(job, fichiers),
        "projet": (
            {
                "id": str(projet.id),
                "nom": projet.nom,
                "client_id": str(projet.client_id),
                "client": projet.client.raison_sociale,
            }
            if projet is not None
            else None
        ),
    }



@require_http_methods(["GET"])
@espace("consulter_livrables")
def livrables(
    request: HttpRequest, membre: MembreOrganisation, organisation: Organisation
) -> HttpResponse:
    """Bibliothèque des documents produits pour cette organisation (§9.5).

    Le filtre porte sur `order__organisation` : un job dont la commande n'est
    pas rattachée n'apparaît pas. C'est volontaire — mieux vaut une liste
    incomplète qu'une liste qui montre le document d'une autre agence.
    """
    jobs = (
        GenerationJob.objects.filter(order__organisation=organisation)
        .select_related("order", "order__offer", "order__projet__client")
        .order_by("-created_at")[:200]
    )
    return JsonResponse({
        "livrables": [_livrable_en_dict(job) for job in jobs],
        # La durée de conservation, dite par le serveur : l'écran ne la
        # recopie pas (règle 5).
        "conservation_jours": retention.jours_par_defaut(),
    })


# ── Signalements ─────────────────────────────────────────────────────────────


#: Plafond de dépôt d'un signalement.
#:
#: Aucun droit n'est exigé pour signaler — c'est voulu, le compte « Lecture
#: seule » est le premier à voir qu'un document ne va pas. Mais sans plafond,
#: une boucle sur cette route écrit une ligne ET envoie un courriel à EVKHA à
#: chaque tour : on noie la boîte qui sert précisément d'alerte, et on paie
#: chaque envoi. Ouvrir l'accès et limiter le débit sont deux questions
#: distinctes ; la seconde restait sans réponse.
#:
#: Dix par heure et par organisation : très au-dessus de ce qu'un client
#: rencontre en une journée, très en dessous de ce qu'il faut pour nuire.
DEPOTS_PAR_ORGANISATION = limitation.Plafond(
    "signalement-organisation", maximum=10, fenetre_s=3600
)

#: Longueur maximale d'un signalement.
#:
#: Assez pour raconter ce qui s'est passé, assez peu pour qu'un collage
#: accidentel de trente pages ne remplisse pas la base. Le refus est explicite :
#: tronquer en silence ferait disparaître la fin du récit sans que personne le
#: sache — et c'est souvent la fin qui dit ce qui a échoué.
MESSAGE_SIGNALEMENT_MAX = 4000


def _signalement_en_dict(signalement: Signalement) -> dict[str, Any]:
    """Ce qu'un signalement montre à celui qui l'a déposé.

    L'organisation n'y figure pas : la personne la connaît, et la vue est déjà
    cloisonnée. La réponse d'EVKHA, elle, y figure toujours — un statut qui
    passe à « traité » sans un mot n'apprend rien à qui attend.
    """
    return {
        "id": str(signalement.id),
        "sujet": signalement.sujet,
        "sujet_libelle": SujetSignalement(signalement.sujet).label,
        "message": signalement.message,
        "statut": signalement.statut,
        "statut_libelle": StatutSignalement(signalement.statut).label,
        "reponse": signalement.reponse,
        "livrable_id": str(signalement.livrable_id) if signalement.livrable_id else None,
        "cree_le": signalement.created_at.isoformat(),
        "traite_le": (
            signalement.traite_le.isoformat() if signalement.traite_le else None
        ),
    }


@csrf_exempt
@require_http_methods(["GET", "POST"])
@espace()
def signalements(
    request: HttpRequest, membre: MembreOrganisation, organisation: Organisation
) -> HttpResponse:
    """Les problèmes remontés par cette organisation, et le dépôt d'un nouveau.

    **Aucun droit particulier n'est exigé, et c'est délibéré.** Signaler un
    ennui n'est pas un acte de gestion : le collaborateur en « Lecture seule »
    est précisément celui qui consulte les documents, donc celui qui voit le
    premier qu'un document ne va pas. Lui fermer ce chemin ferait remonter le
    problème par un autre — ou pas du tout.

    Le **livrable visé est vérifié contre l'organisation**. Sans cela, un
    identifiant deviné ou recopié rattacherait un signalement au dossier d'une
    autre agence, et la console d'administration l'afficherait à côté du nom du
    signalant : une fuite par jointure, sans qu'aucune vue de lecture ait été
    forcée. Un identifiant inconnu est refusé, pas ignoré en silence — on ne
    laisse pas partir un signalement en croyant qu'il désigne un dossier.
    """
    if request.method == "GET":
        lot = (
            Signalement.objects.filter(organisation=organisation)
            .order_by("-created_at")[:100]
        )
        return JsonResponse({
            "signalements": [_signalement_en_dict(s) for s in lot],
            "sujets": [
                {"code": c.value, "libelle": c.label} for c in SujetSignalement
            ],
        })

    if limitation.depasse(DEPOTS_PAR_ORGANISATION, str(organisation.pk)):
        return _refus(
            "Vous avez déposé beaucoup de signalements coup sur coup. "
            "Réessayez dans une heure, ou écrivez-nous à contact@evkha.fr.",
            "trop_de_signalements",
            429,
        )

    charge = _corps(request)
    message = str(charge.get("message", "")).strip()
    if not message:
        return _refus(
            "Décrivez le problème en quelques lignes.", "message_vide", 400
        )
    if len(message) > MESSAGE_SIGNALEMENT_MAX:
        return _refus(
            f"Le message dépasse {MESSAGE_SIGNALEMENT_MAX} caractères. "
            "Résumez, ou écrivez-nous à contact@evkha.fr.",
            "message_trop_long",
            400,
        )

    sujet = str(charge.get("sujet", "")).strip() or SujetSignalement.AUTRE
    if sujet not in SujetSignalement.values:
        return _refus("Sujet inconnu.", "sujet_inconnu", 400)

    livrable = None
    livrable_id = str(charge.get("livrable_id", "")).strip()
    if livrable_id:
        # `ValidationError` est attrapée au même titre qu'une absence : le
        # champ est un UUID, et une valeur mal formée la lève au lieu de rendre
        # une file vide. Sans cela, « pas-un-uuid » faisait une erreur 500 sur
        # une route dont la documentation promet un refus explicite — un motif
        # que son lecteur ne peut pas trouver (règle 2).
        try:
            livrable = GenerationJob.objects.filter(
                id=livrable_id, order__organisation=organisation
            ).first()
        except (ValidationError, ValueError):
            livrable = None
        if livrable is None:
            return _refus(
                "Ce document n'existe pas dans votre espace.",
                "livrable_inconnu",
                404,
            )

    signalement = Signalement.objects.create(
        organisation=organisation,
        auteur=membre.customer,
        sujet=sujet,
        message=message,
        livrable=livrable,
    )
    # La case « j'autorise EVKHA à entrer dans mon espace pour régler ce
    # problème ». Elle engage l'organisation : seul qui gère les accès peut la
    # cocher, et jamais une session d'assistance — un agent s'accorderait à
    # lui-même le droit d'entrer.
    if (
        charge.get("autoriser_acces") is True
        and services.peut(membre, "gerer_membres")
        and not getattr(request, "assistance", False)
    ):
        accord_assistance.accorder(organisation, par=membre.customer.email)
    # Compté APRÈS l'enregistrement : un dépôt refusé pour message vide ne doit
    # pas consommer le quota de quelqu'un qui a juste cliqué trop vite.
    limitation.enregistrer(DEPOTS_PAR_ORGANISATION, str(organisation.pk))

    # Le courriel part APRÈS l'enregistrement, et son échec ne perd rien : le
    # signalement est en base et visible dans la console. Prévenir d'abord puis
    # échouer à enregistrer serait l'ordre exactement inverse de ce qu'il faut.
    #
    # Et l'échec ne remonte pas non plus à la personne. `courriels` promet de
    # ne jamais lever, mais une promesse tenue ailleurs n'est pas une garantie
    # ici : si elle cédait, le client verrait une erreur sur un signalement
    # POURTANT enregistré, et le redéposerait. On ouvrirait deux dossiers pour
    # un problème, à cause d'une panne de messagerie.
    try:
        courriels.prevenir_d_un_signalement(
            organisation=organisation.raison_sociale,
            auteur=membre.customer.email,
            sujet=SujetSignalement(sujet).label,
            message=message,
        )
    except Exception:  # noqa: BLE001 — voir l'arbitrage juste au-dessus
        _log.exception(
            "Signalement %s enregistre, alerte non partie", signalement.pk
        )

    return JsonResponse(_signalement_en_dict(signalement), status=201)


# ── Formules et demandes commerciales ────────────────────────────────────────


@require_http_methods(["GET"])
@espace()
def formules(
    request: HttpRequest, membre: MembreOrganisation, organisation: Organisation
) -> HttpResponse:
    """Catalogue des formules, avec celle en cours marquée (§9.6).

    Le coût par livrable est **calculé ici**, jamais stocké : c'est un rapport
    entre deux champs de la formule. Le mémoriser en ferait une troisième
    valeur susceptible de contredire les deux autres (règle 5).
    """
    actif = abonnement_actif(organisation)
    code_actuel = actif.formule.code if actif else ""

    return JsonResponse({
        "code_actuel": code_actuel,
        "formules": [
            {
                "code": formule.code,
                "libelle": formule.libelle,
                "credits_par_echeance": formule.credits_par_echeance,
                "prix_mensuel_cents": formule.prix_mensuel_cents,
                "devise": formule.devise,
                "cout_par_livrable_cents": (
                    round(formule.prix_mensuel_cents / formule.credits_par_echeance)
                    if formule.credits_par_echeance
                    else 0
                ),
                "report_credits": formule.report_credits,
                "regenerations_offertes": formule.regenerations_offertes,
                "actuelle": formule.code == code_actuel,
            }
            for formule in Formule.objects.filter(active=True).order_by(
                "prix_mensuel_cents"
            )
        ],
    })


# Sans abonnement : c'est LA vue qui sert à en obtenir un. C'est aussi la seule
# des quatre renonciations qui écrit quelque chose — d'où le POST exigé et le
# droit `gerer_abonnement` : un compte « Lecture seule » ne doit pas pouvoir
# engager sa société dans un prélèvement mensuel.
# `csrf_exempt` comme toutes les vues POST de l'espace : l'authentification se
# fait par jeton porteur dans l'en-tête, jamais par cookie de session — il n'y a
# donc pas de requête intersite à forger. Son oubli m'a coûté un « Erreur 403 »
# à l'écran alors que les seize tests de ce chemin étaient verts : le client de
# test Django n'applique pas la vérification CSRF, un navigateur si (règle 7).
@csrf_exempt
@require_http_methods(["POST"])
@espace(
    "gerer_abonnement",
    ecriture="gerer_abonnement",
    reserve_aux_abonnes=True,
    interdit_en_assistance=True,
)
def ouvrir_le_paiement(
    request: HttpRequest, membre: MembreOrganisation, organisation: Organisation
) -> HttpResponse:
    """Ouvre une session Stripe Checkout et renvoie l'adresse où aller payer.

    La formule vient du corps de la requête, mais **rien de ce que le
    navigateur envoie ne fixe un prix** : on ne lit qu'un code, et le montant
    est celui du tarif Stripe rattaché à cette formule. Accepter un montant
    depuis le client reviendrait à laisser choisir combien payer.

    Le cas « déjà abonné » est refusé ici, alors que le décorateur laisse
    passer : la renonciation sert à souscrire, pas à souscrire deux fois. Sans
    ce refus, un abonné actif pourrait ouvrir une seconde souscription Stripe et
    se retrouver prélevé deux fois pour un seul espace.
    """
    if abonnement_actif(organisation) is not None:
        return _refus(
            "Votre abonnement est déjà actif. Pour changer de formule, passez "
            "par une demande.",
            "deja_abonne",
            409,
        )

    trop = _trop_d_ouvertures(organisation)
    if trop is not None:
        return trop

    code = str(_corps(request).get("formule") or "").strip()
    formule = Formule.objects.filter(code=code, active=True).first()
    if formule is None:
        return _refus("Cette formule n'existe pas.", "formule_inconnue", 400)

    trop = _compter_l_ouverture(organisation)
    if trop is not None:
        return trop
    try:
        session = paiement_stripe.creer_session_de_paiement(
            organisation, formule, email=membre.customer.email
        )
    except paiement_stripe.PaiementIndisponible as exc:
        # 503 et non 400 : la demande était valable, c'est nous qui ne pouvons
        # pas la servir. Le message vient de l'exception, qui est écrite pour
        # être lue par la personne — jamais le message brut de Stripe.
        _log.error(
            "Paiement impossible pour l'organisation %s (formule %s) : %s",
            organisation.id, code, exc,
        )
        return _refus(str(exc), "paiement_indisponible", 503)

    _noter_la_tentative(
        organisation=organisation,
        objet=ObjetTentative.ABONNEMENT,
        reference=session.identifiant,
        formule=formule,
        montant_cents=formule.prix_mensuel_cents,
        devise=formule.devise,
    )
    return JsonResponse({"adresse": session.adresse}, status=200)


@require_http_methods(["GET"])
@espace()
def etudes_a_l_unite(
    request: HttpRequest, membre: MembreOrganisation, organisation: Organisation
) -> HttpResponse:
    """Les études achetables une par une, avec leur tarif.

    Sert le client qui a payé UNE étude et veut la suivante : il n'a ni
    formule, ni crédits à racheter, mais il a parfaitement le droit d'acheter
    une seconde étude — et c'est même le parcours le plus fréquent, l'étude de
    marché puis le business plan au moment d'aller voir la banque.

    Même source que la page publique : la table `Offer`. Un second endroit qui
    déciderait des prix finirait par contredire le premier (règle 5).
    """
    from catalog.models import Offer  # noqa: PLC0415 — evite un cycle a l'import

    offres = (
        Offer.objects.filter(is_active=True, prix_unitaire_cents__gt=0)
        .exclude(deliverable_type="")
        .order_by("prix_unitaire_cents")
    )
    return JsonResponse({
        "etudes": [
            {
                "slug": o.slug,
                "libelle": o.name,
                "type": o.deliverable_type,
                "prix_cents": o.prix_unitaire_cents,
            }
            for o in offres
        ],
    })


@csrf_exempt
@require_http_methods(["POST"])
@espace("commander", ecriture="commander", interdit_en_assistance=True)
def acheter_une_etude(
    request: HttpRequest, membre: MembreOrganisation, organisation: Organisation
) -> HttpResponse:
    """Ouvre le paiement d'une étude supplémentaire, depuis l'espace.

    **Rien de ce que le navigateur envoie ne fixe un prix** : on ne lit qu'un
    slug, et le tarif est celui du catalogue. C'est la même règle que l'achat
    de crédits, et pour la même raison.

    Ouvert aux DEUX types de compte, et ce n'est pas un oubli. Un acheteur à
    l'unité y revient pour sa deuxième étude ; une abonnée peut vouloir une
    étude de plus sans toucher à sa dotation du mois. Dans les deux cas le
    crédit tombe dans le portefeuille existant.

    L'organisation voyage jusqu'à Stripe et revient par les métadonnées. Sans
    elle, le rattachement se ferait sur l'adresse collectée par Stripe — que la
    personne peut modifier sur sa page de paiement, ce qui lui ouvrirait un
    second espace où son crédit l'attendrait en vain.
    """
    from catalog.models import Offer  # noqa: PLC0415

    trop = _trop_d_ouvertures(organisation)
    if trop is not None:
        return trop

    slug = str(_corps(request).get("etude") or "").strip()
    offre = Offer.objects.filter(
        slug=slug, is_active=True, prix_unitaire_cents__gt=0
    ).first()
    if offre is None:
        return _refus("Cette étude n'est pas disponible.", "etude_inconnue", 404)

    trop = _compter_l_ouverture(organisation)
    if trop is not None:
        return trop
    try:
        session = paiement_stripe.creer_paiement_de_livrable(
            offre=offre,
            email=membre.customer.email,
            organisation=organisation,
        )
    except paiement_stripe.PaiementIndisponible as exc:
        _log.error(
            "Achat de l'etude %s impossible pour l'organisation %s : %s",
            slug, organisation.id, exc,
        )
        return _refus(str(exc), "paiement_indisponible", 503)

    _noter_la_tentative(
        organisation=organisation,
        objet=ObjetTentative.LIVRABLE,
        reference=session.identifiant,
        montant_cents=offre.prix_unitaire_cents,
    )
    return JsonResponse({"adresse": session.adresse}, status=200)


@csrf_exempt
@require_http_methods(["POST"])
@espace()
def modifier_son_profil(
    request: HttpRequest, membre: MembreOrganisation, organisation: Organisation
) -> HttpResponse:
    """Corrige son prénom et son nom. Sans droit particulier, et c'est voulu.

    Ce sont les siens : un rôle « Lecture seule » doit pouvoir écrire son propre
    nom correctement. Aucun droit du §12 ne s'applique ici, parce qu'aucun de
    ces champs n'engage l'organisation — ils n'apparaissent que sur les écrans
    et dans les courriels qui s'adressent à la personne elle-même.

    L'adresse n'est PAS modifiable ici. Elle est l'identifiant de connexion et
    la destination des liens de réinitialisation : la changer sans preuve
    offrirait la reprise du compte à qui emprunte un écran resté ouvert. Voir
    `demander_une_nouvelle_adresse` juste en dessous.
    """
    charge = _corps(request)
    contact = membre.customer
    contact.first_name = str(charge.get("prenom", "")).strip()[:150]
    contact.last_name = str(charge.get("nom", "")).strip()[:150]
    contact.save(update_fields=["first_name", "last_name"])
    return JsonResponse({
        "prenom": contact.first_name,
        "nom": contact.last_name,
    })


@csrf_exempt
@require_http_methods(["POST"])
@espace()
def demander_une_nouvelle_adresse(
    request: HttpRequest, membre: MembreOrganisation, organisation: Organisation
) -> HttpResponse:
    """Ouvre un changement d'adresse. **Rien ne change avant confirmation.**

    Deux preuves, et il en faut deux :

    - **le mot de passe actuel**, ici. Un jeton de session suffit à lire
      l'espace ; il ne doit pas suffire à déplacer l'identifiant de connexion,
      sans quoi cinq minutes devant un écran resté ouvert donnent le compte ;
    - **un clic dans la boîte visée**, ensuite. C'est la seule façon de savoir
      que l'adresse existe et appartient bien à la personne. Sans elle, une
      faute de frappe enfermerait quelqu'un dehors définitivement.

    L'ancienne adresse est prévenue au même moment. Sans cet avertissement, une
    reprise de compte serait silencieuse : le voleur change l'adresse, et le
    titulaire ne l'apprend qu'en cessant de recevoir quoi que ce soit.
    """
    compte = compte_du_jeton(_jeton(request))
    if compte is None:
        return _refus("Authentification requise.", "unauthorized", 401)

    charge = _corps(request)
    if not compte.user.check_password(str(charge.get("mot_de_passe", ""))):
        return _refus(
            "Mot de passe incorrect.", "mot_de_passe_actuel", 403
        )

    try:
        nouvelle = identifiants.verifier_adresse_libre(
            str(charge.get("nouvelle_adresse", "")), compte=compte
        )
    except identifiants.AdresseRefuseeError as refus:
        return _refus(str(refus), "adresse_refusee", 400)

    ancienne = compte.customer.email
    lien = identifiants.lien_de_changement_d_adresse(compte, nouvelle)
    envoye = courriels.confirmer_la_nouvelle_adresse(
        destinataire=nouvelle, lien=lien
    )
    if envoye:
        courriels.prevenir_l_ancienne_adresse(
            destinataire=ancienne, nouvelle=nouvelle
        )

    _log.info("Changement d'adresse demande : %s -> %s", ancienne, nouvelle)
    return JsonResponse({
        "adresse_visee": nouvelle,
        "courriel_envoye": envoye,
        # Rendu SEULEMENT quand l'envoi echoue, comme pour l'invitation : une
        # panne de messagerie ne doit pas laisser la personne sans recours.
        "lien_confirmation": "" if envoye else lien,
    }, status=202)


def _noter_la_tentative(
    *,
    organisation: Organisation,
    objet: str,
    reference: str,
    formule: Formule | None = None,
    quantite: int = 0,
    montant_cents: int = 0,
    devise: str = "EUR",
) -> None:
    """Enregistre qu'un paiement a été OUVERT, abouti ou non.

    Rien n'était noté : on demandait une adresse à Stripe, on la donnait au
    client, et s'il abandonnait, personne ne le savait jamais. Un panier
    abandonné est pourtant l'information commerciale la plus utile de la
    plateforme — quelqu'un a voulu payer et s'est arrêté en chemin.

    **Ne lève jamais.** Un défaut de suivi ne doit pas empêcher un client de
    payer : le geste qui rapporte passe avant celui qui l'observe.
    """
    if not reference:
        return
    try:
        TentativePaiement.objects.get_or_create(
            reference_session=reference,
            defaults={
                "organisation": organisation,
                "objet": objet,
                "formule": formule,
                "quantite": quantite,
                "montant_cents": montant_cents,
                "devise": devise,
            },
        )
    except Exception:  # noqa: BLE001
        from paiement.achats import reference_abregee  # noqa: PLC0415

        _log.exception(
            "Tentative de paiement non enregistree (%s)",
            reference_abregee(reference),
        )


#: Paiements ouverts depuis l'espace, par ORGANISATION et par heure, TOUTES
#: les ouvertures réunies — l'étude à l'unité, l'étude de boutique, la
#: formation, la souscription et l'achat de crédits (ces deux derniers
#: ajoutés au second passage : le premier les avait laissés sans plafond).
#:
#: Les pages publiques ont un plafond par adresse IP ; ces routes n'en
#: avaient aucun (audit de sécurité du 20/11/2026). Or un compte s'ouvre
#: gratuitement : il suffisait d'en créer un pour faire ouvrir des sessions de
#: paiement sans limite, au nom d'EVKHA. La clé est l'organisation et non
#: l'adresse — même motif que `DEPOTS_PAR_ORGANISATION` : derrière une session,
#: c'est le compte que l'on connaît, et changer d'adresse ne remet rien à zéro.
#:
#: Un seul plafond pour toutes : un plafond par route se contournerait en
#: changeant de route. Vingt, comme les plafonds publics — très au-dessus de
#: ce qu'un client ouvre en une heure, même en hésitant.
OUVERTURES_PAR_ORGANISATION = limitation.Plafond(
    "ouverture-de-paiement-organisation", maximum=20, fenetre_s=3600
)


def _trop_d_ouvertures(organisation: Organisation) -> JsonResponse | None:
    """Le refus à rendre si cette organisation a épuisé son plafond, sinon rien."""
    if not limitation.depasse(OUVERTURES_PAR_ORGANISATION, str(organisation.pk)):
        return None
    return _refus(
        "Vous avez ouvert beaucoup de paiements coup sur coup. Réessayez dans "
        "une heure, ou écrivez-nous à contact@evkha.fr.",
        "trop_de_tentatives",
        429,
    )


def _compter_l_ouverture(organisation: Organisation) -> JsonResponse | None:
    """Compte une ouverture de paiement, et rend le refus si elle est de trop.

    À appeler AVANT l'appel au prestataire : compté après, le plafond ne voit
    pas les ouvertures que le prestataire refuse. Une demande refusée plus
    tôt — slug inconnu, formation déjà achetée — n'a rien coûté et n'est pas
    comptée.

    Compté et jugé d'un seul geste (`limitation.compter`). `_trop_d_ouvertures`
    lit seulement : des requêtes parties ensemble le passaient toutes, puis
    comptaient toutes — la salve entière partait chez le prestataire.
    """
    if limitation.compter(OUVERTURES_PAR_ORGANISATION, str(organisation.pk)):
        return None
    return _refus(
        "Vous avez ouvert beaucoup de paiements coup sur coup. Réessayez dans "
        "une heure, ou écrivez-nous à contact@evkha.fr.",
        "trop_de_tentatives",
        429,
    )


#: Nombre de crédits qu'un achat unique peut porter.
#:
#: Un plafond, parce qu'une quantité venue du navigateur ne se croit pas :
#: `quantite = 100000` produirait une facture de six millions d'euros que
#: personne ne paiera, mais aussi une session Stripe absurde dans le journal.
#: Cinquante couvre très largement le besoin d'un partenaire — la plus grosse
#: formule en inclut dix par mois.
ACHAT_CREDITS_MAX = 50


@csrf_exempt
@require_http_methods(["POST"])
@espace(
    "gerer_abonnement",
    ecriture="gerer_abonnement",
    reserve_aux_abonnes=True,
    interdit_en_assistance=True,
)
def acheter_des_credits(
    request: HttpRequest, membre: MembreOrganisation, organisation: Organisation
) -> HttpResponse:
    """Ouvre un paiement ponctuel pour des crédits supplémentaires.

    La page publique annonce « Crédit supplémentaire : 59 € » sur chaque
    formule depuis le premier jour, et **aucun chemin ne permettait d'en
    acheter** : pas de bouton, pas de route, pas de paiement. Un partenaire à
    court de crédits en milieu de mois n'avait qu'à attendre le suivant.

    **Rien de ce que le navigateur envoie ne fixe un prix.** On ne lit qu'une
    quantité ; le tarif unitaire est celui de la formule de l'organisation, en
    administration. Accepter un montant depuis le client reviendrait à laisser
    choisir combien payer.

    L'abonnement actif est exigé, et ce n'est pas une restriction gratuite :
    c'est lui qui porte la formule, donc le tarif. Sans lui, il n'existe aucun
    prix à appliquer — et en inventer un par défaut ferait payer à quelqu'un un
    tarif que personne ne lui a annoncé.
    """
    abonnement = abonnement_actif(organisation)
    if abonnement is None:
        return _refus(
            "L'achat de crédits supplémentaires est réservé aux abonnés. "
            "Souscrivez à une formule pour en bénéficier.",
            "sans_abonnement",
            409,
        )

    brut = _corps(request).get("quantite")
    try:
        quantite = int(str(brut))
    except (TypeError, ValueError):
        return _refus("Indiquez un nombre de crédits.", "quantite_invalide", 400)

    if quantite < 1 or quantite > ACHAT_CREDITS_MAX:
        return _refus(
            f"Le nombre de crédits doit être compris entre 1 et "
            f"{ACHAT_CREDITS_MAX}.",
            "quantite_invalide",
            400,
        )

    trop = _trop_d_ouvertures(organisation)
    if trop is not None:
        return trop
    trop = _compter_l_ouverture(organisation)
    if trop is not None:
        return trop

    try:
        session = paiement_stripe.creer_paiement_de_credits(
            organisation=organisation,
            formule=abonnement.formule,
            quantite=quantite,
            email=organisation.contact.email if organisation.contact_id else "",
        )
    except paiement_stripe.PaiementIndisponible as exc:
        return _refus(str(exc), "paiement_indisponible", 503)

    _noter_la_tentative(
        organisation=organisation,
        objet=ObjetTentative.CREDITS,
        reference=session.identifiant,
        quantite=quantite,
        montant_cents=(
            abonnement.formule.prix_credit_supplementaire_cents * quantite
        ),
        devise=abonnement.formule.devise,
    )
    _log.info(
        "Achat de credits ouvert : organisation=%s quantite=%s",
        organisation.id, quantite,
    )
    return JsonResponse({"url": session.adresse})


@csrf_exempt
@require_http_methods(["POST"])
@espace(
    "gerer_abonnement", ecriture="gerer_abonnement", reserve_aux_abonnes=True
)
def arreter_l_abonnement(
    request: HttpRequest, membre: MembreOrganisation, organisation: Organisation
) -> HttpResponse:
    """Refuse l'arrêt en libre-service, et dit à qui écrire.

    Cette vue coupait la reconduction chez Stripe d'un seul clic. La cliente a
    tranché autrement le 07/08/2026 : « l'annulation doit se faire
    manuellement, donc la personne doit la contacter ». Elle traite ces
    demandes elle-même, au moins au début — c'est aussi l'occasion de retenir
    un abonné qui part.

    **Le point d'entrée subsiste, et refuse.** Le supprimer aurait laissé les
    pages encore ouvertes dans un navigateur appeler une adresse disparue : le
    client aurait vu une erreur technique là où il attend une marche à suivre.
    Ici il reçoit la bonne, et rien n'est arrêté — aucun appel ne part chez
    Stripe.

    Le message rappelle l'engagement de trois mois quand il court encore. Ce
    n'est pas un refus supplémentaire — l'arrêt passe par EVKHA dans tous les
    cas — mais l'abonné a le droit de savoir jusqu'à quand il est engagé AVANT
    d'écrire, plutôt que de l'apprendre en réponse à son courriel.

    L'ancien enchaînement vers Stripe vit dans `_arret_automatique_retire`,
    hors service. Il est conservé parce que la cliente prévoit de rouvrir le
    libre-service une fois le volume installé : le réécrire de mémoire ce
    jour-là coûterait ses défauts.
    """
    abonnement = abonnement_actif(organisation)
    if abonnement is None:
        return _refus("Aucun abonnement actif à arrêter.", "sans_abonnement", 409)

    fin_engagement = fin_de_l_engagement(abonnement)
    engagement = (
        f" Votre engagement de {MOIS_ENGAGEMENT} mois court jusqu'au "
        f"{fin_engagement:%d/%m/%Y}."
        if fin_engagement is not None
        else ""
    )
    return _refus(
        "L'arrêt d'un abonnement se fait sur demande auprès d'EVKHA. "
        f"Écrivez-nous à {settings.EVKHA_SENDER_EMAIL} et nous nous en "
        f"occupons.{engagement}",
        "arret_sur_demande",
        409,
    )


def _arret_automatique_retire(
    abonnement: AbonnementOrganisation, organisation: Organisation
) -> HttpResponse:
    """L'ancien arrêt en libre-service, hors service depuis le 07/08/2026.

    Il coupait la reconduction chez Stripe au terme de la période payée, sans
    rien reprendre au client : le statut restait ACTIF, les crédits déposés
    restaient consommables, et c'est le webhook `customer.subscription.deleted`
    qui prononçait la fin le moment venu.

    Plus personne ne l'appelle. Il reste écrit pour le jour où l'arrêt
    redeviendra libre-service.
    """
    reference = str(abonnement.reference_paiement or "").strip()
    if not reference:
        return _refus(
            "Cet abonnement n'a pas été souscrit par carte. Écrivez-nous pour "
            "l'arrêter.",
            "abonnement_hors_carte",
            409,
        )

    try:
        fin = paiement_stripe.arreter_le_renouvellement(reference)
    except paiement_stripe.PaiementIndisponible as exc:
        return _refus(str(exc), "paiement_indisponible", 503)

    abonnement.renouvellement_actif = False
    if fin:
        abonnement.fin_de_periode_le = datetime.fromisoformat(fin)
    abonnement.save(
        update_fields=["renouvellement_actif", "fin_de_periode_le", "updated_at"]
    )
    _log.info("Renouvellement arrete : organisation=%s", organisation.id)
    return JsonResponse({
        "renouvellement_actif": False,
        "fin_de_periode_le": (
            abonnement.fin_de_periode_le.isoformat()
            if abonnement.fin_de_periode_le
            else ""
        ),
    })


@csrf_exempt
@require_http_methods(["POST"])
@espace(
    "gerer_abonnement",
    ecriture="gerer_abonnement",
    reserve_aux_abonnes=True,
    interdit_en_assistance=True,
)
def reprendre_l_abonnement(
    request: HttpRequest, membre: MembreOrganisation, organisation: Organisation
) -> HttpResponse:
    """Revient sur un arrêt, tant que le terme n'est pas atteint.

    Sans ce retour, une hésitation devient un départ définitif : reprendre
    exigerait une nouvelle souscription, donc une nouvelle saisie de carte.
    """
    abonnement = abonnement_actif(organisation)
    if abonnement is None:
        return _refus("Aucun abonnement actif.", "sans_abonnement", 409)
    if abonnement.renouvellement_actif:
        return _refus("Votre abonnement est déjà reconduit.", "deja_actif", 409)

    reference = str(abonnement.reference_paiement or "").strip()
    if not reference:
        return _refus(
            "Cet abonnement n'a pas été souscrit par carte.",
            "abonnement_hors_carte",
            409,
        )

    try:
        paiement_stripe.reprendre_le_renouvellement(reference)
    except paiement_stripe.PaiementIndisponible as exc:
        return _refus(str(exc), "paiement_indisponible", 503)

    abonnement.renouvellement_actif = True
    abonnement.save(update_fields=["renouvellement_actif", "updated_at"])
    _log.info("Renouvellement repris par le client : organisation=%s", organisation.id)
    return JsonResponse({"renouvellement_actif": True})


@csrf_exempt
@require_http_methods(["POST"])
@espace(
    "gerer_abonnement",
    ecriture="gerer_abonnement",
    reserve_aux_abonnes=True,
    interdit_en_assistance=True,
)
def changer_de_formule(
    request: HttpRequest, membre: MembreOrganisation, organisation: Organisation
) -> HttpResponse:
    """Change de formule tout de suite, chez Stripe et chez nous.

    C'était une `DemandeCommerciale` qu'un humain accordait — et, plus grave,
    l'accorder ne touchait pas Stripe : le prélèvement suivant repartait sur
    l'ancien tarif, et la formule « changée » se défaisait d'elle-même à
    l'échéance.

    L'ordre compte. Stripe d'abord : s'il refuse, rien n'a bougé chez nous et le
    client garde ce qu'il paie. L'inverse laisserait une organisation sur une
    formule qu'aucun prélèvement ne finance.
    """
    abonnement = abonnement_actif(organisation)
    if abonnement is None:
        return _refus("Aucun abonnement actif.", "sans_abonnement", 409)

    code = str(_corps(request).get("formule") or "").strip()
    formule = Formule.objects.filter(code=code, active=True).first()
    if formule is None:
        return _refus("Cette formule n'existe pas.", "formule_inconnue", 400)
    if formule.pk == abonnement.formule_id:
        return _refus("C'est déjà votre formule.", "formule_identique", 409)

    reference = str(abonnement.reference_paiement or "").strip()
    if not reference:
        return _refus(
            "Cet abonnement n'a pas été souscrit par carte. Écrivez-nous pour "
            "en changer.",
            "abonnement_hors_carte",
            409,
        )

    try:
        paiement_stripe.changer_de_formule(reference, formule)
    except paiement_stripe.PaiementIndisponible as exc:
        return _refus(str(exc), "paiement_indisponible", 503)

    # `doter_immediatement=False` : Stripe facture la différence au prorata et
    # émettra sa facture ; c'est `invoice.paid` qui dotera. Doter ici donnerait
    # les crédits de la nouvelle formule avant que la différence soit encaissée,
    # et une seconde fois à l'arrivée de la facture.
    nouveau = services.souscrire(organisation, formule, doter_immediatement=False)
    nouveau.reference_paiement = reference
    nouveau.derniere_periode_dotee = abonnement.derniere_periode_dotee
    nouveau.renouvellement_actif = abonnement.renouvellement_actif
    nouveau.fin_de_periode_le = abonnement.fin_de_periode_le
    nouveau.save(update_fields=[
        "reference_paiement", "derniere_periode_dotee", "renouvellement_actif",
        "fin_de_periode_le", "updated_at",
    ])
    _log.info(
        "Formule changee par le client : organisation=%s -> %s",
        organisation.id, formule.code,
    )
    return JsonResponse({"formule": formule.code, "libelle": formule.libelle})


def _demande_en_dict(demande: DemandeCommerciale) -> dict[str, Any]:
    return {
        "id": str(demande.id),
        "type": demande.type,
        "statut": demande.statut,
        "formule_visee": demande.formule_visee.libelle if demande.formule_visee else "",
        "quantite": demande.quantite,
        "message": demande.message,
        "reponse": demande.reponse,
        "date": demande.created_at.isoformat(),
        "traitee_le": demande.traitee_le.isoformat() if demande.traitee_le else None,
    }


@csrf_exempt
@require_http_methods(["GET", "POST"])
@espace("gerer_abonnement", ecriture="gerer_abonnement")
def demandes(
    request: HttpRequest, membre: MembreOrganisation, organisation: Organisation
) -> HttpResponse:
    """Demandes de changement de formule ou d'achat de crédits.

    Aucun encaissement : le prestataire de paiement n'est pas branché. Un
    bouton qui prétendrait débiter une carte serait un mensonge, et un bouton
    inerte une impasse. La demande est donc enregistrée, horodatée, et EVKHA la
    traite — ce qui correspond au fonctionnement actuel de l'entreprise.
    """
    if request.method == "GET":
        return JsonResponse({
            "demandes": [
                _demande_en_dict(d)
                for d in organisation.demandes.select_related("formule_visee")[:50]
            ]
        })

    charge = _corps(request)
    type_demande = str(charge.get("type", ""))
    if type_demande not in TypeDemande.values:
        return _refus(
            f"Type de demande inconnu : {type_demande!r}.", "type_inconnu", 400
        )

    # Les credits additionnels s'ACHETENT, ils ne se demandent plus.
    #
    # Ce type ouvrait une demande ecrite — << EVKHA vous recontacte pour le
    # reglement >> — parce que rien n'encaissait un paiement ponctuel. Depuis,
    # `/credits/acheter/` ouvre un paiement Stripe a l'unite. Laisser les deux
    # chemins ouverts ferait deux facons d'obtenir la meme chose, dont une qui
    # fait attendre un appel telephonique : la cliente a ete claire, elle n'a
    # pas a traiter cela (regle 5).
    #
    # Le refus est explicite plutot que silencieux : une page restee ouverte
    # dans un navigateur appelle encore ce point d'entree, et son utilisateur
    # doit apprendre ou aller, pas voir une erreur.
    if type_demande == TypeDemande.CREDITS_ADDITIONNELS:
        return _refus(
            "Les crédits supplémentaires s'achètent directement depuis la page "
            "Crédits de votre espace, sans attendre de réponse.",
            "achat_direct",
            409,
        )

    formule_visee = None
    if type_demande == TypeDemande.CHANGEMENT_FORMULE:
        formule_visee = Formule.objects.filter(
            code=str(charge.get("formule", "")), active=True
        ).first()
        if formule_visee is None:
            return _refus("Formule inconnue.", "formule_inconnue", 400)

    quantite = int(charge.get("quantite", 0) or 0)
    if type_demande == TypeDemande.CREDITS_ADDITIONNELS and quantite <= 0:
        return _refus(
            "Indiquez le nombre de crédits souhaités.", "quantite_manquante", 400
        )

    if organisation.demandes.filter(
        type=type_demande, statut=StatutDemande.OUVERTE
    ).exists():
        return _refus(
            "Une demande de ce type est déjà en cours de traitement.",
            "demande_en_cours",
            409,
        )

    demande = DemandeCommerciale.objects.create(
        organisation=organisation,
        demandeur=membre.customer,
        type=type_demande,
        formule_visee=formule_visee,
        quantite=quantite,
        message=str(charge.get("message", ""))[:2000],
    )
    _log.info(
        "Demande %s de %s : %s", demande.type, organisation, demande.formule_visee
    )
    return JsonResponse(_demande_en_dict(demande), status=201)


# ── Commander un document ────────────────────────────────────────────────────


@require_http_methods(["GET"])
@espace()
def catalogue(
    request: HttpRequest, membre: MembreOrganisation, organisation: Organisation
) -> HttpResponse:
    """Types commandables, coût, et ce que le solde permet (§9.3).

    `couvert` répond à « puis-je commander CECI, maintenant ». Deux conditions,
    et il faut les deux :

    - le solde couvre le coût — vrai pour tout le monde ;
    - le DROIT existe pour ce type d'étude, pour un compte à l'unité dont
      chaque crédit est payé pour une étude précise.

    Sans la seconde, l'écran de commande proposait quatre études à quelqu'un
    qui n'en avait payé qu'une : il choisissait, remplissait le questionnaire,
    et se faisait refuser à la fin. Un contrôle qui ne se voit qu'après l'effort
    est un contrôle qui arrive trop tard.
    """
    disponible = credits.solde(organisation)
    return JsonResponse({
        "solde": disponible,
        "peut_commander": services.peut(membre, "commander"),
        "documents": [
            {
                **entree,
                "couvert": (
                    disponible >= entree["cout_credits"]
                    and credits.peut_commander_ce_livrable(
                        organisation, str(entree["type"])
                    )[0]
                ),
            }
            for entree in commandes.catalogue()
        ],
    })


@require_http_methods(["GET"])
@espace()
def formulaire(
    request: HttpRequest,
    membre: MembreOrganisation,
    organisation: Organisation,
    type_document: str,
) -> HttpResponse:
    """Questionnaire d'un type de document (§9.3).

    Le serveur déclare les questions, l'interface les affiche. Les redéclarer
    côté React les ferait diverger au premier ajout de question (règle 5).
    """
    questionnaire = formulaires.formulaire(type_document)
    if questionnaire is None:
        return _refus(
            f"Aucun questionnaire pour « {type_document} ».", "introuvable", 404
        )
    return JsonResponse(formulaires.en_dict(questionnaire))


# LA seule vue qui exige un abonnement, et c'est la seule qui engage EVKHA :
# elle lance une production qui coûte de l'argent réel. Lire son espace, ses
# documents ou son journal de crédits reste ouvert — un abonné dont le
# prélèvement s'arrête ne doit pas perdre la vue de ce qu'il a déjà payé.
@csrf_exempt
@require_http_methods(["POST"])
@espace("commander", exige_abonnement=True)
def commander(
    request: HttpRequest, membre: MembreOrganisation, organisation: Organisation
) -> HttpResponse:
    """Lance une génération. Le débit se fait au démarrage, pas ici.

    Le message d'erreur renvoyé est celui du service, écrit pour le client :
    « solde insuffisant » lui dit quoi faire, « erreur interne » non.
    """
    charge = _corps(request)
    saisie = charge.get("saisie", {}) or {}
    if not isinstance(saisie, dict):
        return _refus("Le questionnaire reçu est illisible.", "saisie_invalide", 400)
    projet = None
    if charge.get("projet"):
        projet = projets.projet_de(organisation, str(charge["projet"]))
        if projet is None:
            return _refus("Projet introuvable.", "introuvable", 404)
    # La photo du porteur est vérifiée AVANT de créer la commande : une
    # référence qui ne désigne rien donnerait un dossier lancé sans la photo
    # que la cliente croit avoir jointe — et elle ne le verrait qu'à la
    # livraison.
    # Elle ne suit qu'un business plan — le seul document qui présente son
    # porteur. Jointe à une autre commande, elle resterait rattachée à un
    # dossier qui ne la pose jamais.
    photo = None
    if charge.get("photo") and str(charge.get("type", "")) == "business_plan":
        photo = _photo_de(organisation, str(charge["photo"]))
        if photo is None:
            return _refus(
                "La photo jointe est introuvable. Déposez-la à nouveau.",
                "photo_introuvable", 400,
            )
    try:
        job = commandes.creer_commande(
            organisation,
            membre.customer,
            type_document=str(charge.get("type", "")),
            saisie=saisie,
            projet=projet,
        )
    except commandes.CommandeRefuseeError as refus:
        return _refus(str(refus), "commande_refusee", 400)
    if photo is not None:
        _joindre_la_photo(photo, job.order_id)

    # Hors de la transaction de création : une tâche consommée avant la
    # validation ne trouverait pas le job en base.
    try:
        commandes.lancer(job)
    except Exception:  # noqa: BLE001 — la file est en panne, pas la commande
        # Étude concurrentielle `b57a4284` (03/11/2026) : la commande était
        # créée, la mise en file échouait (file de tâches injoignable), et la
        # cliente voyait « Erreur 500 » deux fois, sans savoir si elle avait
        # payé. Rien n'est débité avant le démarrage ; un nouvel envoi retrouve
        # CETTE commande (fenêtre anti-doublon) et retente sa mise en file.
        _log.exception("Mise en file impossible pour le job %s.", job.id)
        commandes.signaler_la_file_injoignable(job)
        return _refus(
            "Votre commande est enregistrée, mais son démarrage a échoué de notre "
            "côté. Rien n'a été débité. Réessayez dans quelques minutes : la même "
            "commande sera reprise, sans double débit.",
            "demarrage_impossible",
            503,
        )
    return JsonResponse(
        {
            "job_id": str(job.id),
            "statut": job.status,
            "type": job.deliverable_type,
            "cout_credits": commandes.cout_affiche(job),
        },
        status=202,
    )


@csrf_exempt
@require_http_methods(["POST"])
@espace("gerer_membres", ecriture="gerer_membres", interdit_en_assistance=True)
def acces_assistance(
    request: HttpRequest, membre: MembreOrganisation, organisation: Organisation
) -> HttpResponse:
    """Donne ou retire l'accord d'accès de l'équipe EVKHA à cet espace.

    Même droit que la gestion des membres : c'est décider de qui entre.
    **Interdit en assistance** : sans cela, un agent entré avec l'accord
    pourrait empêcher son retrait, ou le redonner après coup.
    """
    charge = _corps(request)
    if not isinstance(charge.get("accorde"), bool):
        return _refus(
            "Indiquez si vous donnez ou retirez votre accord.", "accord_illisible", 400
        )
    if charge["accorde"]:
        accord_assistance.accorder(organisation, par=membre.customer.email)
    else:
        accord_assistance.retirer(organisation, par=membre.customer.email)
    return JsonResponse(accord_assistance.en_dict(organisation, avec_auteur=True))


# ── Pièces jointes ───────────────────────────────────────────────────────────


def _photo_de(organisation: Organisation, identifiant: str) -> PieceJointe | None:
    """La photo déposée par CETTE organisation, et encore lisible, ou `None`."""
    try:
        photo = organisation.pieces_jointes.filter(
            pk=identifiant, categorie=CategorieFichier.PHOTO,
        ).first()
    except (ValueError, ValidationError):
        return None
    if photo is None or not photo.fichier.storage.exists(photo.fichier.name):
        return None
    return photo


def _joindre_la_photo(photo: PieceJointe, commande_id: Any) -> None:
    """Rattache la photo à CETTE commande, sans la retirer à une autre.

    Une abonnée porte plusieurs projets : la photo d'un porteur ne paraît que
    dans le dossier auquel elle a été jointe. Mais la même référence revient
    légitimement — démarrage en panne puis nouvel envoi, réponse perdue,
    commande annulée puis refaite. La refuser contredirait l'écran qui vient de
    dire « réessayez » ; la déplacer la retirerait du premier dossier. Déjà
    prise par une AUTRE commande, elle est donc copiée.
    """
    if photo.commande_id == commande_id:
        return
    if photo.commande_id is None:
        photo.commande_id = commande_id
        photo.save(update_fields=["commande", "updated_at"])
        return
    with photo.fichier.open("rb") as source:
        contenu = source.read()
    copie = PieceJointe(
        organisation=photo.organisation,
        commande_id=commande_id,
        categorie=photo.categorie,
        nom_original=photo.nom_original,
        type_mime=photo.type_mime,
        taille_octets=photo.taille_octets,
        depose_par=photo.depose_par,
    )
    copie.fichier.save(photo.fichier.name.rsplit("/", 1)[-1], ContentFile(contenu), save=True)


def _piece_en_dict(piece: PieceJointe) -> dict[str, Any]:
    from evkha import signatures  # noqa: PLC0415 — evite un cycle a l'import

    return {
        "id": str(piece.id),
        "categorie": piece.categorie,
        "nom": piece.nom_original,
        "taille_octets": piece.taille_octets,
        "type_mime": piece.type_mime,
        "date": piece.created_at.isoformat(),
        # L'URL brute etait rendue telle quelle : `pieces-jointes/<id
        # d'organisation>/<nom d'origine du client>` se devine, et `/media/`
        # servait sans rien verifier. Le bilan financier depose par une agence
        # etait donc telechargeable par qui avait vu passer le chemin.
        "url": signatures.lien_absolu(piece.fichier.name) if piece.fichier else "",
    }


@csrf_exempt
@require_http_methods(["GET", "POST"])
@espace("consulter_livrables", ecriture="commander")
def pieces_jointes(
    request: HttpRequest, membre: MembreOrganisation, organisation: Organisation
) -> HttpResponse:
    """Dépôt et liste des fichiers de l'organisation.

    Le format est vérifié sur les **octets**, jamais sur l'extension ni sur
    l'en-tête `Content-Type` : l'une se renomme, l'autre s'écrit à la main.
    """
    if request.method == "GET":
        requete = organisation.pieces_jointes.all()
        categorie = request.GET.get("categorie", "")
        if categorie:
            requete = requete.filter(categorie=categorie)
        return JsonResponse({"pieces": [_piece_en_dict(p) for p in requete[:100]]})

    envoye = request.FILES.get("fichier")
    if envoye is None:
        return _refus("Aucun fichier reçu.", "fichier_manquant", 400)

    categorie = request.POST.get("categorie", CategorieFichier.DOCUMENT)
    if categorie not in (
        CategorieFichier.LOGO, CategorieFichier.DOCUMENT, CategorieFichier.PHOTO,
    ):
        return _refus(f"Catégorie inconnue : {categorie!r}.", "categorie", 400)

    contenu = envoye.read()
    # `UploadedFile.name` est optionnel : un envoi sans nom de fichier est
    # possible, et le laisser filer ferait échouer la validation sur un
    # `None` plutôt que sur le contenu.
    nom_envoye = envoye.name or "fichier"
    try:
        if categorie == CategorieFichier.PHOTO:
            # La photo est REMISE EN FORME, pas seulement contrôlée : droite,
            # en JPEG, sans métadonnées. Ce sont ces octets-là qu'on garde.
            contenu, format_trouve = fichiers.preparer_photo(contenu, nom_envoye)
        else:
            format_trouve = (
                fichiers.valider_logo(contenu, nom_envoye)
                if categorie == CategorieFichier.LOGO
                else fichiers.valider_document(contenu, nom_envoye)
            )
    except fichiers.FichierRefuseError as refus:
        return _refus(str(refus), "fichier_refuse", 400)

    # Le format reconnu dans les octets est transmis : c'est lui qui impose
    # l'extension de stockage. La conserver telle que le client l'a ecrite
    # laissait deposer un `.html` — servi ensuite en `text/html` sur le domaine
    # de l'API. Voir `fichiers.nom_sur`.
    nom = fichiers.nom_sur(nom_envoye, format_trouve)
    piece = PieceJointe(
        organisation=organisation,
        categorie=categorie,
        nom_original=nom,
        type_mime=format_trouve.type_mime,
        taille_octets=len(contenu),
        depose_par=membre.customer,
    )
    piece.fichier.save(nom, ContentFile(contenu), save=False)
    piece.save()

    # Un nouveau logo remplace le précédent : en conserver plusieurs laisserait
    # le rendu choisir, et il choisirait mal.
    if categorie == CategorieFichier.LOGO:
        organisation.pieces_jointes.filter(
            categorie=CategorieFichier.LOGO
        ).exclude(pk=piece.pk).delete()
        organisation.logo_url = piece.fichier.url
        organisation.save(update_fields=["logo_url", "updated_at"])

    return JsonResponse(_piece_en_dict(piece), status=201)


@csrf_exempt
@require_http_methods(["POST"])
@espace("gerer_clients_finaux")
def supprimer_piece_jointe(
    request: HttpRequest,
    membre: MembreOrganisation,
    organisation: Organisation,
    piece_id: str,
) -> HttpResponse:
    """Supprime un fichier. Le filtre porte sur l'organisation, pas sur l'identifiant seul.

    L'effacement du fichier lui-même n'est plus fait ici : il est porté par le
    `post_delete` de `organisations/purge.py`, seul endroit du dépôt qui libère
    le volume. Cette route était la seule des quatre voies de suppression à le
    faire — le remplacement d'un logo et le CASCADE laissaient l'orphelin
    derrière eux. Le refaire ici donnerait deux réponses à la même question
    (règle 5).
    """
    piece = organisation.pieces_jointes.filter(id=piece_id).first()
    if piece is None:
        return _refus("Fichier introuvable.", "introuvable", 404)
    etait_logo = piece.categorie == CategorieFichier.LOGO
    piece.delete()
    if etait_logo:
        organisation.logo_url = ""
        organisation.save(update_fields=["logo_url", "updated_at"])
    return HttpResponse(status=204)


# ── Suivi d'une génération ───────────────────────────────────────────────────


@require_http_methods(["GET"])
@espace("consulter_livrables")
def suivi_livrable(
    request: HttpRequest,
    membre: MembreOrganisation,
    organisation: Organisation,
    job_id: str,
) -> HttpResponse:
    """Progression détaillée d'une étude (§9.4).

    Le filtre porte sur `order__organisation` : un identifiant deviné ne donne
    accès à rien.
    """
    job = (
        GenerationJob.objects.filter(id=job_id, order__organisation=organisation)
        .select_related("order")
        .first()
    )
    if job is None:
        return _refus("Étude introuvable.", "introuvable", 404)
    return JsonResponse(suivi.en_dict(job))


#: États depuis lesquels une étude peut être abandonnée par son commanditaire.
#:
#: Volontairement PAS `running` : une étude en cours de production consomme
#: déjà des appels facturés, et l'abandonner en vol rendrait un crédit pour un
#: travail réellement effectué. Volontairement pas `done` non plus : le
#: document est livré.
ETATS_ABANDONNABLES = ("failed", "intervention_requise")


@csrf_exempt
@require_http_methods(["POST"])
@espace("commander")
def abandonner_livrable(
    request: HttpRequest,
    membre: MembreOrganisation,
    organisation: Organisation,
    job_id: str,
) -> HttpResponse:
    """Renonce à une étude en échec et récupère le crédit — **sans personne**.

    C'était le seul recours manquant, et il coûtait cher. Le crédit est débité
    au lancement ; aucun chemin du produit n'écrivait jamais de remboursement.
    Un abonné dont l'étude échouait payait donc un document qu'il ne recevrait
    pas, et devait ouvrir une demande commerciale traitée à la main — un
    parcours qui oblige à contacter un humain, ce que ce produit exclut.

    L'abandon est un acte **explicite**, et c'est ce que `rembourser_job`
    attendait depuis le début : rembourser sur la simple bascule en `FAILED`
    offrirait l'étude à qui échoue puis relance, puisque la ligne de débit
    resterait en place.

    Une fois abandonnée, l'étude ne peut plus être relancée — `debiter_pour_job`
    le refuse, dans la couche qui tient l'argent et non dans une vue.
    """
    job = (
        GenerationJob.objects.filter(id=job_id, order__organisation=organisation)
        .select_related("order")
        .first()
    )
    if job is None:
        return _refus("Étude introuvable.", "introuvable", 404)

    if job.status not in ETATS_ABANDONNABLES:
        return _refus(
            "Cette étude ne peut pas être abandonnée : elle n'est pas en échec.",
            "etat_incompatible",
            409,
        )

    if liaison.credits_restitues(job):
        # Idempotent : un double clic ne rend pas deux crédits. Le journal
        # l'interdirait de toute façon, mais un 409 muet laisserait croire à
        # une panne.
        return _refus(
            "Le crédit de cette étude vous a déjà été restitué.",
            "deja_restitue",
            409,
        )

    GenerationJob.objects.filter(pk=job.pk).update(status=JobStatus.CANCELLED)
    job.refresh_from_db(fields=["status"])
    restitue = liaison.rembourser_job(
        job, motif="Étude abandonnée par le client après échec"
    )

    return JsonResponse({
        "job_id": str(job.id),
        "statut": job.status,
        "credits_restitues": restitue,
        "solde": credits.solde(organisation),
    })


# ── Équipe ───────────────────────────────────────────────────────────────────


@csrf_exempt
@require_http_methods(["POST"])
@espace("gerer_membres", interdit_en_assistance=True)
def inviter(
    request: HttpRequest, membre: MembreOrganisation, organisation: Organisation
) -> HttpResponse:
    """Rattache un collaborateur à l'organisation (§9.1).

    Le compte de connexion n'est PAS créé ici : il le sera à la première
    connexion, une fois le mot de passe défini. Créer un compte avec un mot de
    passe choisi par l'invitant reviendrait à ce qu'une personne connaisse le
    mot de passe d'une autre.
    """
    charge = _corps(request)
    email = str(charge.get("email", "")).strip().lower()
    role = str(charge.get("role", RoleOrganisation.MEMBRE))

    if "@" not in email:
        return _refus("Adresse e-mail invalide.", "email_invalide", 400)
    if role not in RoleOrganisation.values:
        return _refus(f"Rôle inconnu : {role!r}.", "role_inconnu", 400)

    invite, _ = Customer.objects.get_or_create(
        email=email,
        defaults={
            "first_name": str(charge.get("prenom", "")).strip(),
            "last_name": str(charge.get("nom", "")).strip(),
        },
    )

    # Une personne déjà rattachée AILLEURS ne peut pas l'être ici : le
    # cloisonnement suppose un seul rattachement actif par personne. Le dire
    # explicitement vaut mieux qu'un comportement surprenant.
    ailleurs = (
        MembreOrganisation.objects.filter(customer=invite, revoque_le__isnull=True)
        .exclude(organisation=organisation)
        .exists()
    )
    if ailleurs:
        return _refus(
            "Cette personne appartient déjà à une autre organisation.",
            "deja_rattache",
            409,
        )

    try:
        nouveau = services.inviter_membre(organisation, invite, role=role)
    except services.AccesRefuseError as refus:
        # Retrograder le dernier proprietaire. `inviter_membre` ecrase le role
        # d'un membre existant : sans cette traduction, le refus remontait en
        # erreur 500 et personne ne savait pourquoi.
        return _refus(str(refus), "dernier_proprietaire", 409)

    # Le compte de connexion est cree ICI, avec un mot de passe INUTILISABLE.
    # Il ne l'etait nulle part : l'invite se retrouvait sans compte, donc
    # incapable de se connecter, refuse a l'inscription publique (« cette
    # adresse a deja un compte » — faux) et refuse par Google pour la meme
    # raison. La fonctionnalite Equipe ne fonctionnait pas du tout, alors que
    # l'ecran promettait « EVKHA lui transmettra ses identifiants ».
    compte = identifiants.compte_sans_mot_de_passe(invite)
    lien = identifiants.lien_pour(compte)
    envoye = courriels.inviter_un_collaborateur(
        destinataire=invite.email,
        organisation=organisation.raison_sociale,
        lien=lien,
    )

    return JsonResponse(
        {
            "id": str(nouveau.id),
            "email": invite.email,
            "role": nouveau.role,
            "actif": nouveau.actif,
            "invitation_envoyee": envoye,
            # Rendu a l'ecran QUAND l'envoi a echoue : une panne de messagerie
            # ne doit pas laisser l'invitant sans recours. Il recopie le lien.
            "lien_activation": "" if envoye else _lien_a_recopier(compte, lien),
        },
        status=201,
    )


def _lien_a_recopier(compte: Any, lien: str) -> str:
    """Le lien d'activation remis à l'INVITANT — seulement pour un compte vierge.

    Ce lien pose un mot de passe. Pour un compte que l'invitation vient d'ouvrir,
    le remettre à l'invitant ne lui donne rien qu'il n'ait déjà : c'est son
    équipe. Mais `compte_sans_mot_de_passe` rend aussi un compte qui EXISTAIT —
    un ancien collaborateur révoqué, par exemple, réinvité ici ou ailleurs — et
    le même lien y remplacerait le mot de passe de quelqu'un qui en a un.

    Audit du 19/11/2026 : même règle que pour le retour de paiement. Une panne
    de messagerie ne transforme pas l'invitant en titulaire du compte d'un
    autre ; la personne passera par « mot de passe oublié », dans sa boîte.
    """
    vierge = not compte.user.has_usable_password() and compte.derniere_connexion is None
    return lien if vierge else ""


@csrf_exempt
@require_http_methods(["POST"])
@espace("gerer_membres", interdit_en_assistance=True)
def revoquer(
    request: HttpRequest,
    membre: MembreOrganisation,
    organisation: Organisation,
    membre_id: str,
) -> HttpResponse:
    """Retire l'accès d'un collaborateur.

    Ses jetons de session sont révoqués dans la foulée : sans cela, la personne
    resterait connectée jusqu'à l'expiration — c'est-à-dire que « révoquer »
    ne révoquerait rien pendant deux semaines.
    """
    cible = organisation.membres.filter(id=membre_id).first()
    if cible is None:
        return _refus("Collaborateur introuvable.", "introuvable", 404)
    try:
        services.revoquer_membre(cible)
    except services.AccesRefuseError as refus:
        return _refus(str(refus), "dernier_proprietaire", 409)

    compte = getattr(cible.customer, "compte", None)
    if compte is not None:
        revoquer_tous_les_jetons(compte)
    return JsonResponse({"id": str(cible.id), "actif": False})


@require_http_methods(["GET"])
@espace()
def equipe(
    request: HttpRequest, membre: MembreOrganisation, organisation: Organisation
) -> HttpResponse:
    """Collaborateurs de l'organisation (§9.1)."""
    return JsonResponse({
        "membres": [
            {
                "id": str(m.id),
                "email": m.customer.email,
                "prenom": m.customer.first_name,
                "nom": m.customer.last_name,
                "role": m.role,
                "actif": m.actif,
                "invite_le": m.invite_le.isoformat() if m.invite_le else None,
            }
            for m in organisation.membres.select_related("customer").order_by(
                "customer__email"
            )
        ],
        "roles_disponibles": [
            {"code": role.value, "libelle": role.label} for role in RoleOrganisation
        ],
    })


# ── Annonces d'EVKHA ──────────────────────────────────────────────


@require_http_methods(["GET"])
@espace()
def annonces(
    request: HttpRequest, membre: MembreOrganisation, organisation: Organisation
) -> HttpResponse:
    """Les annonces envoyees que CE membre n'a pas encore fermees.

    Par membre et non par organisation : deux collaborateurs d'une meme agence
    se connectent separement, et celui qui n'a pas lu l'annonce doit la voir.

    Les brouillons n'apparaissent jamais — c'est tout l'interet du statut : la
    cliente redige, relit, et decide quand cela devient public.
    """
    from .models import Annonce, StatutAnnonce  # noqa: PLC0415

    ouvertes = (
        Annonce.objects.filter(statut=StatutAnnonce.ENVOYEE)
        .exclude(vues__membre=membre)
        .order_by("-envoyee_le")
    )
    return JsonResponse({
        "annonces": [
            {
                "id": str(a.id),
                "titre": a.titre,
                "message": a.message,
                "lien_libelle": a.lien_libelle,
                "lien_cible": a.lien_cible,
                "envoyee_le": a.envoyee_le.isoformat() if a.envoyee_le else "",
            }
            for a in ouvertes
        ],
    })


@csrf_exempt
@require_http_methods(["POST"])
@espace()
def fermer_une_annonce(
    request: HttpRequest,
    membre: MembreOrganisation,
    organisation: Organisation,
    annonce_id: str,
) -> HttpResponse:
    """Ferme une annonce pour ce membre : elle ne reviendra plus.

    La trace vit en BASE et non dans le navigateur : rangee cote client, la
    fenetre reapparaitrait sur un autre appareil et disparaitrait au premier
    vidage de cache.

    Fermer deux fois est sans effet. Le doublon est rattrape par la contrainte
    d'unicite plutot que par un comptage en Python : deux onglets qui ferment
    la fenetre au meme instant passeraient tous deux un `if deja_vue`.
    """
    from django.db import IntegrityError, transaction  # noqa: PLC0415

    from .models import Annonce, AnnonceVue, StatutAnnonce  # noqa: PLC0415

    cible = Annonce.objects.filter(
        id=annonce_id, statut=StatutAnnonce.ENVOYEE
    ).first()
    if cible is None:
        return _refus("Cette annonce n'existe pas.", "annonce_inconnue", 404)

    try:
        # `atomic` autour de l'ecriture : une `IntegrityError` attrapee sans
        # point de reprise laisse la transaction cassee, et la reponse elle-meme
        # echouerait.
        with transaction.atomic():
            AnnonceVue.objects.create(annonce=cible, membre=membre)
    except IntegrityError:
        pass  # Deja fermee : c'est le resultat voulu.

    return JsonResponse({"fermee": True})


# ── Boutique : les achats du client ──────────────────────────────────────────


def _nom_du_membre(membre: MembreOrganisation) -> str:
    """Le nom sous lequel signer un avis public.

    Prenom et nom quand ils existent, prenom seul sinon. JAMAIS l'adresse
    electronique en repli : elle se retrouverait affichee sur la fiche
    publique de l'etude. Faute de nom, « Cliente EVKHA » — anonyme, mais pas
    au prix d'une adresse divulguee.
    """
    prenom = str(getattr(membre.customer, "first_name", "") or "").strip()
    nom = str(getattr(membre.customer, "last_name", "") or "").strip()
    return " ".join(morceau for morceau in (prenom, nom) if morceau) or "Cliente EVKHA"


@csrf_exempt
@require_http_methods(["POST"])
# `ecriture="commander"` : un avis est PUBLIE au nom de l'organisation, sur une
# page que tout le monde voit. Un compte en lecture seule consulte les
# livrables ; il ne parle pas au nom de la maison. C'est le droit qui gouverne
# deja l'achat de l'etude dont il est question.
@espace("consulter_livrables", ecriture="commander")
def deposer_un_avis(
    request: HttpRequest,
    membre: MembreOrganisation,
    organisation: Organisation,
    achat_id: str,
) -> HttpResponse:
    """Depose l'avis d'une acheteuse sur une etude qu'elle a payee.

    ## Ce qui donne le droit d'ecrire ici

    L'achat, et lui seul. On le cherche DANS l'organisation du membre : un
    identifiant recopie d'ailleurs ne trouve rien, et rend le meme 404 qu'un
    achat inexistant. Dire « cet achat ne vous appartient pas » confirmerait
    au passage qu'il existe.

    ## L'avis n'est PAS publie en arrivant

    Il est ecrit par un tiers et s'afficherait sur une page publique sans que
    personne l'ait lu. La cliente le relit depuis l'administration et le publie
    — ou non. La reponse le dit franchement a son auteure plutot que de la
    laisser chercher son texte sur la fiche.

    ## Un seul avis par achat

    Garanti par le modele (`OneToOneField`), pas par un compte fait ici : deux
    envois simultanes passeraient les deux le meme controle en Python. On
    ECRIT, et on rattrape le refus de la base.
    """
    from django.db import IntegrityError, transaction  # noqa: PLC0415

    from catalog.models import AchatProduit, AvisProduit  # noqa: PLC0415

    achat = (
        AchatProduit.objects.filter(id=achat_id, organisation=organisation)
        .select_related("produit")
        .first()
    )
    if achat is None:
        return _refus("Cet achat est introuvable.", "achat_inconnu", 404)

    charge = _corps(request)
    texte = str(charge.get("texte") or "").strip()
    if not texte:
        return _refus(
            "Écrivez une phrase : une note seule n'apprend rien à celle qui "
            "hésite.",
            "texte_manquant",
            400,
        )

    try:
        note = int(charge.get("note") or 5)
    except (TypeError, ValueError):
        note = 5
    note = min(5, max(1, note))

    # Le nom affiche : celui que la personne donne, ou le sien a defaut. Jamais
    # son adresse — elle se retrouverait sur une page publique.
    auteur = str(charge.get("auteur") or "").strip() or _nom_du_membre(membre)

    # `atomic` AUTOUR de l'ecriture, et pas seulement le `try` : une
    # `IntegrityError` attrapee sans point de reprise laisse la transaction
    # courante cassee, et TOUTE requete suivante echoue avec
    # `TransactionManagementError` — y compris celle qui voudrait rendre le
    # refus. Le point de reprise annule la seule ecriture fautive.
    try:
        with transaction.atomic():
            AvisProduit.objects.create(
                produit=achat.produit,
                achat=achat,
                auteur=auteur[:120],
                qualite=str(charge.get("qualite") or "").strip()[:120],
                note=note,
                texte=texte,
                publie=False,
            )
    except IntegrityError:
        return _refus(
            "Vous avez déjà donné votre avis sur cette étude.", "avis_deja_donne", 409
        )

    _log.info("Avis depose sur %s par l'organisation %s.", achat.produit.slug, organisation.id)
    return JsonResponse({
        "recu": True,
        "message": (
            "Merci. Votre avis est enregistré : il apparaîtra sur la fiche de "
            "l'étude après relecture."
        ),
    }, status=201)


@require_http_methods(["GET"])
@espace()
def mes_achats(
    request: HttpRequest, membre: MembreOrganisation, organisation: Organisation
) -> HttpResponse:
    """Les etudes de boutique achetees, et le reste du catalogue.

    Une page distincte des livrables : une etude sur mesure a un
    questionnaire, une progression et des controles ; une etude de boutique
    est un fichier achete une fois. Les meler ferait une liste ou « en cours
    de production » cotoie « telecharge », sans qu'on sache lequel attend quoi.

    Les liens de telechargement sont CALCULES a chaque affichage, jamais
    stockes : un lien conserve en base finirait par etre transmis, et resterait
    valable aussi longtemps qu'on le garderait.
    """
    from paiement import boutique as remise  # noqa: PLC0415

    from catalog.models import AchatProduit  # noqa: PLC0415

    from .vues_boutique import _en_ligne, _resume  # noqa: PLC0415
    from .vues_boutique import _url as _url_vitrine  # noqa: PLC0415

    achats = (
        AchatProduit.objects.filter(organisation=organisation)
        .select_related("produit", "avis")
        .order_by("-created_at")
    )
    possedes = {a.produit_id for a in achats}

    return JsonResponse({
        "achats": [
            {
                "id": str(a.id),
                "titre": a.produit.titre,
                "slug": a.produit.slug,
                "pages": a.produit.nombre_de_pages,
                "achete_le": a.created_at.isoformat(),
                "montant_cents": a.montant_cents,
                "theme": a.produit.theme,
                # L'avis DEJA depose, pour que la page propose de le lire
                # plutot que d'en redemander un. `achat` est unique cote
                # modele : il y en a zero ou un, jamais deux.
                "avis": (
                    {
                        "note": a.avis.note,
                        "texte": a.avis.texte,
                        "publie": a.avis.publie,
                    }
                    if getattr(a, "avis", None)
                    else None
                ),
                # La couverture : « Mes etudes » est une bibliotheque, et une
                # bibliotheque se parcourt des yeux. Elle vient de `_resume`
                # pour le reste du catalogue, elle doit venir d'ici pour ce
                # qui est deja achete.
                "image": _url_vitrine(a.produit.image),
                "telechargement": remise.lien_de_telechargement(a),
                "editable": remise.lien_de_telechargement(a, editable=True),
            }
            for a in achats
        ],
        # Le reste du catalogue, pour racheter sans quitter son espace. Les
        # etudes deja possedees en sont retirees : les reproposer a l'achat
        # serait au mieux inutile, au pire un double paiement.
        "catalogue": [
            _resume(p) for p in _en_ligne() if p.pk not in possedes
        ],
    })


@csrf_exempt
@require_http_methods(["POST"])
@espace("commander", ecriture="commander", interdit_en_assistance=True)
def acheter_un_produit(
    request: HttpRequest, membre: MembreOrganisation, organisation: Organisation
) -> HttpResponse:
    """Ouvre le paiement d'une etude de boutique, depuis l'espace.

    L'organisation voyage jusqu'au prestataire et revient par les
    metadonnees : le rattachement se fait sur elle et non sur l'adresse, que
    le prestataire laisse modifier sur sa page de paiement.
    """
    from paiement import stripe_api  # noqa: PLC0415

    from .vues_boutique import _en_ligne  # noqa: PLC0415

    trop = _trop_d_ouvertures(organisation)
    if trop is not None:
        return trop

    slug = str(_corps(request).get("produit") or "").strip()
    produit = _en_ligne().filter(slug=slug).first()
    if produit is None:
        return _refus("Cette étude n'est pas disponible.", "produit_inconnu", 404)

    trop = _compter_l_ouverture(organisation)
    if trop is not None:
        return trop
    try:
        session = stripe_api.creer_paiement_de_produit(
            produit=produit,
            email=membre.customer.email,
            organisation=organisation,
        )
    except stripe_api.PaiementIndisponible as exc:
        _log.error(
            "Achat du produit %s impossible pour l'organisation %s : %s",
            slug, organisation.id, exc,
        )
        return _refus(str(exc), "paiement_indisponible", 503)

    # La MEME fonction que l'achat depuis la page publique. Elle notait ici
    # `LIVRABLE` — l'achat d'une etude a PRODUIRE — et n'attachait pas le
    # produit : le suivi commercial melait donc deux paniers qui ne se
    # relancent pas de la meme facon, et ne disait pas laquelle des neuf etudes
    # avait ete abandonnee (regle 5).
    from paiement import boutique as remise  # noqa: PLC0415

    remise.noter_la_tentative(
        session=session,
        produit=produit,
        email=membre.customer.email,
        organisation=organisation,
    )
    return JsonResponse({"adresse": session.adresse}, status=200)


# ── Formations ───────────────────────────────────────────────────────────────

#: Durée de vie du lien signé vers le document d'une leçon, en secondes.
#:
#: Une heure, et non le repli d'une semaine de `signatures` : le lien est
#: recalculé à CHAQUE lecture de `mes_formations`, il n'a donc à tenir que le
#: temps d'une séance. Un lien d'une semaine, copié dans un message, donnerait
#: le support de cours à qui n'a rien payé pendant sept jours.
VIE_DU_LIEN_DE_LECON_S = 3600


def _lecon_achetee(position: int, lecon: Any, *, terminee: bool) -> dict[str, Any]:
    """Une leçon telle que l'acheteur la lit — contenu payant compris.

    Écrite clé par clé, comme la fiche publique : sérialiser le modèle
    publierait d'office le prochain champ ajouté.
    """
    from evkha import signatures  # noqa: PLC0415 — évite un cycle à l'import

    fichier = lecon.fichier
    return {
        "id": str(lecon.id),
        "rang": position,
        "titre": lecon.titre,
        "nature": lecon.nature,
        "duree_minutes": lecon.duree_minutes,
        "adresse_video": lecon.adresse_video,
        "texte": lecon.texte,
        # Signé, ABSOLU, jamais stocké : `/media/` est servi par un autre
        # domaine que l'espace, et un chemin relatif y rendrait la page de
        # l'application à la place du document.
        "fichier": (
            signatures.lien_absolu(fichier.name, duree_s=VIE_DU_LIEN_DE_LECON_S)
            if fichier
            else ""
        ),
        "fichier_nom": fichier.name.rsplit("/", 1)[-1] if fichier else "",
        # Pour CET élève : deux collaborateurs d'un même cabinet n'avancent
        # pas du même pas.
        "terminee": terminee,
    }


@require_http_methods(["GET"])
@espace()
def mes_formations(
    request: HttpRequest, membre: MembreOrganisation, organisation: Organisation
) -> HttpResponse:
    """Les formations ACHETÉES par cette organisation, avec leurs leçons.

    **C'est le seul endroit qui rend le contenu payant** — l'adresse d'une
    vidéo, le texte d'une leçon, son document. Ce qui en donne le droit est
    un `AchatFormation` de l'organisation du compte dont l'accès est OUVERT,
    et rien d'autre : la requête part de l'achat, jamais de la formation. Il
    n'existe donc aucun paramètre par lequel demander la formation d'un autre.

    Le verdict d'accès n'est pas rendu ici : c'est
    `AchatFormation.etat_de_l_acces`. Trois cas :

    - **ouvert** : le programme, contenu compris ;
    - **échu** (`acces_jusqu_au` dépassé) : la formation reste LISTÉE, avec
      son état et sa date, mais `modules` est vide — cette réponse ne rend
      plus le programme ;
    - **retiré** depuis l'administration : la formation ne figure plus du
      tout, comme avant.

    Ce que fermer l'accès ne reprend PAS : une vidéo est hébergée ailleurs,
    et son adresse, une fois lue, reste lisible par qui l'a notée ; un
    document déjà téléchargé reste sur son disque. La plateforme cesse de
    DONNER le contenu, elle ne le retire de nulle part.

    ## Les séances

    Une séance terminée AVANT l'achat n'est pas montrée (sauf si la personne
    l'a signée) : l'élève n'y était pas inscrit. `signable` dit si CETTE
    personne peut signer MAINTENANT, et `signature_jusqu_au` jusqu'à quand —
    calculés par `catalog.suivi`, les règles mêmes du refus : l'écran ne
    recalcule rien.

    Une formation mise HORS LIGNE après l'achat reste lisible : la requête ne
    regarde pas `en_ligne`. Ce qui est payé reste à qui l'a payé.

    Modules et leçons RETIRÉS n'y figurent pas, et `rang` est la place dans
    le programme affiché, de 1 à n — comme sur la page publique.

    `progression`, `terminee` et `signee_le` sont ceux de la PERSONNE
    connectée, pas de son organisation. La progression sort de
    `catalog.suivi.progression`, la fonction que lit aussi l'administration.

    Six requêtes quel que soit le nombre de formations.
    """
    from django.db.models import Prefetch  # noqa: PLC0415

    from catalog import formations as regles  # noqa: PLC0415
    from catalog import suivi  # noqa: PLC0415
    from catalog.models import (  # noqa: PLC0415
        AchatFormation,
        Emargement,
        EtatDeLAcces,
        SeanceEnPresentiel,
        SuiviDeLecon,
    )

    eleve = membre.customer
    en_assistance = getattr(request, "assistance", None) is not False
    achats = list(
        # `revoque_le` nul : un accès RETIRÉ depuis l'administration ne rend
        # plus rien, sans que la ligne de l'achat soit effacée.
        AchatFormation.objects.filter(
            organisation=organisation, revoque_le__isnull=True
        )
        .select_related("formation")
        .prefetch_related(
            Prefetch("formation__modules", queryset=regles.programme_de_l_acheteur()),
            Prefetch(
                "formation__seances",
                queryset=SeanceEnPresentiel.objects.order_by("debut", "created_at"),
            ),
        )
        .order_by("-created_at")
    )

    terminees: dict[Any, set[Any]] = {}
    for achat_id, lecon_id in SuiviDeLecon.objects.filter(
        achat__in=achats, eleve=eleve, terminee_le__isnull=False
    ).values_list("achat_id", "lecon_id"):
        terminees.setdefault(achat_id, set()).add(lecon_id)
    # Une personne signe une séance une fois, quel que soit l'achat au titre
    # duquel elle l'a fait : on ne filtre donc pas sur l'achat.
    signees = dict(
        Emargement.objects.filter(
            eleve=eleve,
            seance__formation__in={achat.formation_id for achat in achats},
        ).values_list("seance_id", "signe_le")
    )

    def vue(achat: Any) -> dict[str, Any]:
        formation = achat.formation
        modules = list(formation.modules.all())
        faites = terminees.get(achat.id, set())
        # Le programme préchargé EST l'ensemble des leçons présentes
        # (`regles.programme_de_l_acheteur`) : c'est lui que l'on compte.
        avancee = suivi.progression(
            (lecon.id for module in modules for lecon in module.lecons.all()),
            faites,
        )
        etat = achat.etat_de_l_acces
        montrees = [
            seance
            for seance in formation.seances.all()
            if seance.id in signees
            or not suivi.seance_d_avant_l_achat(seance, achat)
        ]
        return {
            "slug": formation.slug,
            "titre": formation.titre,
            "sous_titre": formation.sous_titre,
            "accroche": formation.accroche,
            "image": regles.adresse_de_l_image(formation),
            "duree_heures": formation.duree_heures,
            "heures_de_coaching": formation.heures_de_coaching,
            "achetee_le": achat.created_at.isoformat(),
            # « ouvert » ou « echu » — un accès retiré n'arrive pas jusqu'ici.
            "acces": str(etat),
            # Le dernier jour d'accès, compris. `null` : sans limite.
            "acces_jusqu_au": (
                achat.acces_jusqu_au.isoformat() if achat.acces_jusqu_au else None
            ),
            "progression": avancee.en_dict(),
            "modules": [
                {
                    "rang": place,
                    "titre": module.titre,
                    "description": module.description,
                    "lecons": [
                        _lecon_achetee(numero, lecon, terminee=lecon.id in faites)
                        for numero, lecon in enumerate(module.lecons.all(), start=1)
                    ],
                }
                for place, module in enumerate(modules, start=1)
                # Un accès échu ne lit plus le programme. La garde est ICI,
                # sur le verdict de l'achat, et non dans l'écran.
            ] if etat == EtatDeLAcces.OUVERT else [],
            "seances": [
                {
                    "id": str(seance.id),
                    "intitule": seance.intitule,
                    "debut": seance.debut.isoformat(),
                    "duree_minutes": seance.duree_minutes,
                    "lieu": seance.lieu,
                    # `null` tant que CET élève n'a pas signé.
                    "signee_le": (
                        signees[seance.id].isoformat()
                        if seance.id in signees
                        else None
                    ),
                    # Une séance annulée reste affichée, et le dit : la
                    # faire disparaître laisserait l'élève se présenter.
                    "annulee_le": (
                        seance.annulee_le.isoformat() if seance.annulee_le else None
                    ),
                    # Peut-il signer MAINTENANT ? Jamais en assistance : la
                    # route le refuserait, le bouton ne doit pas le promettre.
                    "signable": not en_assistance
                    and suivi.signable_en_ligne(
                        seance, achat, deja_signee=seance.id in signees
                    ),
                    # La fin de la fenêtre de signature en ligne. `null` pour
                    # une séance annulée : elle ne se signera pas.
                    "signature_jusqu_au": (
                        None
                        if seance.annulee_le
                        else suivi.signature_en_ligne_jusqu_au(seance).isoformat()
                    ),
                }
                for seance in montrees
            ],
        }

    return JsonResponse({"formations": [vue(achat) for achat in achats]})


def _trace_refusee_en_assistance(request: HttpRequest) -> JsonResponse | None:
    """Une session d'assistance ne laisse AUCUNE trace de suivi au nom de l'élève.

    Une leçon « terminée » et une signature de présence sont des PREUVES, que
    la gérante montre à un auditeur. Un agent d'EVKHA entré pour dépanner
    n'est pas l'élève : s'il pouvait cocher une leçon ou signer une séance,
    la preuve ne prouverait plus rien.

    **Pourquoi la garde n'est pas `espace(interdit_en_assistance=True)`.** Ce
    drapeau du décorateur a UN sens, et un message qui le dit : « aucune
    dépense au nom du client ». `test_assistance_et_signalements` s'appuie
    dessus pour vérifier que les vues qui touchent au paiement le portent.
    Lui faire dire aussi « aucune preuve de suivi » demanderait un second
    message et brouillerait ce que le drapeau garantit. La garde est donc
    ici, appelée en TÊTE des deux vues.

    **Elle se ferme quand elle ne sait pas.** `request.assistance` est posé
    par le décorateur `espace`. S'il manque — une vue appelée sans lui, un
    décorateur réordonné —, on ne sait pas qui parle : on REFUSE. Un repli à
    « faux » ouvrirait la porte précisément quand le contrôle n'a pas tourné
    (règle 1).
    """
    if getattr(request, "assistance", None) is False:
        return None
    return _refus(
        "Une session d'assistance ne peut ni noter une leçon ni signer une "
        "présence à la place de l'élève.",
        "assistance_sans_trace",
        403,
    )


@csrf_exempt
@require_http_methods(["POST"])
# Sans rôle, et c'est voulu : ce que cette vue écrit n'est pas une donnée de
# l'organisation, c'est « CETTE personne a ouvert / terminé cette leçon ».
# Un compte « Lecture seule » est un élève comme un autre.
@espace()
def suivre_une_lecon(
    request: HttpRequest,
    membre: MembreOrganisation,
    organisation: Organisation,
    lecon_id: str,
) -> HttpResponse:
    """Note que l'élève a ouvert une leçon (`ouverte`), ou l'a terminée (`terminee`).

    ## Ce qui donne le droit d'écrire ici

    Un achat de SON organisation, à l'accès OUVERT, sur la formation de cette
    leçon. La leçon est cherchée parmi les leçons PRÉSENTES, puis l'achat dans
    l'organisation du membre : une leçon d'une formation qu'il n'a pas
    achetée, une leçon retirée et un identifiant inventé rendent le MÊME 404
    — dire « cette leçon n'est pas à vous » confirmerait qu'elle existe.

    Un accès échu, lui, est dit franchement (403 `acces_echu`) : la formation
    est dans sa liste, il sait qu'elle existe.

    ## Ce qui est écrit

    Une ligne par élève, achat et leçon — la sienne, jamais celle d'un
    collègue : l'élève est la personne de la session, aucun paramètre ne le
    désigne.
    """
    from catalog import formations as regles  # noqa: PLC0415
    from catalog import suivi  # noqa: PLC0415
    from catalog.models import SuiviDeLecon  # noqa: PLC0415

    refus = _trace_refusee_en_assistance(request)
    if refus is not None:
        return refus

    introuvable = _refus("Cette leçon est introuvable.", "lecon_inconnue", 404)
    identifiant = suivi.identifiant_lu(lecon_id)
    lecon = (
        regles.lecons_presentes()
        .filter(pk=identifiant)
        .select_related("module")
        .first()
        if identifiant is not None
        else None
    )
    if lecon is None:
        return introuvable
    achat = suivi.achat_non_retire(organisation, lecon.module.formation_id)
    if achat is None:
        return introuvable
    try:
        suivi.exiger_un_acces_ouvert(achat)
    except regles.Refus as echu:
        return _refus(echu.message, echu.code, echu.statut)

    charge = _corps(request)
    ouverte, terminee = charge.get("ouverte"), charge.get("terminee")
    # Des booléens JSON, et rien d'autre : lire « non » ou 0 comme un oui
    # écrirait une preuve que personne n'a donnée.
    if (
        ("ouverte" in charge and ouverte is not True)
        or ("terminee" in charge and not isinstance(terminee, bool))
        or not ({"ouverte", "terminee"} & set(charge))
    ):
        return _refus(
            "Indiquez « ouverte » : true, ou « terminee » : true ou false.",
            "geste_illisible",
            400,
        )

    trace = suivi.noter_une_lecon(
        achat, membre.customer, lecon,
        terminee=terminee if isinstance(terminee, bool) else None,
    )
    faites = set(
        SuiviDeLecon.objects.filter(
            achat=achat, eleve=membre.customer, terminee_le__isnull=False
        ).values_list("lecon_id", flat=True)
    )
    return JsonResponse({
        "lecon": {
            "id": str(lecon.id),
            "terminee": trace.terminee_le is not None,
            "terminee_le": (
                trace.terminee_le.isoformat() if trace.terminee_le else None
            ),
            "premiere_ouverture_le": trace.premiere_ouverture_le.isoformat(),
            "derniere_ouverture_le": trace.derniere_ouverture_le.isoformat(),
        },
        "formation": achat.formation.slug,
        "progression": suivi.progression(
            suivi.ids_des_lecons_presentes(achat.formation_id), faites
        ).en_dict(),
    })


@csrf_exempt
@require_http_methods(["POST"])
# Sans rôle, pour la raison écrite sur `suivre_une_lecon` : on signe SA
# présence, pas au nom de la maison.
@espace()
def signer_sa_presence(
    request: HttpRequest,
    membre: MembreOrganisation,
    organisation: Organisation,
    seance_id: str,
) -> HttpResponse:
    """L'élève signe sa présence à une séance : il tape son nom, on horodate.

    La séance doit être celle d'une formation que SON organisation tient par
    un achat non retiré — sinon 404, le même que pour une séance inventée.
    Un accès ÉCHU signe encore : la durée d'accès borne la lecture du
    programme en ligne, pas la présence en salle (et la feuille d'émargement
    de l'administration liste les mêmes personnes).

    Les règles sont dans `catalog.suivi.signer` : une séance annulée ne se
    signe plus, une séance à venir pas encore, et une signature posée ne se
    refait pas (409 `deja_signe`). L'adresse d'où part la signature est
    gardée avec elle.
    """
    from catalog import formations as regles  # noqa: PLC0415
    from catalog import suivi  # noqa: PLC0415
    from catalog.models import ModeDEmargement, SeanceEnPresentiel  # noqa: PLC0415

    refus = _trace_refusee_en_assistance(request)
    if refus is not None:
        return refus

    introuvable = _refus("Cette séance est introuvable.", "seance_inconnue", 404)
    identifiant = suivi.identifiant_lu(seance_id)
    seance = (
        SeanceEnPresentiel.objects.filter(pk=identifiant).first()
        if identifiant is not None
        else None
    )
    if seance is None:
        return introuvable
    achat = suivi.achat_non_retire(organisation, seance.formation_id)
    if achat is None:
        return introuvable

    try:
        emargement = suivi.signer(
            seance.pk,
            achat=achat,
            eleve=membre.customer,
            nom=suivi.nom_signe(_corps(request).get("nom")),
            mode=ModeDEmargement.EN_LIGNE,
            adresse_ip=suivi.adresse_ip_lisible(limitation.adresse_client(request)),
        )
    except regles.Refus as non:
        return _refus(non.message, non.code, non.statut)
    return JsonResponse(
        {
            "emargement": {
                "seance_id": str(seance.id),
                **suivi.vue_emargement(emargement),
            }
        },
        status=201,
    )


@csrf_exempt
@require_http_methods(["POST"])
@espace("commander", ecriture="commander", interdit_en_assistance=True)
def acheter_une_formation(
    request: HttpRequest, membre: MembreOrganisation, organisation: Organisation
) -> HttpResponse:
    """Ouvre le paiement d'une formation, depuis l'espace.

    Mêmes droits et même interdiction en assistance que `acheter_un_produit` :
    c'est de l'argent demandé au prestataire au nom du client.

    L'organisation voyage jusqu'au prestataire et revient par les
    métadonnées : le rattachement se fait sur elle, pas sur l'adresse.

    Une formation DÉJÀ achetée est refusée ici, avant le paiement. C'est le
    seul chemin où on le sait à temps — sur la page publique, l'acheteur n'est
    personne tant qu'il n'a pas payé, et un second paiement y est rattrapé
    après coup (`paiement.formations.livrer_la_formation` ouvre un incident
    pour le remboursement).
    """
    from paiement import formations as remise  # noqa: PLC0415
    from paiement import stripe_api  # noqa: PLC0415

    from catalog import formations as regles  # noqa: PLC0415
    from catalog import suivi  # noqa: PLC0415

    trop = _trop_d_ouvertures(organisation)
    if trop is not None:
        return trop

    brut = _corps(request).get("formation")
    slug = brut.strip() if isinstance(brut, str) else ""
    try:
        formation = regles.a_vendre(slug)
    except regles.Refus as refus:
        return _refus(refus.message, refus.code, refus.statut)

    # Parmi les achats qui DONNENT ACCÈS — et le verdict est celui de
    # l'achat (`etat_de_l_acces`), pas la seule absence de retrait. Un achat
    # révoqué ne bloque pas le rachat ; un achat ÉCHU non plus (audit du
    # 20/11/2026) : il répondait « vous avez déjà cette formation » à qui ne
    # pouvait plus la lire, sans aucun moyen de la reprendre. La livraison
    # clôt alors l'ancien achat et en ouvre un neuf
    # (`paiement.formations._clore_l_acces_echu`).
    detenu = suivi.achat_non_retire(organisation, formation.pk)
    if detenu is not None and detenu.donne_acces:
        # « Mes formations » : le nom de l'entrée du menu, tel qu'on le lit.
        return _refus(
            "Vous avez déjà cette formation : elle est dans votre espace, dans "
            "« Mes formations ».",
            "formation_deja_achetee",
            409,
        )

    trop = _compter_l_ouverture(organisation)
    if trop is not None:
        return trop
    try:
        session = stripe_api.creer_paiement_de_formation(
            formation=formation,
            email=membre.customer.email,
            organisation=organisation,
        )
    except stripe_api.PaiementIndisponible as exc:
        _log.error(
            "Achat de la formation %s impossible pour l'organisation %s : %s",
            slug, organisation.id, exc,
        )
        return _refus(str(exc), "paiement_indisponible", 503)

    remise.noter_la_tentative(
        session=session,
        formation=formation,
        email=membre.customer.email,
        organisation=organisation,
    )
    return JsonResponse({"adresse": session.adresse}, status=200)
