/**
 * « Ma marque » disparaît du menu de l'organisation de la gérante, et d'elle
 * seule (30/11/2026) : sa marque vient de chaque fiche client.
 */
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

import { entreeVisible } from "../espace/menu";

const MA_MARQUE = { horsMarqueParClient: true };
const CLIENTS = { abonnesSeuls: true };
const LIVRABLES = {};

describe("le menu de l'espace", () => {
  it("masque « Ma marque » quand la marque vient de chaque fiche client", () => {
    const contexte = { estAbonne: true, marqueParClient: true };
    expect(entreeVisible(MA_MARQUE, contexte)).toBe(false);
    expect(entreeVisible(CLIENTS, contexte)).toBe(true);
    expect(entreeVisible(LIVRABLES, contexte)).toBe(true);
  });

  it("contre-épreuve : les autres abonnés gardent « Ma marque »", () => {
    expect(entreeVisible(MA_MARQUE, { estAbonne: true, marqueParClient: false })).toBe(true);
  });

  it("l'entrée « Ma marque » de la coquille porte bien le réglage", () => {
    const source = readFileSync(join(__dirname, "../espace/Coquille.tsx"), "utf-8");
    const ligne = source.split("\n").find((l) => l.includes('"/espace/ma-marque", libelle'));
    expect(ligne).toContain("horsMarqueParClient: true");
  });
});
