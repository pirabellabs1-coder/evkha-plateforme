"""Orchestration de la passe de vérification (lot 4).

Enchaîne les contrôles, agrège le rapport, et ouvre un incident quand le
livrable ne doit pas partir.

La passe ne répare rien. C'est délibéré : une réparation qui juge sur la même
évidence que le contrôle se donne raison toute seule (règle 9). Ce qu'elle
produit est un constat, destiné à un humain et au blocage de l'envoi.
"""
from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from pathlib import Path

from core.numbers import NUMBER_BODY, SPACE_CLASS, amounts_in

from ..models import GenerationJob
from ..rendu_word.assemblage import RapportAssemblage
from ..socle.schema import Socle
from ..socle.services import socle_verrouille
from . import controles, objet_des_chiffres
from .lecture import DocumentLu, lire_livrable
from .rapport import Anomalie, Gravite, RapportControle

_log = logging.getLogger(__name__)


def chiffres_du_brief(job: GenerationJob) -> list[float]:
    """Montants écrits par le client dans son brief.

    Ils sont légitimes dans le livrable sans figurer au socle : le client a le
    droit de citer son propre chiffre d'affaires. On réutilise l'extraction du
    dépôt plutôt que d'en écrire une seconde (règle 5).

    Les documents qu'il a déposés en font partie depuis qu'ils sont lus : un
    chiffre de son prévisionnel est aussi légitime qu'un chiffre de son brief,
    et le signaler « sans équivalent » ferait relire ce qui n'est pas faux
    (règle 2). Ils ne passent PAS par `_brief_free_text`, que le gate lit pour
    exiger que chaque montant du brief soit repris : un document de trente
    pages n'est pas une liste de valeurs à retrouver dans le livrable.
    """
    #
    # Des documents, on ne retient que les montants qui PORTENT une unité
    # monétaire. Quarante mille caractères de prévisionnel contiennent des
    # milliers de nombres nus — années, numéros, quantités : les admettre tous
    # donnait à un chiffre inventé de bonnes chances de tomber juste à 1 % près
    # (relecture du 11/09/2026).
    from core.numbers import AMOUNT_WITH_UNIT_RE, parse_amount, parse_number  # noqa: PLC0415

    from ..documents_client import texte_des_documents  # noqa: PLC0415
    from ..gate import _brief_free_text  # noqa: PLC0415

    des_documents = [
        montant
        for trouve in AMOUNT_WITH_UNIT_RE.finditer(texte_des_documents(job))
        if trouve.group(2)
        and (montant := parse_amount(trouve.group(1), trouve.group(2))) is not None
    ]
    # Les champs STRUCTURÉS du brief — `INVESTISSEMENT_TOTAL : 180 000 euros`,
    # `CA_PREVISIONNEL : An1 : 320 000 euros`. `_brief_free_text` ne lit que les
    # champs de texte libre, pour un autre usage (le gate exige d'y retrouver
    # chaque montant) : le contrôle disait donc « ni dans le brief » d'un
    # chiffre que la cliente avait écrit en toutes lettres (corpus du
    # 14/09/2026, étude `c7c6ba96`). Comme pour les documents, on ne retient ici
    # que les montants à unité, et les pourcentages.
    des_champs = [
        montant
        for trouve in AMOUNT_WITH_UNIT_RE.finditer(_brief_complet(job))
        if trouve.group(2)
        and (montant := parse_amount(trouve.group(1), trouve.group(2))) is not None
    ] + [
        valeur
        for trouve in _POURCENTAGE_DU_BRIEF.finditer(_brief_complet(job))
        if (valeur := parse_number(trouve.group(1))) is not None
    ]
    return [*amounts_in(_brief_free_text(job)), *des_documents, *des_champs]


#: Un pourcentage écrit par le client. Le nombre suit la règle commune des
#: milliers (`core.numbers`) : l'ancienne classe avalait les sauts de ligne, et
#: « Objectif 2026\n60 % » se lisait 202 660 % (relecture du lot 81).
_POURCENTAGE_DU_BRIEF = re.compile(
    rf"(?<![A-Za-z\d])({NUMBER_BODY}){SPACE_CLASS}*%"
)

