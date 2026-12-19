"""Passe 1 — production du socle de données.

Un appel au modèle, contraint par un schéma JSON, validé contre le
référentiel. Une réponse invalide déclenche une nouvelle tentative avec les
motifs exacts du refus ; jamais un passage en force.
"""
from __future__ import annotations

import logging
from collections.abc import Collection, Mapping
from datetime import date
from typing import Any

from pydantic import ValidationError

from core.numbers import amounts_in
from integrations.claude import motif_de_troncature

from .prompt import construire_prompt_socle
from .referentiel import (
    Fiabilite,
    identifiants_du_client,
    identifiants_pour,
    livrable_couvert,
)
from .schema import (
    DonneeSocle,
    Socle,
    accorder_notes_et_grille,
    charge_toleree,
    ecarter_les_donnees_facultatives_en_cause,
    reparer_la_grille,
    reparer_les_filiations,
    retirer_les_zeros_qui_manquent,
    valeur_en_unites_de_base,
    valider_socle,
)

_log = logging.getLogger(__name__)

OUTIL_NOM = "produire_socle"

#: Plafond de SORTIE de l'appel qui produit le socle.
#:
#: ## Le défaut mesuré
#:
#: 12/08/2026, reprise `779862a5` : « Socle non recevable après 3 tentatives :
#: le modèle n'a produit aucun appel d'outil exploitable. » Zéro chapitre, là
#: où le dossier d'origine en produisait vingt-et-un.
#:
#: La charge revenait VIDE. Le client cherche un bloc `tool_use` dans la
#: réponse ; quand elle est coupée en plein appel d'outil, il n'en trouve
#: aucun et rend `{}` — un motif qui accuse le modèle alors que c'est la
#: fenêtre qui manquait.
#:
#: Ce qui a changé le même jour : le socle d'un business plan réclame
#: désormais la base concurrents (onze acteurs à neuf champs, une grille et ses
#: cinquante-cinq notes) EN PLUS de son prévisionnel financier. Son prompt est
#: passé de 11 000 à 15 000 signes, et sa charge de sortie a grossi d'autant.
#: L'étude concurrentielle tenait dans 8 192 jetons parce qu'elle n'a pas le
#: prévisionnel ; le business plan porte les deux.
#:
#: ## Pourquoi élargir plutôt que rogner
#:
#: Rogner la demande — moins de concurrents pour un business plan — est
#: probablement la bonne réponse de fond, mais elle exige un CHIFFRE, et ce
#: chiffre appartient à la cliente (voir le commentaire de
#: `_BASE_CONCURRENTS` dans `socle/prompt.py`). Une fenêtre trop étroite, elle,
#: n'est la réponse à aucune question : elle coupe le travail au milieu.
#:
#: Le plafond ne coûte rien en soi — seuls les jetons RÉELLEMENT produits sont
#: facturés. Il autorise, il ne dépense pas.
_PLAFOND_DE_SORTIE_SOCLE = 16384
OUTIL_DESCRIPTION = (
    # « données chiffrées » et non « socle de données » : cette description
    # part au modèle avec le schéma de l'outil, et `_VOCABULAIRE_INTERNE`
    # punit la seconde formule dans le texte livré. Un prompt ne doit jamais
    # écrire ce qu'un contrôle interdit (règle 5) — deux chapitres perdus sur
    # ce mécanisme le 12/09/2026, reprise Zenitek `db0d9508`.
    "Enregistre les données chiffrées de référence de l'étude. Chaque donnée porte "
    "un identifiant du référentiel imposé, une valeur numérique, une unité, "
    "une année, un périmètre et un statut de fiabilité."
)

#: Nombre maximum d'appels au modèle pour un socle. Au-delà, on rend la main :
#: un modèle qui échoue trois fois sur un schéma explicite n'échouera pas moins
#: la quatrième, et chaque tentative se paie.
MAX_TENTATIVES = 3


