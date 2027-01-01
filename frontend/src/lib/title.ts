/**
 * The title alone. The OPAC prints it with the people responsible after a
 * slash: «Memorias / Isaac Asimov ; [traducción, Teresa de León].». The author
 * goes on a line of its own, so on a card the rest only takes space.
 */
export function printedTitle(title: string): string {
  const alone = title
    .replace(/\s\/.*$/s, "")
    .replace(/\s*\[[^\]\d]*\]/g, "")
    .replace(/(?<!\.)\.$/, "")
    .trim();
  return alone || title;
}
