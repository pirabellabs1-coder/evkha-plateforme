"""Un relecteur qui ne dit rien n'a rien constaté.

Étude `f104f4d0`, reprise du 13/12/2026. Le CHECK FINAL revient deux fois sans
verdict lisible. Le code en faisait un « fix » muni d'une note fabriquée —
« Le relecteur a signale un defaut sans note explicite. Reprends l'ensemble du
bloc » — et cette phrase partait au rédacteur comme une consigne : les chapitres
21 et 22 réécrits à l'aveugle, sur l'enveloppe de correction, pour un défaut que
personne n'avait nommé.

Trois cas, dont un seul où l'on ne sait rien :

- le verdict et la note se lisent encore dans un JSON coupé : on les prend ;
- « fix » sans note, mais une réponse « non » commentée : c'est la note ;
- ni l'un ni l'autre : le bloc n'est PAS JUGÉ. Il bloque toujours la livraison
  (règle 1), mais rien n'est réécrit, et l'incident garde de quoi comprendre.
"""
from __future__ import annotations

import json
from typing import Any

import pytest

from generation import checks_blocs
from generation import runner as moteur
from generation.checks_blocs import BLOCS_PAR_IDENTIFIANT, INCIDENT_TYPE_CHECK_BLOC, CheckResult

pytestmark = pytest.mark.django_db

BLOC_J = BLOCS_PAR_IDENTIFIANT["J"]
NOTE_FABRIQUEE = "sans note explicite"


class _Reponse:
    input_tokens = 100
    output_tokens = 5_990
    model = "claude-sonnet-5"
    advisor_calls = 0


def _resultat(brut: str) -> CheckResult:
    return checks_blocs._construire_result(BLOC_J, brut, _Reponse())


def _json(**champs: Any) -> str:
    return "```json\n" + json.dumps(champs, ensure_ascii=False) + "\n```"


# ── 1. Ce que le relecteur a dit se lit, même mal rangé ──────────────────────


def test_un_fix_sans_note_prend_sa_note_dans_les_reponses_negatives() -> None:
    resultat = _resultat(_json(
        verdict="fix",
        reponses_questions=[
            {"numéro": 1, "reponse": "oui", "commentaire": "Les totaux concordent."},
            {"numéro": 2, "reponse": "non",
             "commentaire": "Ch. 22 : la source Xerfi figure deux fois au tableau 22.2."},
            {"numéro": 3, "reponse": "partiel",
             "commentaire": "Ch. 21 : le budget de 40 000 € n'est pas repris au 21.3."},
        ],
        note_corrective="",
    ))

    assert not resultat.est_ok
    assert not resultat.non_juge
    assert "Xerfi figure deux fois" in resultat.note_corrective
    assert "40 000 €" in resultat.note_corrective
    assert "Les totaux concordent" not in resultat.note_corrective
    assert NOTE_FABRIQUEE not in resultat.note_corrective


def test_une_note_ecrite_survit_a_un_json_coupe() -> None:
    """Coupé au plafond de sortie, dans les points d'enrichissement."""
    brut = (
        '```json\n{"verdict": "fix", "reponses_questions": ['
        '{"numéro": 1, "reponse": "non", "commentaire": "Total faux."}], '
        '"note_corrective": "Ch. 22 : remplacer « 12 sources » par « 14 sources ».", '
        '"points_a_enrichir_fiche": [{"cle": "nb_sources", "valeur": "14 sou'
    )

    resultat = _resultat(brut)

    assert not resultat.non_juge
    assert resultat.note_corrective == "Ch. 22 : remplacer « 12 sources » par « 14 sources »."


@pytest.mark.parametrize("brut", [
    "",
    "Je ne peux pas rendre de verdict sur ce bloc.",
    '```json\n{"reponses_questions": [{"numéro": 1, "reponse": "ou',
    _json(verdict="fix", reponses_questions=[], note_corrective=""),
    _json(verdict="fix", note_corrective="", reponses_questions=[
        {"numéro": 1, "reponse": "oui", "commentaire": "Tout concorde."},
    ]),
    _json(verdict="à revoir", note_corrective=""),
])
def test_sans_verdict_ni_defaut_nomme_le_bloc_n_est_pas_juge(brut: str) -> None:
    resultat = _resultat(brut)

    assert resultat.non_juge
    assert not resultat.est_ok, "un bloc non jugé ne passe pas : il bloque (règle 1)"
    assert NOTE_FABRIQUEE not in resultat.note_corrective
    assert "Reprends" not in resultat.note_corrective, "aucune consigne de réécriture"


