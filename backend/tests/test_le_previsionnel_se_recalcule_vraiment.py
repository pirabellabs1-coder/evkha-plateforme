"""Le recalcul du prévisionnel calcule vraiment ses formules.

Business plan GramGold `e24f20dd` (30/11/2026) : le prévisionnel Excel « lu
en partie », 26 cellules calculées sans valeur — « ouvrir et réenregistrer
le fichier dans Excel ». Le recalcul par LibreOffice était une simple
conversion : Calc garde par défaut les résultats en cache d'un classeur
Excel et ne calcule pas ceux qui manquent. Il rendait le classeur tel quel.

Ce test prouve le CÂBLAGE (l'ordre de recalculer est écrit dans le profil
que Calc lit) ; LibreOffice n'est pas sur la machine des tests, et la preuve
du comportement se relève sur un prévisionnel réel en production (règle 7).
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest


def test_calc_recoit_l_ordre_de_tout_recalculer(monkeypatch: pytest.MonkeyPatch) -> None:
    from generation import documents_client

    vu: dict[str, Any] = {}

    def faux_calc(arguments: list[str], **_: Any) -> subprocess.CompletedProcess[bytes]:
        profil = next(a for a in arguments if a.startswith("-env:UserInstallation="))
        chemin = Path(profil.split("file:///", 1)[1])
        reglages = chemin / "user" / "registrymodifications.xcu"
        vu["reglages"] = reglages.read_text(encoding="utf-8") if reglages.exists() else ""
        sortie = Path(arguments[arguments.index("--outdir") + 1])
        sortie.mkdir(parents=True, exist_ok=True)
        (sortie / "classeur.xlsx").write_bytes(b"recalcule")
        return subprocess.CompletedProcess(arguments, 0)

    monkeypatch.setattr(
        "integrations.docx_pdf.executable_libreoffice", lambda: "soffice"
    )
    monkeypatch.setattr(subprocess, "run", faux_calc)

    assert documents_client._xlsx_recalcule(b"classeur") == b"recalcule"
    assert 'oor:name="OOXMLRecalcMode"' in vu["reglages"]
    assert "<value>0</value>" in vu["reglages"]