#: Les devises de la zone franc : un montant en francs CFA ne se compare pas à un
#: montant en euros.
_ZONE_FRANC = frozenset({"fcfa", "xof", "xaf", "cfa"})


def famille_d_unite(unite: str) -> str:
    """La famille d'une unité : `%`, `cfa` ou `eur` (euros et leurs multiples)."""
    forme = unite.casefold().strip()
    if "%" in forme:
        return "%"
    return "cfa" if forme in _ZONE_FRANC else "eur"


def valeurs_du_client(job: GenerationJob) -> frozenset[tuple[float, str]]:
    """Les valeurs que le client écrit AVEC leur unité, en unités de base.

    Brief (texte libre et champs structurés) et documents déposés. Un nombre nu
    n'y entre pas : il ne dit pas ce qu'il compte. Business plan `7567ca2f`
    (15/09/2026) : « De l'ordre de 60 à 75 % de la rémunération nette » a reçu
    le motif « Le client donne ces valeurs SÉPARÉMENT », parce que 60 € et 75 €
    figuraient parmi les montants du client (règle 2).
    """
    from ..documents_client import texte_des_documents  # noqa: PLC0415
    from ..gate import _brief_free_text  # noqa: PLC0415

    return valeurs_avec_unite("\n\n".join(
        (_brief_free_text(job), _brief_complet(job), texte_des_documents(job))
    ))


def valeurs_avec_unite(texte: str) -> frozenset[tuple[float, str]]:
    """Les valeurs qu'un texte écrit AVEC leur unité, en unités de base.

    La lecture de `valeurs_du_client`, sortie pour servir aussi au texte d'un
    chapitre (`gate._check_fourchettes`) : une seule façon de lire « 12 € » ou
    « 33 % », pour le brief comme pour le document (règle 5).
    """
    from core.numbers import AMOUNT_WITH_UNIT_RE, parse_amount, parse_number  # noqa: PLC0415

    valeurs = {
        (round(montant, 2), famille_d_unite(trouve.group(2)))
        for trouve in AMOUNT_WITH_UNIT_RE.finditer(texte)
        if trouve.group(2)
        and (montant := parse_amount(trouve.group(1), trouve.group(2))) is not None
    }
    valeurs.update(
        (round(valeur, 2), "%")
        for trouve in _POURCENTAGE_DU_BRIEF.finditer(texte)
        if (valeur := parse_number(trouve.group(1))) is not None
    )
    return frozenset(valeurs)


def _brief_complet(job: GenerationJob) -> str:
    """Toutes les réponses du brief, champs structurés compris."""
    from intake.models import IntakeSubmission  # noqa: PLC0415

    submission = IntakeSubmission.objects.filter(order=job.order).first()
    if submission is None:
        return ""
    variables = submission.normalized_variables or {}
    return "\n".join(str(valeur) for valeur in variables.values() if valeur)


