import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { Cover } from "../src/components/Cover";

/** The letter of the title, in hundredths of the cover's width. */
function titleSize(title: string, author = "Nabokov, Vladimir (1899-1977)"): number {
  const html = renderToStaticMarkup(<Cover title={title} author={author} />);
  const style = [...html.matchAll(/style="([^"]*)">([^<]*)</g)].find((m) => m[2] === title)?.[1];
  return Number(/font-size:([\d.]+)cqi/.exec(style ?? "")?.[1]);
}

describe("Cover", () => {
  it("measures the letter by the cover's width, whatever its size on the page", () => {
    const html = renderToStaticMarkup(<Cover title="Mashenka" author="Nabokov, Vladimir" />);
    expect(html).toContain("container-type:inline-size");
    expect(html).not.toMatch(/font-size:[\d.]+(px|rem)/);
  });

  it.each(["Mashenka", "Demasiada felicidad", "El innombrable", "Electroencefalografía"])(
    "fits the longest word of «%s» in a line",
    (title) => {
      const longest = Math.max(...title.split(" ").map((word) => word.length));
      expect(titleSize(title) * longest * 0.56).toBeLessThanOrEqual(73);
    },
  );

  it("makes the letter smaller for a long title", () => {
    const long = "La vida del Lazarillo de Tormes y de sus fortunas y adversidades";
    expect(titleSize(long)).toBeLessThan(titleSize("Rayuela"));
  });

  it("prints the title and the author alone, and names both", () => {
    const html = renderToStaticMarkup(
      <Cover title="Mashenka / Vladimir Nabokov." author="Nabokov, Vladimir (1899-1977)" />,
    );
    expect(html).toContain(">Mashenka<");
    expect(html).toContain(">Nabokov, Vladimir<");
    expect(html).toContain('aria-label="Mashenka — Nabokov, Vladimir (1899-1977)"');
  });
});
