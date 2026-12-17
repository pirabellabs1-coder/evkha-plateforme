"""La boutique : catalogue public, fiche produit, achat et remise.

Separee de `vues_publiques` pour la meme raison que celle-ci l'est de
`vues_espace` : ce qui est ouvert doit se voir au premier coup d'oeil dans
l'arborescence, pas se decouvrir en lisant les decorateurs.

Un produit de boutique est une etude DEJA REDIGEE. Le paiement n'ouvre aucune
production : il ouvre un acces a un fichier.
"""
from __future__ import annotations

import json
import logging
from typing import Any

from django.http import HttpRequest, HttpResponse, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from catalog.models import ProduitBoutique

from . import authentification, filigrane, limitation, retours

_log = logging.getLogger(__name__)

#: Paiements ouverts par adresse IP et par heure. Plus large que les
#: inscriptions : quelqu'un qui hesite entre deux etudes en ouvre
#: legitimement plusieurs. Le plafond ne protege que d'un script.
ACHATS_PAR_HEURE = limitation.Plafond("boutique", maximum=20, fenetre_s=3600)

#: Nombre d'etudes proches proposees en bas d'une fiche.
PRODUITS_PROCHES = 3


def _refus(message: str, code: str, statut: int = 400) -> HttpResponse:
    return JsonResponse({"erreur": message, "code": code}, status=statut)


def _url(fichier: Any) -> str:
    """Adresse d'un fichier public — image ou extrait — ou chaine vide.

    L'image de couverture et l'extrait sont PUBLICS : ils servent a vendre.
    Le document achete, lui, ne passe jamais par ici (voir `vues_espace`).

    ABSOLUE : la page qui l'affiche est servie par `app2.evkha.fr`, `/media/`
    par `api2.evkha.fr`, et le proxy du frontend ne couvre que `/api/`.
    """
    from evkha import signatures  # noqa: PLC0415 — evite un cycle a l'import

    try:
        return signatures.absolu(fichier.url) if fichier else ""
    except ValueError:
        return ""


def _resume(produit: ProduitBoutique) -> dict[str, Any]:
    """Ce que la GRILLE affiche. Volontairement court."""
    return {
        "slug": produit.slug,
        "titre": produit.titre,
        "theme": produit.theme,
        "prix_cents": produit.prix_cents,
        "devise": produit.devise,
        "pages": produit.nombre_de_pages,
        "mise_a_jour": (
            produit.mise_a_jour_le.isoformat() if produit.mise_a_jour_le else ""
        ),
        "image": _url(produit.image),
        # La note voyage avec la grille : une carte qui la tait oblige a
        # ouvrir chaque fiche pour comparer.
        "note": produit.note_moyenne,
        "nombre_d_avis": produit.nombre_d_avis,
    }


def _fiche(produit: ProduitBoutique) -> dict[str, Any]:
    """Ce que la FICHE affiche, en plus du resume."""
    return {
        **_resume(produit),
        "description": produit.description,
        # Le sommaire est saisi une ligne par entree : on le rend en liste
        # plutot que de laisser la page decouper un texte, ce qui ferait deux
        # avis sur ce qu'est une ligne.
        "sommaire": [
            ligne.strip()
            for ligne in produit.sommaire.splitlines()
            if ligne.strip()
        ],
        # L'apercu est FABRIQUE a la demande depuis le document vendu : il n'y
        # a pas de fichier a televerser, donc pas d'adresse a stocker. La page
        # recoit l'adresse de la vue qui le decoupe.
        "apercu": (
            {
                "pages": produit.apercu_pages,
                "adresse": f"/api/public/boutique/{produit.slug}/apercu/",
            }
            if produit.apercu_actif and produit.fichier
            else None
        ),
        "editable": bool(produit.fichier_editable),
        "avis": [
            {
                "auteur": avis.auteur,
                "qualite": avis.qualite,
                "note": avis.note,
                "texte": avis.texte,
                "date": avis.created_at.date().isoformat(),
            }
            # Les avis NON PUBLIES sont ecartes ici et non par la requete :
            # `note_moyenne` filtre deja en Python sur la meme collection
            # prechargee, et deux filtres ecrits differemment finiraient par
            # ne plus dire la meme chose (regle 5).
            for avis in produit.avis.all()
            if avis.publie
        ],
    }