@pytest.mark.parametrize(("verdict", "note", "ok"), [
    ("pass", "", True),
    ("fix", "Ch. 21 : aligner le total sur 54 000 €.", False),
])
def test_contre_epreuve_un_verdict_lisible_reste_ce_qu_il_est(
    verdict: str, note: str, ok: bool,
) -> None:
    resultat = _resultat(_json(
        verdict=verdict, reponses_questions=[], note_corrective=note,
        points_a_enrichir_fiche=[{"cle": "total", "valeur": "54 000 €"}],
    ))

    assert resultat.est_ok is ok
    assert not resultat.non_juge
    assert resultat.note_corrective == note
    assert [p.cle for p in resultat.points_a_enrichir] == ["total"]


# ── 2. Un bloc non jugé n'est pas réécrit ────────────────────────────────────


@pytest.fixture
def job() -> Any:
    from catalog.models import DeliverableType, Offer
    from customers.models import Customer
    from generation.services import bootstrap_generation_job
    from intake.models import IntakeStatus, IntakeSubmission
    from orders.models import Order

    offre = Offer.objects.create(
        name="Étude", slug="em-non-juge", deliverable_type=DeliverableType.MARKET_STUDY,
    )
    client = Customer.objects.create(email="non-juge@exemple.fr")
    commande = Order.objects.create(
        systeme_order_id="cmd-non-juge", customer=client, offer=offre
    )
    soumission = IntakeSubmission.objects.create(
        order=commande, status=IntakeStatus.NORMALIZED,
        normalized_variables={"SECTEUR": "information juridique", "PAYS": "France"},
    )
    return bootstrap_generation_job(soumission)


def _incidents(job: Any) -> list[dict[str, Any]]:
    from monitoring.models import OperationalIncident

    return [
        incident.details
        for incident in OperationalIncident.objects.filter(
            job=job, details__type=INCIDENT_TYPE_CHECK_BLOC,
        )
    ]


def _executer(job: Any, monkeypatch: pytest.MonkeyPatch, resultat: CheckResult) -> list[int]:
    reecrits: list[int] = []
    monkeypatch.setattr(moteur, "check_bloc", lambda *a, **k: resultat)
    monkeypatch.setattr(
        moteur, "regenerate_chapter",
        lambda j, chapitre, **k: reecrits.append(chapitre.chapter_number),
    )
    chapitres = list(job.chapters.filter(chapter_number__in=BLOC_J.chapitres))
    moteur._executer_check_avec_retry(job, BLOC_J, chapitres=chapitres, client=None)  # type: ignore[arg-type]
    return reecrits