class SocleGenerationError(RuntimeError):
    """La passe 1 n'a pas produit de socle recevable après toutes les tentatives."""

    def __init__(
        self,
        motifs: list[str],
        tentatives: int,
        consommation: dict[str, int] | None = None,
    ) -> None:
        self.motifs = motifs
        self.tentatives = tentatives
        #: Ce que les tentatives refusées ont consommé : elles sont facturées
        #: comme les autres, et rien ne les inscrivait (relecture du 19/12/2026).
        self.consommation = consommation or {"input_tokens": 0, "output_tokens": 0}
        super().__init__(
            f"Socle non recevable après {tentatives} tentative(s) : " + " ; ".join(motifs)
        )


def schema_outil(deliverable_type: str) -> dict[str, Any]:
    """Schéma JSON de l'outil, restreint aux identifiants du livrable.

    L'énumération des identifiants est injectée dans le schéma lui-même :
    le modèle ne peut donc pas produire un identifiant inconnu, l'API le
    refuse avant nous.
    """
    schema = Socle.model_json_schema()

    # Le TITRE racine (« Socle ») ne sert à rien au contrat, et il nomme une
    # enveloppe : trois fois de suite, le modèle a rangé toute la charge sous
    # `{"socle": …}` (génération `44bbd696`, 15/09/2026). Le client retire
    # désormais une telle enveloppe (`sans_enveloppe`) ; on cesse aussi de la
    # suggérer.
    schema.pop("title", None)

    # `deliverable_type` est un champ de travail interne, jamais rempli par le
    # modèle : il n'a rien à faire dans le contrat exposé.
    schema.get("properties", {}).pop("deliverable_type", None)
    if "required" in schema:
        schema["required"] = [nom for nom in schema["required"] if nom != "deliverable_type"]

    identifiants = sorted(identifiants_pour(deliverable_type))
    donnee = schema.get("$defs", {}).get("DonneeSocle", {})
    if donnee and identifiants:
        donnee.setdefault("properties", {}).setdefault("id", {})["enum"] = identifiants

    return schema


#: Écart relatif toléré entre un objectif du socle et le montant écrit par le
#: client : l'arrondi d'une recopie, pas une estimation.
_ECART_OBJECTIF_CLIENT = 0.005


def _objectifs_inventes(
    socle: Socle, deliverable_type: str, montants_client: Collection[float],
) -> list[DonneeSocle]:
    """Les objectifs du client que le socle chiffre sans que le client les donne.

    Génération test `6c9dc734` (stratégie, 15/09/2026) : le brief donnait
    51 030 € en année 1 et 685 004 € en année 3 ; le socle a produit
    `ca_objectif_horizon` = 1 070 000 € « à horizon 2031 », et le document l'a
    présenté comme la trajectoire visée — un objectif que personne n'avait fixé,
    dans un dossier qu'un banquier lira. Seul le client fixe ses objectifs : la
    valeur doit être un montant qu'il a écrit.
    """
    du_client = identifiants_du_client(deliverable_type)
    inventes: list[DonneeSocle] = []
    for item in socle.donnees:
        if item.id not in du_client:
            continue
        base = valeur_en_unites_de_base(item.valeur, item.unite)
        valeur = base[0] if base else item.valeur
        if not any(
            abs(valeur - montant) <= abs(montant) * _ECART_OBJECTIF_CLIENT
            for montant in montants_client
        ):
            inventes.append(item)
    return inventes