def _en_ligne() -> Any:
    """Les produits reellement vendables.

    `en_ligne` seul ne suffit pas : une fiche publiee sans fichier ou sans
    prix encaisserait sans rien remettre, ou ouvrirait un paiement de zero.
    Le filtre porte donc sur les DEUX conditions, ici et nulle part ailleurs.
    """
    return (
        ProduitBoutique.objects.filter(en_ligne=True, prix_cents__gt=0)
        .exclude(fichier="")
        .prefetch_related("avis")
        .order_by("rang", "titre")
    )


#: Avis mis en avant sur la page de la boutique, toutes etudes confondues.
AVIS_A_LA_UNE = 3


def catalogue_en_vente() -> dict[str, Any]:
    """La grille de la boutique, ses themes, et quelques avis.

    Les avis remontent ICI et pas seulement sur les fiches : le visiteur qui
    arrive sur la boutique n'a encore choisi aucune etude, et c'est a ce
    moment-la qu'il decide si la maison est serieuse. Les lui reserver pour
    apres le clic, c'est les montrer a qui est deja convaincu.

    Ils sont pris sur l'ensemble du catalogue en ligne, du plus recent au plus
    ancien, et chacun porte le titre de l'etude dont il parle — un temoignage
    sans son objet ne veut rien dire.
    """
    produits = list(_en_ligne())
    themes = sorted({p.theme for p in produits if p.theme})

    # UN SEUL avis par etude. Sans cette contrainte, trois cartes cote a cote
    # parlaient deux fois de la meme etude — le lecteur en deduit qu'il n'y a
    # que celle-la, ce qui est l'inverse de l'effet cherche. Le plus recent de
    # chaque etude, puis les plus recents de l'ensemble.
    meilleurs = []
    for produit in produits:
        lisibles = [
            avis
            for avis in produit.avis.all()
            # Un avis sans texte ne temoigne de rien : il ne porte qu'une note,
            # deja comptee dans la moyenne de sa carte.
            if avis.publie and avis.texte.strip()
        ]
        if not lisibles:
            continue
        # Le MIEUX NOTE de l'etude, le plus recent a egalite. C'est un choix
        # editorial, et il s'assume : ce bloc est une vitrine, pas la liste des
        # avis. La liste complete — bonnes notes ET moins bonnes — est sur la
        # fiche de chaque etude, ou elle decide de l'achat.
        meilleurs.append(
            max(lisibles, key=lambda avis: (avis.note, avis.created_at))
        )

    a_la_une = [
        {
            "auteur": avis.auteur,
            "qualite": avis.qualite,
            "note": avis.note,
            "texte": avis.texte,
            "date": avis.created_at.date().isoformat(),
            "etude": avis.produit.titre,
            "slug": avis.produit.slug,
        }
        for avis in sorted(
            meilleurs, key=lambda avis: (avis.note, avis.created_at), reverse=True
        )[:AVIS_A_LA_UNE]
    ]

    return {
        "produits": [_resume(p) for p in produits],
        "themes": themes,
        "avis": a_la_une,
    }


@require_GET
def catalogue(request: HttpRequest) -> HttpResponse:
    return JsonResponse(catalogue_en_vente())