def verifier_document(
    document: DocumentLu,
    socle: Socle,
    *,
    deliverable_type: str,
    chapitres_attendus: Sequence[int] = (),
    chiffres_client: Sequence[float] = (),
    assemblage: RapportAssemblage | None = None,
) -> RapportControle:
    """Passe complète sur un document déjà lu. Ne touche à rien en base."""
    rapport = RapportControle()

    rapport.mesures = {
        "mots": document.mots,
        "part_en_tableaux": round(document.part_en_tableaux, 3),
        "mediane_paragraphe": document.mediane_paragraphe,
        "part_paragraphes_longs": round(document.part_paragraphes_longs, 3),
        "tableaux": document.tableaux,
        "images": document.images,
        "grandeurs_relevees": len(document.mesures),
    }

    rapport.controles_executes.append("integrite")
    rapport.ajouter(*controles.controler_integrite_du_document(
        document, chapitres_attendus
    ))

    rapport.controles_executes.append("chiffres_hors_socle")
    rapport.ajouter(*controles.controler_chiffres_hors_socle(
        document, socle, chiffres_client,
        valeurs_calculees=controles.valeurs_calculees_par_la_memoire(socle, deliverable_type),
    ))

    rapport.controles_executes.append("couverture_socle")
    rapport.ajouter(*controles.controler_couverture_du_socle(
        document, socle, deliverable_type,
        identifiants_en_figure=assemblage.identifiants_rendus if assemblage else (),
    ))

    rapport.controles_executes.append("hierarchie_marches")
    rapport.ajouter(*controles.controler_hierarchie_des_marches(
        document, socle,
        identifiants_en_figure=assemblage.identifiants_rendus if assemblage else (),
    ))

    # « Bien vérifier la cohérence des chiffres… il y a des erreurs dans les
    # calculs et pourcentages » (cliente, 11/08/2026). Une extrapolation est
    # légitime — le manuel l'autorise — mais une extrapolation FAUSSE ruine la
    # crédibilité de tout le document.
    rapport.controles_executes.append("calculs_annonces")
    rapport.ajouter(*controles.controler_les_calculs_annonces(document))

    rapport.controles_executes.append("densite")
    rapport.ajouter(*controles.controler_densite(document, deliverable_type))

    rapport.controles_executes.append("meta_discours")
    rapport.ajouter(*controles.controler_meta_discours(document))

    rapport.controles_executes.append("valeur_nulle")
    rapport.ajouter(*controles.controler_les_valeurs_nulles(document))

    if assemblage is not None:
        rapport.controles_executes.append("visuels")
        rapport.ajouter(*controles.controler_visuels(
            assemblage.graphiques_demandes,
            assemblage.graphiques_rendus,
            assemblage.graphiques_abandonnes,
            assemblage.graphiques_convertis,
        ))

    _mesurer_l_objet_des_chiffres(rapport, document)
    return rapport


def _mesurer_l_objet_des_chiffres(rapport: RapportControle, document: DocumentLu) -> None:
    """« Il reprend le même chiffre, mais pas la même destination » (cliente,
    29/10/2026). Voir `objet_des_chiffres`.

    Avertissement ou information, jamais blocage. Le GLISSEMENT de population
    (`CONTROLE_GLISSEMENT`) est dans `REPARABLES_PAR_CHAPITRE` depuis le
    31/10/2026 : il fait réécrire le chapitre fautif. L'objet changé et la
    répétition restent en mesure seule.

    En DERNIER, à dessein : l'incident de réserves et `restantes` de la
    relecture finale sont tronqués à quarante lignes dans l'ordre d'insertion,
    et ces signalements ne doivent pas en chasser ceux des contrôles établis.

    Effet sur la mesure du corpus, à savoir pour comparer avant et après : à
    partir du 29/10/2026, `autres_anomalies` (`mesure.py`) compte aussi ces
    signalements. Comparer deux mesures de part et d'autre de cette date sans
    les retirer, c'est changer d'instrument en cours de route.

    **Une panne de la mesure n'arrête pas la livraison** (porte qualité du
    29/10/2026). Une exception imprévue dans un contrôle qui ne fait que mesurer
    interromprait l'assemblage du document, donc l'envoi au client. Elle est
    journalisée et DITE dans le rapport — un contrôle qui n'a pas pu juger ne se
    tait pas (règle 1) — sans rendre le document non livrable.
    """
    rapport.controles_executes.append(objet_des_chiffres.CONTROLE)
    try:
        anomalies = objet_des_chiffres.controler_objet_des_chiffres(document)
    except Exception as erreur:  # noqa: BLE001 — une mesure en panne ne bloque pas un livrable
        _log.exception("Contrôle de l'objet des chiffres en échec")
        anomalies = [Anomalie(
            objet_des_chiffres.CONTROLE, Gravite.INFORMATION,
            f"Mesure impossible ({type(erreur).__name__}) : l'objet des chiffres "
            "n'a pas été contrôlé sur ce document.",
        )]
    rapport.ajouter(*anomalies)