def reprendre_les_montants_du_client(
    socle: Socle, montants_client: Collection[float],
) -> list[str]:
    """Un montant que le client écrit à l'euro ne gagne pas de centimes au socle.

    Business plan de test `9e38eb81` (18/11/2026). Le brief donnait « RÉSULTAT
    NET PRÉVISIONNEL : 1 954 €, 23 335 €, 21 625 € », « EBE : 15 500 €,
    40 270 €, 37 863 € ». Le socle a posé 1 954,17 €, 23 334,99 €, 40 269,53 €
    — les valeurs non arrondies d'un livrable précédent — et le document les a
    imprimées partout. La relecture a bloqué : « remplacer 1 954,17 € par
    1 954 €, seul chiffre fourni par le client (pas de décimale inventée) ».

    La consigne le dit déjà (« si le brief donne une valeur, c'est ELLE que tu
    retiens ») ; elle n'a pas suffi. La reprise est donc faite en code : une
    donnée en euros qui tombe à moins d'un demi-euro d'un montant ENTIER du
    client, sans être elle-même un montant du client, prend ce montant.

    Rien d'autre ne bouge : une valeur que le client écrit au centime
    (« 8 040,11 € ») reste au centime, et un écart d'un euro ou plus n'est pas
    un arrondi — c'est un autre chiffre, que les contrôles jugent.
    """
    entiers = sorted({m for m in montants_client if m == round(m) and abs(m) >= 1})
    exacts = {round(m, 2) for m in montants_client}
    repris: list[str] = []
    for item in socle.donnees:
        if item.unite.strip().upper() not in {"EUR", "€"}:
            continue
        valeur = float(item.valeur)
        if valeur == round(valeur) or round(valeur, 2) in exacts:
            continue
        proche = next((m for m in entiers if abs(abs(valeur) - m) <= 0.5), None)
        if proche is None:
            continue
        item.valeur = proche if valeur >= 0 else -proche
        repris.append(f"{item.id} {valeur:g} → {item.valeur:g}")
    return repris


def declarer_le_seuil_du_client(socle: Socle, montants_client: Collection[float]) -> bool:
    """Le seuil de rentabilité que le client a écrit est une donnée DÉCLARÉE.

    Business plan de test `9e38eb81` (18/11/2026) : le brief donnait
    « SEUIL DE RENTABILITÉ : 130 535 € », et le socle l'a rangé en `scenario`
    — l'annexe l'imprimait « Hypothèse — posée pour raisonner, à confirmer ».
    La mémoire ne recalcule pas un seuil déclaré (`memoire.faits._seuil_declare`),
    mais elle ne peut pas deviner qu'une « hypothèse » vient du client : c'est
    ici, où les montants du client sont connus, que cela se dit.

    Le prévisionnel reste un scénario ; le seuil, lui, est un chiffre que le
    client a calculé et écrit — le recalculer en donnerait un second.
    """
    seuil = socle.donnee("seuil_rentabilite")
    if seuil is None or seuil.fiabilite == Fiabilite.DECLAREE:
        return False
    base = valeur_en_unites_de_base(seuil.valeur, seuil.unite)
    valeur = base[0] if base else seuil.valeur
    if not any(
        abs(valeur - montant) <= abs(montant) * _ECART_OBJECTIF_CLIENT
        for montant in montants_client
    ):
        return False
    seuil.fiabilite = Fiabilite.DECLAREE
    return True


