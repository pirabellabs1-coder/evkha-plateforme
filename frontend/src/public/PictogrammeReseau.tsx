/** Le pictogramme d'un réseau social, devant son nom (demande de la cliente du
 * 01/12/2026). Décoratif : le nom du réseau reste écrit à côté, et c'est lui
 * que lit un lecteur d'écran. Dessiné dans la couleur du texte. */
const TRACES: Record<string, string> = {
  LinkedIn:
    "M4 3h16a1 1 0 0 1 1 1v16a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1Zm2 7v8h2.6v-8H6Zm1.3-4a1.5 1.5 0 1 0 0 3 1.5 1.5 0 0 0 0-3ZM10.4 10v8H13v-4.2c0-1.1.5-1.8 1.5-1.8s1.4.7 1.4 1.8V18h2.6v-4.8c0-2.3-1.2-3.4-2.9-3.4-1.3 0-2.1.6-2.6 1.4V10h-2.6Z",
  Instagram:
    "M8 3h8a5 5 0 0 1 5 5v8a5 5 0 0 1-5 5H8a5 5 0 0 1-5-5V8a5 5 0 0 1 5-5Zm0 2a3 3 0 0 0-3 3v8a3 3 0 0 0 3 3h8a3 3 0 0 0 3-3V8a3 3 0 0 0-3-3H8Zm4 2.5a4.5 4.5 0 1 1 0 9 4.5 4.5 0 0 1 0-9Zm0 2a2.5 2.5 0 1 0 0 5 2.5 2.5 0 0 0 0-5ZM16.9 6a1.1 1.1 0 1 1 0 2.2 1.1 1.1 0 0 1 0-2.2Z",
  Facebook:
    "M4 3h16a1 1 0 0 1 1 1v16a1 1 0 0 1-1 1h-4.2v-6.8h2.3l.4-2.8h-2.7V9.700c0-.8.3-1.400 1.400-1.400h1.400V5.800c-.3 0-1.100-.1-2.100-.1-2.100 0-3.500 1.300-3.500 3.600v2.100h-2.300v2.800H13V21H4a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1Z",
};

export function PictogrammeReseau({ nom }: { nom: string }) {
  const trace = TRACES[nom];
  if (!trace) return null;
  return (
    <svg
      className="acc-reseau-picto"
      viewBox="0 0 24 24"
      width="20"
      height="20"
      fill="currentColor"
      fillRule="evenodd"
      aria-hidden="true"
      focusable="false"
    >
      <path d={trace} />
    </svg>
  );
}