def verifier_document_sans_socle(document: DocumentLu) -> RapportControle:
    """Les contrôles du lot 4 qui ne demandent PAS de socle.

    Quatre des six en demandent un — chiffres hors socle, couverture, hiérarchie
    des marchés, visuels — et ne peuvent donc rien dire du business plan ni de
    la stratégie, qui tournent sur le moteur hérité. Les deux autres, si :
    l'intégrité du fichier et sa densité. Ce sont précisément ceux qui ont
    attrapé les désastres de ce projet — un compte de résultat vidé de ses
    lignes, un document sans prose.

    Ne pas les exécuter faute de socle revenait à livrer sans aucun contrôle de
    contenu deux produits sur quatre.

    **Le contrôle de présence des chapitres est délibérément écarté ici.** Il
    cherche le marqueur écrit par le rendu Word (« CHAPITRE 07 ») ; la chaîne
    HTML titre autrement, et mesuré sur un vrai rendu il déclarait absents deux
    chapitres présents — un motif introuvable par le lecteur, ce qui est pire
    qu'absent (règle 2). Cette vérité a déjà sa source dans cette chaîne :
    `documents.services._verifier_completude_chapitres`, qui compare le
    chapitrage aux sections rendues et refuse le PDF s'il en manque une. En
    poser une seconde, avec une autre convention, c'est la règle 5.

    Le rapport ne nomme donc que ce qu'il a réellement exécuté : `resume()` dira
    « intégrité, densité » et pas davantage.
    """
    rapport = RapportControle()
    rapport.mesures = {
        "mots": document.mots,
        "part_en_tableaux": round(document.part_en_tableaux, 3),
        "mediane_paragraphe": document.mediane_paragraphe,
        "part_paragraphes_longs": round(document.part_paragraphes_longs, 3),
        "tableaux": document.tableaux,
        "images": document.images,
    }

    rapport.controles_executes.append("integrite")
    rapport.ajouter(*controles.controler_integrite_du_document(document))

    rapport.controles_executes.append("densite")
    rapport.ajouter(*controles.controler_densite(document))

    rapport.controles_executes.append("meta_discours")
    rapport.ajouter(*controles.controler_meta_discours(document))

    rapport.controles_executes.append("valeur_nulle")
    rapport.ajouter(*controles.controler_les_valeurs_nulles(document))

    # Sans socle non plus : il ne lit que le document, et le business plan et
    # la stratégie reprennent autant de chiffres d'un chapitre à l'autre.
    _mesurer_l_objet_des_chiffres(rapport, document)
    return rapport


def verifier_livrable(
    job: GenerationJob,
    chemin: Path,
    *,
    assemblage: RapportAssemblage | None = None,
    ouvrir_incident: bool = True,
) -> RapportControle:
    """Vérifie le `.docx` livré d'un job et trace le résultat.

    Le socle absent n'est pas une raison de passer : c'est une anomalie
    bloquante. Un contrôle qui n'a rien à comparer est un échec (règle 1).
    """
    socle = socle_verrouille(job)
    if socle is None:
        rapport = RapportControle()
        rapport.controles_executes.append("socle")
        rapport.ajouter(Anomalie(
            "socle", Gravite.BLOQUANTE,
            f"Job {job.id} : aucun socle verrouillé. Aucun chiffre du livrable "
            "ne peut être justifié.",
        ))
        if ouvrir_incident:
            _incident(job, rapport)
        return rapport

    document = lire_livrable(Path(chemin))
    rapport = verifier_document(
        document, socle,
        deliverable_type=str(job.deliverable_type),
        chapitres_attendus=_chapitres_attendus(job),
        chiffres_client=chiffres_du_brief(job),
        assemblage=assemblage,
    )

    _log.info("Vérification du job %s : %s", job.id, rapport.resume())
    if ouvrir_incident:
        if not rapport.livrable:
            _incident(job, rapport)
        else:
            _consigner_les_avertissements(job, rapport)
    return rapport