def test_un_bloc_non_juge_ne_fait_reecrire_aucun_chapitre(
    job: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    brut = '```json\n{"reponses_questions": [{"numéro": 1, "reponse": "ou'

    reecrits = _executer(job, monkeypatch, _resultat(brut))

    assert reecrits == []
    (details,) = _incidents(job)
    assert details["jamais_juge"] is True, "la relecture finale le fera juger d'abord"
    assert details["reponse_inexploitable"]["tokens_de_sortie"] == 5_990
    assert details["reponse_inexploitable"]["debut"].startswith("```json")
    assert NOTE_FABRIQUEE not in details["note_corrective"]


def test_contre_epreuve_un_defaut_nomme_fait_toujours_reecrire_le_bloc(
    job: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from generation import cost

    monkeypatch.setattr(cost, "reprise_financable", lambda *a, **k: True)
    job.chapters.filter(chapter_number__in=BLOC_J.chapitres).update(status="done")
    note = "Ch. 22 : remplacer « 12 sources » par « 14 sources »."

    reecrits = _executer(job, monkeypatch, _resultat(_json(
        verdict="fix", reponses_questions=[], note_corrective=note,
    )))

    assert sorted(reecrits) == sorted(BLOC_J.chapitres)
    (details,) = _incidents(job)
    assert details["note_corrective"] == note
    assert "jamais_juge" not in details


# ── 3. Le gate bloque, sans en faire une consigne par chapitre ───────────────


def _incident(job: Any, **details: Any) -> Any:
    from monitoring.models import IncidentSeverity, OperationalIncident

    return OperationalIncident.objects.create(
        title="CHECK FINAL (bloc J)", severity=IncidentSeverity.MEDIUM, job=job,
        order=job.order,
        details={
            "type": INCIDENT_TYPE_CHECK_BLOC, "bloc": "J", "check": "FINAL",
            "intitule": BLOC_J.intitule, "chapitres": list(BLOC_J.chapitres),
            "note_corrective": "Ch. 22 : aligner le total.",
            **details,
        },
    )


def test_un_bloc_jamais_juge_bloque_par_un_echec_sans_chapitre(job: Any) -> None:
    from generation.gate import _check_blocs_evangeline

    _incident(job, jamais_juge=True)

    echecs = _check_blocs_evangeline(job)

    assert [e.chapter_number for e in echecs] == [None], (
        "un échec porté par un chapitre devient sa consigne de réécriture"
    )
    assert echecs[0].check == "check_bloc_non_resolu"


def test_contre_epreuve_un_bloc_juge_garde_un_echec_par_chapitre(job: Any) -> None:
    from generation.gate import _check_blocs_evangeline

    _incident(job)

    echecs = _check_blocs_evangeline(job)

    assert sorted(e.chapter_number for e in echecs) == sorted(BLOC_J.chapitres)  # type: ignore[type-var]


# ── 4. Un rejeu sans verdict ne détruit pas la note qu'il devait rejuger ─────


def test_un_rejeu_non_juge_laisse_l_incident_en_l_etat(
    job: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    incident = _incident(job)
    monkeypatch.setattr(checks_blocs, "check_bloc", lambda *a, **k: _resultat(""))

    fermes = checks_blocs.rejouer_les_checks_ouverts(
        job, client=object(), chapitres_reecrits=[22],  # type: ignore[arg-type]
    )

    incident.refresh_from_db()
    assert fermes == 0
    assert incident.details["note_corrective"] == "Ch. 22 : aligner le total."
    assert "historique_notes" not in incident.details


def test_la_fiche_jamais_jugee_est_jugee_et_non_retouchee(
    job: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Le CHECK INITIAL n'a pas de chapitre : il juge la fiche, le 0."""
    from generation import controle_final

    _incident(job, bloc="INITIAL", check="INITIAL", chapitres=[], jamais_juge=True)
    rejuges: list[list[int]] = []
    monkeypatch.setattr(
        controle_final, "_rejuger_les_blocs",
        lambda j, chapitres, **k: rejuges.append(list(chapitres)),
    )
    retouches: list[int] = []
    monkeypatch.setattr(
        controle_final, "_retoucher",
        lambda j, chapitre, motifs, **k: retouches.append(chapitre.chapter_number),
    )

    controle_final._juger_les_blocs_jamais_juges(job, client=object())
    controle_final._retoucher_la_fiche(
        job, controle_final.RapportRelecture(), client=object(),
    )

    assert rejuges == [[0]]
    assert retouches == [], "une absence de jugement n'est pas un reproche"


# ── 5. Ce que la relecture du 15/12/2026 a trouvé dans le correctif ──────────

PASS_COUPE = (
    '```json\n{"verdict": "pass", "reponses_questions": ['
    '{"numéro": 1, "reponse": "non", "commentaire": "Ch. 22 : le total est faux."}, '
    '{"numéro": 2, "reponse": "ou'
)


@pytest.mark.parametrize("brut", [
    PASS_COUPE,
    '```json\n{"verdict": "pass", "reponses_questi',
    'Je dois répondre au format {"verdict": "pass" ou "fix", ...} mais je ne peux pas.',
    '{"verdict": "pass", "reponses_questions": [ {"verdict": "fix", "note_corr',
])
def test_un_pass_lu_dans_une_reponse_coupee_n_est_pas_un_verdict(brut: str) -> None:
    """La suite, perdue, pouvait le démentir : on ne lève pas un blocage dessus."""
    resultat = _resultat(brut)

    assert not resultat.est_ok
    assert resultat.non_juge


def test_deux_pass_coupes_ne_ferment_pas_l_incident(
    job: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    incident = _incident(job)
    monkeypatch.setattr(checks_blocs, "check_bloc", lambda *a, **k: _resultat(PASS_COUPE))

    fermes = checks_blocs.rejouer_les_checks_ouverts(
        job, client=object(), chapitres_reecrits=[22],  # type: ignore[arg-type]
    )

    incident.refresh_from_db()
    assert fermes == 0
    assert incident.status != "resolved"
    assert incident.details["note_corrective"] == "Ch. 22 : aligner le total."


@pytest.mark.parametrize("reponse", ["non applicable", "Non concerné", "non pertinent ici"])
def test_une_reponse_non_applicable_ne_nomme_aucun_defaut(reponse: str) -> None:
    resultat = _resultat(_json(verdict="fix", note_corrective="", reponses_questions=[
        {"numéro": 4, "reponse": reponse, "commentaire": "Ce bloc ne contient aucun tableau."},
    ]))

    assert resultat.non_juge
    assert "aucun tableau" not in resultat.note_corrective


@pytest.mark.parametrize("reponse", ["non", "Non.", "partiel", "Partiellement"])
def test_contre_epreuve_un_non_franc_nomme_le_defaut(reponse: str) -> None:
    resultat = _resultat(_json(verdict="fix", note_corrective="", reponses_questions=[
        {"numéro": 2, "reponse": reponse, "commentaire": "Ch. 22 : le total est faux."},
    ]))

    assert not resultat.non_juge
    assert "le total est faux" in resultat.note_corrective


class _Client:
    """Un relecteur dont les réponses sont écrites d'avance."""

    def __init__(self, *contenus: str) -> None:
        self.contenus = list(contenus)
        self.appels = 0

    def complete(self, **_kw: Any) -> Any:
        from integrations.claude import ClaudeResult

        contenu = self.contenus[min(self.appels, len(self.contenus) - 1)]
        self.appels += 1
        return ClaudeResult(
            content=contenu, input_tokens=100, output_tokens=50, model="claude-sonnet-5",
        )


FIX_COUPE = (
    '```json\n{"verdict": "fix", "reponses_questions": [], '
    '"note_corrective": "Ch. 22 : remplacer 12 par 14.", '
    '"points_a_enrichir_fiche": [{"cle": "nb", "valeur": "14 sou'
)


def test_la_note_du_premier_essai_survit_a_un_second_essai_vide(job: Any) -> None:
    client = _Client(FIX_COUPE, "")
    chapitres = list(job.chapters.filter(chapter_number__in=BLOC_J.chapitres))

    resultat = checks_blocs.check_bloc(job, BLOC_J, chapitres, client=client)

    assert client.appels == 2, "un JSON coupé se rejoue toujours"
    assert not resultat.non_juge
    assert resultat.note_corrective == "Ch. 22 : remplacer 12 par 14."


def test_contre_epreuve_un_second_essai_lisible_l_emporte(job: Any) -> None:
    client = _Client(FIX_COUPE, _json(verdict="pass", reponses_questions=[], note_corrective=""))
    chapitres = list(job.chapters.filter(chapter_number__in=BLOC_J.chapitres))

    resultat = checks_blocs.check_bloc(job, BLOC_J, chapitres, client=client)

    assert resultat.est_ok


def test_un_rejeu_illisible_ne_fait_pas_perdre_le_defaut_nomme(
    job: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """« fix » nommé, chapitres réécrits, puis un rejeu vide : la note reste."""
    from generation import cost

    monkeypatch.setattr(cost, "reprise_financable", lambda *a, **k: True)
    job.chapters.filter(chapter_number__in=BLOC_J.chapitres).update(status="done")
    note = "Ch. 22 : remplacer « 12 sources » par « 14 sources »."
    verdicts = iter([
        _resultat(_json(verdict="fix", reponses_questions=[], note_corrective=note)),
        _resultat(""),
    ])
    monkeypatch.setattr(moteur, "check_bloc", lambda *a, **k: next(verdicts))
    monkeypatch.setattr(moteur, "regenerate_chapter", lambda *a, **k: None)
    chapitres = list(job.chapters.filter(chapter_number__in=BLOC_J.chapitres))

    moteur._executer_check_avec_retry(job, BLOC_J, chapitres=chapitres, client=None)  # type: ignore[arg-type]

    (details,) = _incidents(job)
    assert details["note_corrective"] == note
    assert "jamais_juge" not in details
    assert details["reponse_inexploitable"]["longueur"] == 0