def _analyser(
    charge: dict[str, Any],
    deliverable_type: str,
    *,
    dernier_recours: bool = False,
    montants_client: Collection[float] | None = None,
    brief: Mapping[str, object] | None = None,
) -> tuple[Socle | None, list[str]]:
    """Valide la charge utile. Retourne (socle, motifs). Socle non nul = accepté.

    `dernier_recours` sauve ce qui peut l'être au lieu de tout refuser : la
    grille de notation se répare (`reparer_la_grille`, mesuré sur `6a44baff`
    le 10/08/2026), un élément de liste mal formé est écarté seul
    (`charge_toleree`), une donnée FACULTATIVE en cause est retirée
    (`ecarter_les_donnees_facultatives_en_cause`, business plan `cb59cede` du
    29/09/2026). Sur les premières tentatives le refus fait corriger le
    modèle ; à la dernière, il tuerait l'étude avant son premier chapitre.
    Seule une donnée obligatoire absente ou fautive la tue encore.

    `brief` : les réponses du client, d'où se reprennent le secteur et le pays
    quand le modèle les omet.
    """
    if not charge:
        return None, ["Le modèle n'a produit aucun appel d'outil exploitable."]

    # Ce que la lecture tolérante a écarté : si le socle reste refusé, le
    # motif doit dire qu'une donnée « absente » a en fait été produite, mais
    # mal formée (règle 2 — un motif qui ment envoie chercher ailleurs).
    ecartes: list[str] = []
    try:
        socle = Socle.model_validate(charge)
    except ValidationError as erreur:
        motifs = _motifs_de_validation(erreur)
        if not dernier_recours:
            return None, motifs
        reponses = brief or {}
        toleree, ecartes = charge_toleree(
            charge,
            secteur=str(reponses.get("SECTEUR") or ""),
            pays=str(reponses.get("PAYS") or ""),
            aujourd_hui=date.today(),
        )
        try:
            socle = Socle.model_validate(toleree)
        except ValidationError as seconde:
            return None, _motifs_de_validation(seconde)
        _log.warning(
            "Socle : charge refusée en bloc (%s) ; éléments jugés un à un — %s.",
            " ; ".join(motifs[:3]), " ; ".join(ecartes),
        )

    if montants_client is not None:
        inventes = _objectifs_inventes(socle, deliverable_type, montants_client)
        if inventes and not dernier_recours:
            return None, [
                f"`{item.id}` = {item.valeur:g} {item.unite} : un objectif que le brief ne "
                "chiffre pas. Seul le client fixe ses objectifs — retire cette donnée."
                for item in inventes
            ]
        if inventes:
            objectifs_retires = {item.id for item in inventes}
            socle.donnees = [
                item for item in socle.donnees if item.id not in objectifs_retires
            ]
            _log.warning(
                "Socle : objectifs non donnés par le client retirés — %s.",
                ", ".join(sorted(objectifs_retires)),
            )

    if montants_client is not None:
        repris = reprendre_les_montants_du_client(socle, montants_client)
        if repris:
            _log.warning(
                "Socle : montants ramenés à ceux que le client écrit — %s.",
                " ; ".join(repris),
            )
        if declarer_le_seuil_du_client(socle, montants_client):
            _log.warning("Socle : le seuil de rentabilité est celui du client — déclaré.")

    if dernier_recours:
        orphelines = reparer_les_filiations(socle)
        if orphelines:
            _log.warning(
                "Socle : filiations retirees faute de parent — %s. La donnee "
                "reste, sa provenance declaree ne pointait vers rien.",
                ", ".join(orphelines),
            )
        inconnues = retirer_les_zeros_qui_manquent(socle, deliverable_type)
        if inconnues:
            _log.warning(
                "Socle : données inconnues écrites 0 retirées — %s.", ", ".join(inconnues),
            )
        accordes = accorder_notes_et_grille(socle)
        if accordes:
            _log.warning(
                "Socle : notes et grille accordées — %s.", ", ".join(accordes),
            )
        retires = reparer_la_grille(socle)
        if retires:
            _log.warning(
                "Socle : critères retirés faute d'acteurs notés — %s. "
                "Les figures qui les citaient seront abandonnées avec un motif.",
                ", ".join(retires),
            )

    motifs = valider_socle(socle, deliverable_type)
    if motifs and dernier_recours:
        motifs = _ecarter_jusqu_a_recevable(socle, deliverable_type, motifs)
    if motifs:
        if ecartes:
            motifs.append("Écarté à la lecture, mal formé : " + " ; ".join(ecartes[:8]))
        return None, motifs

    socle.deliverable_type = deliverable_type
    return socle, []


def _motifs_de_validation(erreur: ValidationError) -> list[str]:
    return [
        f"{'.'.join(str(p) for p in item['loc'])} : {item['msg']}"
        for item in erreur.errors()[:12]
    ]


#: Retirer une donnée peut en rendre une autre orpheline, ou lever un contrôle
#: qui la masquait : on recommence tant qu'un retrait fait avancer. Borné — un
#: socle n'a que quelques dizaines de données, et chaque passe en retire.
_PASSES_D_ECART = 5