#: Marqueur lu par le tableau de bord : ce dossier est parti avec des réserves.
INCIDENT_TYPE_RESERVES_VERIFICATION = "reserves_verification"

#: Au-delà, l'entrée devient illisible. Un livrable réel porte 447 grandeurs
#: chiffrées ; en lister mille ne dit rien de plus que d'en lister quarante.
_RESERVES_MAX = 40


def _consigner_les_avertissements(
    job: GenerationJob, rapport: RapportControle
) -> None:
    """Conserve les RÉSERVES d'un livrable pourtant jugé livrable.

    Le contrôle central du lot 4 vérifie **chaque grandeur chiffrée** du
    document contre le socle et le brief client, et nomme celles qui n'y
    trouvent pas d'équivalent — avec l'extrait où le lecteur peut les retrouver.
    Sa gravité est délibérément un avertissement : une somme légitime de deux
    valeurs du socle y apparaît, et bloquer là-dessus arrêterait des livrables
    corrects.

    Mais un avertissement qui ne va nulle part n'existe pas. `_incident` ne
    s'ouvrait que sur un blocage : sur un document accepté, la liste des
    chiffres sans source était calculée puis jetée. Constaté le 05/08/2026, en
    cherchant à répondre à une question simple — « combien des 447 chiffres de
    cette étude sont sourcés ? » — à laquelle le système savait répondre et ne
    répondait à personne.

    C'est la même classe que les figures abandonnées, corrigée le même jour :
    la mesure est prise, puis perdue (règle 1). On la conserve, sans bloquer.
    """
    reserves = [a for a in rapport.anomalies if a.gravite is not Gravite.BLOQUANTE]
    if not reserves:
        return

    from monitoring.models import IncidentSeverity, OperationalIncident  # noqa: PLC0415

    par_controle: dict[str, int] = {}
    for anomalie in reserves:
        par_controle[anomalie.controle] = par_controle.get(anomalie.controle, 0) + 1

    OperationalIncident.objects.update_or_create(
        job=job,
        title=f"Réserves à la vérification ({len(reserves)}) — job {job.id}"[:200],
        defaults={
            "severity": IncidentSeverity.MEDIUM,
            "order": job.order,
            "details": {
                "type": INCIDENT_TYPE_RESERVES_VERIFICATION,
                "total": len(reserves),
                "par_controle": par_controle,
                "mesures": rapport.mesures,
                # L'extrait accompagne le motif : sans lui, « 420 » est
                # introuvable dans le document par le lecteur (règle 2).
                "reserves": [
                    {"controle": a.controle, "detail": a.detail, "extrait": a.extrait}
                    for a in reserves[:_RESERVES_MAX]
                ],
            },
        },
    )


def _chapitres_attendus(job: GenerationJob) -> list[int]:
    """Chapitres qu'on doit RETROUVER dans le fichier livré.

    La fiche projet (`SectionKind.OPENING`) en est exclue : elle ne part pas
    chez le client — voir `rendu_word.depuis_json.pour_le_client`. La réclamer
    ici ferait échouer le contrôle d'intégrité sur un chapitre que le rendu a
    délibérément omis, c'est-à-dire remplacer un défaut par un blocage
    (règle 3 : ce qui refait le document doit être contrôlé à son tour, et
    inversement).
    """
    from ..blueprints import SectionKind, chapters_for_deliverable  # noqa: PLC0415

    return [
        bp.number
        for bp in chapters_for_deliverable(job.deliverable_type)
        if bp.section_kind != SectionKind.OPENING
    ]


def _incident(job: GenerationJob, rapport: RapportControle) -> None:
    from monitoring.models import (  # noqa: PLC0415
        IncidentSeverity,
        OperationalIncident,
    )

    OperationalIncident.objects.create(
        title=f"Livrable bloque a la verification (job {job.id})",
        severity=IncidentSeverity.HIGH,
        job=job,
        order=job.order,
        details=rapport.en_dict(),
    )