def etudes_proches(produit: ProduitBoutique) -> list[ProduitBoutique]:
    """Les etudes proposees en bas d'une fiche — lues par la fiche de l'API
    ET par la page ecrite pour les robots (`pages_boutique`), qui ne doivent
    pas en proposer de differentes (regle 5)."""
    proches = _en_ligne().exclude(pk=produit.pk)
    if produit.theme:
        memes = list(proches.filter(theme=produit.theme)[:PRODUITS_PROCHES])
    else:
        memes = []
    # Un theme trop etroit ne doit pas laisser la fiche sans suggestion : on
    # complete avec le reste du catalogue.
    if len(memes) < PRODUITS_PROCHES:
        deja = {p.pk for p in memes}
        for autre in proches:
            if autre.pk not in deja:
                memes.append(autre)
            if len(memes) >= PRODUITS_PROCHES:
                break
    return memes[:PRODUITS_PROCHES]


@require_GET
def fiche(request: HttpRequest, slug: str) -> HttpResponse:
    """Une fiche produit, et les etudes proches.

    Les etudes proches se calculent par THEME. Demander a la cliente de relier
    les produits a la main serait un travail a refaire a chaque ajout au
    catalogue — et le premier oublie ferait une fiche sans suggestion.
    """
    produit = _en_ligne().filter(slug=slug).first()
    if produit is None:
        return _refus("Cette étude n'est pas disponible.", "produit_inconnu", 404)

    return JsonResponse({
        "produit": _fiche(produit),
        "proches": [_resume(p) for p in etudes_proches(produit)],
    })


#: Plafond du decoupage. Un apercu qui montrerait vingt pages d'une etude qui
#: en compte trente ne serait plus un apercu — et le plafond doit vivre dans le
#: code, pas dans une saisie : personne ne se releve la nuit pour verifier que
#: la cliente n'a pas tape 200.
APERCU_PAGES_MAX = 10

#: Part maximale du document qu'un apercu peut montrer. La borne qui compte
#: vraiment : dix pages d'une etude de douze, c'est l'etude.
APERCU_PART_MAX = 0.4


@require_GET
def apercu(request: HttpRequest, slug: str) -> HttpResponse:
    """Les premieres pages du document vendu, decoupees a la demande.

    ## Pourquoi decouper plutot que televerser

    Un extrait a deposer est un fichier a fabriquer, a nommer, a re-deposer a
    chaque mise a jour de l'etude — et a oublier. Le jour ou l'etude est
    corrigee, l'extrait ment sans que rien ne le signale. Ici l'apercu SUIT le
    document : il n'existe pas independamment de lui.

    ## Ce que cette vue ne doit surtout pas faire

    Servir le document entier. Le fichier vendu est lu ICI, cote serveur, et
    seules les premieres pages repartent. Le navigateur ne recoit jamais
    l'adresse du document complet, qui reste sous `/media/boutique/`, signee.

    Le nombre de pages est borne DEUX FOIS : un plafond absolu, et une part du
    document. Dix pages sur douze ne seraient plus un apercu.

    ## Le filigrane, et pourquoi son echec ferme l'apercu

    Chaque page repart marquee (`filigrane.poser`). Sans marque, ces pages sont
    un extrait propre, indiscernable du document achete : elles se transmettent
    et rien n'y dit d'ou elles viennent ni qu'il en manque le reste.

    Si la composition echoue, on REFUSE l'apercu. Servir des pages nues
    « faute de mieux » serait exactement la faute que cette vue refuse deja
    plus haut sur le document entier — et la seule ou personne ne s'en
    apercevrait, puisque le resultat aurait l'air normal.
    """
    from io import BytesIO  # noqa: PLC0415

    produit = _en_ligne().filter(slug=slug).first()
    if produit is None or not produit.apercu_actif or not produit.fichier:
        return _refus("Aucun aperçu n'est disponible.", "apercu_indisponible", 404)

    try:
        from pypdf import PdfReader, PdfWriter  # noqa: PLC0415

        with produit.fichier.open("rb") as source:
            lecteur = PdfReader(BytesIO(source.read()))
        total = len(lecteur.pages)
        if total == 0:
            raise ValueError("document sans page")

        combien = min(
            int(produit.apercu_pages or 1),
            APERCU_PAGES_MAX,
            max(1, int(total * APERCU_PART_MAX)),
            total,
        )
        redacteur = PdfWriter()
        for numero in range(combien):
            redacteur.add_page(lecteur.pages[numero])
        # Sur les pages du REDACTEUR et non sur celles du lecteur : ce sont
        # celles qui partent, et marquer la source laisserait le document
        # d'origine modifie en memoire pour la suite de la requete.
        filigrane.poser(list(redacteur.pages))
        tampon = BytesIO()
        redacteur.write(tampon)
    except filigrane.FiligraneImpossible:
        # Distingue de la lecture ratee : le document, lui, est bon. Refuser
        # quand meme — un apercu sans filigrane est precisement ce qu'on ne
        # veut pas laisser sortir, et il aurait l'air normal.
        _log.exception("Filigrane impossible, apercu refuse pour %s", slug)
        return _refus("Aucun aperçu n'est disponible.", "apercu_indisponible", 404)
    except Exception:
        # Un document illisible ou qui n'est pas un PDF : on refuse, et on le
        # dit dans les journaux. Rendre le fichier entier « faute de mieux »
        # donnerait l'etude a qui demande l'apercu.
        _log.exception("Apercu impossible pour %s", slug)
        return _refus("Aucun aperçu n'est disponible.", "apercu_indisponible", 404)

    reponse = HttpResponse(tampon.getvalue(), content_type="application/pdf")
    # `inline` : un apercu se feuillette dans l'onglet, il ne se telecharge pas.
    reponse["Content-Disposition"] = f'inline; filename="apercu-{produit.slug}.pdf"'
    reponse["X-Content-Type-Options"] = "nosniff"
    reponse["X-Apercu-Pages"] = str(combien)
    return reponse