def _ecarter_jusqu_a_recevable(
    socle: Socle, deliverable_type: str, motifs: list[str]
) -> list[str]:
    """Dernier recours : retire les données facultatives en cause, jusqu'à recevabilité.

    Rend les motifs qui restent — ceux qui ne tiennent qu'à des données
    OBLIGATOIRES, les seuls qui arrêtent encore un dossier.
    """
    for _ in range(_PASSES_D_ECART):
        ecartees = ecarter_les_donnees_facultatives_en_cause(socle, deliverable_type, motifs)
        if not ecartees:
            break
        _log.warning(
            "Socle : données facultatives écartées plutôt que perdre l'étude — %s. "
            "Motifs : %s",
            ", ".join(ecartees), " ; ".join(motifs[:5]),
        )
        orphelines = reparer_les_filiations(socle)
        if orphelines:
            _log.warning(
                "Socle : filiations retirées avec leur parent écarté — %s.",
                ", ".join(orphelines),
            )
        motifs = valider_socle(socle, deliverable_type)
        if not motifs:
            break
    return motifs


def produire_socle(
    *,
    client: Any,
    deliverable_type: str,
    variables: Mapping[str, object],
    brief_recherche: str = "",
    documents_client: str = "",
    chiffres_herites: str = "",
    max_tokens: int = _PLAFOND_DE_SORTIE_SOCLE,
) -> tuple[Socle, dict[str, int], int]:
    """Produit et valide le socle.

    Retourne `(socle, consommation, tentatives)`. Lève `SocleGenerationError`
    si aucune tentative n'aboutit — le job doit alors s'arrêter avant toute
    rédaction, puisqu'il n'a rien sur quoi la fonder.
    """
    if not livrable_couvert(deliverable_type):
        msg = f"Aucun référentiel de socle pour le livrable « {deliverable_type} »."
        raise SocleGenerationError([msg], 0)

    schema = schema_outil(deliverable_type)
    consommation = {"input_tokens": 0, "output_tokens": 0}
    motifs: list[str] = []
    systeme = (
        "Tu produis des socles de données pour des études de marché "
        "professionnelles. Tu réponds exclusivement par un appel de l'outil "
        f"`{OUTIL_NOM}`."
    )

    # Les montants que le client a écrits : ses réponses et ses documents.
    montants_client = amounts_in(
        "\n".join(str(valeur) for valeur in variables.values() if valeur)
        + "\n" + documents_client
    )

    for tentative in range(1, MAX_TENTATIVES + 1):
        prompt = construire_prompt_socle(
            deliverable_type=deliverable_type,
            variables=variables,
            brief_recherche=brief_recherche,
            documents_client=documents_client,
            chiffres_herites=chiffres_herites,
            motifs_precedents=motifs or None,
        )
        resultat = client.complete_structured(
            system=systeme,
            prompt=prompt,
            outil_nom=OUTIL_NOM,
            outil_description=OUTIL_DESCRIPTION,
            schema=schema,
            max_tokens=max_tokens,
        )
        consommation["input_tokens"] += resultat.input_tokens
        consommation["output_tokens"] += resultat.output_tokens

        # Une réponse coupée par `max_tokens` arrive avec un `payload` vide ou
        # amputé. Sans ce test, `_analyser` la refusait pour « aucun appel
        # d'outil exploitable » — un motif qui ne dit pas au modèle ce qu'il
        # doit changer, donc trois tentatives identiques et un dossier mort
        # avant son premier chapitre (relecture du 26/09/2026).
        motifs = motif_de_troncature(
            str(getattr(resultat, "stop_reason", "end_turn")), max_tokens
        )
        if motifs:
            _log.warning(
                "Socle tronqué (tentative %s/%s) : %s",
                tentative, MAX_TENTATIVES, motifs[0],
            )
            continue

        socle, motifs = _analyser(
            dict(resultat.payload),
            deliverable_type,
            dernier_recours=tentative == MAX_TENTATIVES,
            montants_client=montants_client,
            brief=variables,
        )
        if socle is not None:
            return socle, consommation, tentative

        _log.warning(
            "Socle refusé (tentative %s/%s) : %s",
            tentative, MAX_TENTATIVES, " ; ".join(motifs[:5]),
        )

    raise SocleGenerationError(motifs, MAX_TENTATIVES, consommation)