@csrf_exempt
@require_POST
def acheter(request: HttpRequest) -> HttpResponse:
    """Ouvre le paiement d'un produit, sans compte prealable.

    Rien de ce que le navigateur envoie ne fixe le prix : on ne lit qu'un
    slug, et le montant est celui du produit.
    """
    from paiement import stripe_api  # noqa: PLC0415

    try:
        charge = json.loads(request.body or b"{}")
    except json.JSONDecodeError:
        return _refus("Requête illisible.", "corps_invalide")
    if not isinstance(charge, dict):
        return _refus("Requête illisible.", "corps_invalide")

    adresse_ip = limitation.adresse_client(request)
    if limitation.depasse(ACHATS_PAR_HEURE, adresse_ip):
        return _trop_de_paiements()

    slug = str(charge.get("produit") or "").strip()
    produit = _en_ligne().filter(slug=slug).first()
    if produit is None:
        return _refus("Cette étude n'est pas disponible.", "produit_inconnu", 404)

    # Écartée si ce n'est pas une adresse : même garde que les formations et
    # l'étude à l'unité (`vues_formations._adresse_saisie`).
    from .vues_formations import _adresse_saisie  # noqa: PLC0415

    email = _adresse_saisie(charge.get("email"))

    # Même défaut que `vues_publiques.acheter` : le plafond était lu, jamais
    # compté (audit du 19/11/2026). Et il est compté AVANT l'appel au
    # prestataire : après, il ne voyait ni les ouvertures refusées, ni les
    # requêtes parties ensemble (audit du 20/11/2026).
    # Compté et jugé d'un seul geste (`limitation.compter`) : lu puis compté,
    # le plafond laissait passer une salve de requêtes parties ensemble.
    if not limitation.compter(ACHATS_PAR_HEURE, adresse_ip):
        return _trop_de_paiements()

    try:
        session = stripe_api.creer_paiement_de_produit(produit=produit, email=email)
    except stripe_api.PaiementIndisponible as refus:
        _log.error("Achat du produit %s impossible : %s", produit.slug, refus)
        return _refus(str(refus), "paiement_indisponible", 503)

    # Le panier est note AVANT que la personne ne parte payer. C'est tout
    # l'interet : celui qui n'aboutit pas est justement celui qu'on veut voir.
    from paiement import boutique as remise  # noqa: PLC0415

    remise.noter_la_tentative(session=session, produit=produit, email=email)
    return JsonResponse({"adresse": session.adresse})


@csrf_exempt
@require_POST
def retour(request: HttpRequest) -> HttpResponse:
    """L'acheteur revient du paiement : on vérifie, on livre, on ouvre l'accès.

    On n'attend PAS le webhook. Stripe redirige le navigateur et poste son
    événement en parallèle, sans ordre garanti. Le traitement est idempotent :
    celui des deux qui arrive d'abord livre, l'autre ne fait rien.

    L'identifiant de session ne prouve rien par lui-même — il arrive par
    l'adresse de retour, donc de l'extérieur. C'est le prestataire qui dit si
    elle est payée, et `livrer_le_produit` refuse tout ce qui ne l'est pas.
    """
    from paiement import boutique as remise  # noqa: PLC0415
    from paiement import stripe_api  # noqa: PLC0415
    from paiement.achats import reference_abregee  # noqa: PLC0415

    # Plafond, corps, FORME de l'identifiant : la garde commune aux trois
    # pages de retour, avant tout appel au prestataire (`retours`).
    try:
        identifiant = retours.session_presentee(request)
    except retours.Refus as refus:
        return _refus(refus.message, refus.code, refus.statut)

    try:
        session = stripe_api.relire_la_session(identifiant)
    except stripe_api.PaiementIndisponible as refus:
        return _refus(str(refus), "session_illisible", 503)

    if not remise.est_un_achat_de_produit(session):
        return _refus("Ce paiement ne concerne pas la boutique.", "achat_autre", 409)

    # Un paiement en attente de la banque, ou jamais terminé, n'est pas un
    # paiement « reçu mais inexploitable » (`retours.refus_si_non_encaisse`).
    attente = retours.refus_si_non_encaisse(session)
    if attente is not None:
        return _refus(attente.message, attente.code, attente.statut)

    try:
        resultat = remise.livrer_le_produit(session)
    except remise.AchatInexploitable as refus:
        _log.error(
            "Retour de boutique inexploitable (%s) : %s",
            reference_abregee(identifiant), refus,
        )
        return _refus(
            "Votre paiement a bien été reçu, mais votre accès n'a pas pu être "
            "ouvert. Écrivez-nous à contact@evkha.fr, nous le faisons "
            "immédiatement.",
            "achat_inexploitable",
            409,
        )

    if resultat.nouveau:
        remise.prevenir_l_acheteur(resultat)

    # Le prestataire prouve qu'une carte a été encaissée — pas que le payeur
    # possède l'adresse qu'il a saisie. La session n'est ouverte ici que sur le
    # compte que CE paiement vient de créer, une seule fois
    # (`authentification.ouvrir_la_session_d_un_achat`). Les liens de
    # téléchargement, eux, sont ceux du fichier ACHETÉ : ils suivent le
    # paiement, pas le compte.
    #
    # Sans compte né de ce paiement — le rejeu d'une session déjà livrée à
    # quelqu'un qui avait un compte —, il n'y a rien à ouvrir.
    jeton_clair = (
        authentification.ouvrir_la_session_d_un_achat(resultat.compte, identifiant)
        if resultat.compte is not None
        else None
    )
    return JsonResponse({
        "jeton": jeton_clair,
        "connexion_requise": jeton_clair is None,
        "titre": resultat.produit.titre,
        "slug": resultat.produit.slug,
        "telechargement": remise.lien_de_telechargement(resultat.achat),
        "editable": remise.lien_de_telechargement(resultat.achat, editable=True),
    })


def _trop_de_paiements() -> HttpResponse:
    """Le refus d'une ouverture de paiement au-delà du plafond de l'adresse."""
    return _refus(
        "Trop de paiements ouverts depuis cette connexion. Réessayez dans "
        "une heure, ou écrivez-nous à contact@evkha.fr.",
        "trop_de_tentatives",
        429,
    )
